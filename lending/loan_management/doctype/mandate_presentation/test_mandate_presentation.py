# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, nowdate

from lending.loan_integrations.base import AnswerLost
from lending.loan_management import mandate_collection
from lending.tests.collection_utils import (
	FakeCollectAdapter,
	create_disbursed_loan,
	install_fake_adapter,
	make_mandate,
	patch_side_effects,
	queued_emails,
	turn_on_notification,
)
from lending.tests.test_utils import create_repayment_entry
from lending.tests.utils import LendingTestSuite


def make_presentation(mandate, amount=10000, due_date=None, **extra):
	return frappe.get_doc(
		{
			"doctype": "Mandate Presentation",
			"loan_mandate": mandate.name,
			"amount": amount,
			"due_date": due_date or add_days(nowdate(), 2),
			**extra,
		}
	).insert(ignore_permissions=True)


def calls_for(mandate):
	"""The job goes through every active mandate on the site, not only the one made by the test."""
	return [call for call in FakeCollectAdapter.calls if call[1].get("mandate_crn") == mandate.crn]


class TestMandatePresentation(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		cls.loan, _disbursement = create_disbursed_loan()

	def setUp(self):
		patch_side_effects(self)
		install_fake_adapter()
		frappe.db.set_single_value("Lending Settings", "auto_present_debits", 1)
		frappe.db.set_single_value("Lending Settings", "presentation_lead_days", 2)

		self.mandate = make_mandate(self.loan.name, mandate_type="TestRail")
		self.mandate.apply_provider_update({"status": "Active", "umrn": "UMRN1"})

	def sent(self, txn="NPT1"):
		FakeCollectAdapter.responses["create_debit"] = {
			"external_id": txn,
			"update": {"status": "Sent", "provider_plan_id": "NSP1", "provider_txn_id": txn},
		}
		presentation = make_presentation(self.mandate)
		presentation.send_to_provider()
		return presentation

	def test_the_debit_date_follows_the_provider(self):
		presentation = self.sent()
		moved = add_days(nowdate(), 5)

		presentation.apply_provider_update({"due_date": moved})

		self.assertEqual(str(frappe.db.get_value("Mandate Presentation", presentation.name, "due_date")), moved)

	def test_the_daily_job_leaves_a_draft_alone_when_automatic_debits_are_off(self):
		frappe.db.set_single_value("Lending Settings", "auto_present_debits", 0)
		late = make_presentation(self.mandate)
		late.db_set("status", "Not Sent")
		presentation = make_presentation(self.mandate)
		late.db_set({"status": "Draft", "due_date": nowdate()})

		mandate_collection.retry_unsent_presentations()

		self.assertEqual(FakeCollectAdapter.calls, [])
		self.assertEqual(frappe.db.get_value("Mandate Presentation", presentation.name, "status"), "Draft")
		self.assertEqual(frappe.db.get_value("Mandate Presentation", late.name, "status"), "Not Sent")

	def test_a_refused_debit_keeps_its_log(self):
		FakeCollectAdapter.responses["create_debit"] = Exception("Mandate entity not found")
		presentation = make_presentation(self.mandate)
		request = {"reference_doctype": "Mandate Presentation", "reference_docname": presentation.name}
		saved = []
		frappe.db.commit.side_effect = lambda: saved.append(frappe.db.get_value("Integration Request", request, "status"))

		with self.assertRaises(frappe.ValidationError):
			presentation.send_to_provider()

		# also saved before the call, so a worker that dies in the middle of it leaves a trace
		self.assertEqual(saved, [None, "Queued", "Failed"])

	def test_a_debit_with_a_lost_answer_is_not_replaced(self):
		FakeCollectAdapter.responses["create_debit"] = AnswerLost("timeout")
		presentation = make_presentation(self.mandate)
		with self.assertRaises(frappe.ValidationError):
			presentation.send_to_provider()

		presentation.db_set("due_date", nowdate())
		with patch.object(frappe.db, "rollback"):
			mandate_collection.retry_unsent_presentations()
		changed = frappe.get_doc("Mandate Presentation", presentation.name).update({"amount": 20000})
		for refused in (presentation.cancel_with_provider, presentation.delete, changed.save):
			self.assertRaises(frappe.ValidationError, refused)
		self.assertEqual(presentation.status, "Draft")
		self.assertFalse(mandate_collection.can_present(self.mandate.name, nowdate()))

		# it can be sent again once a person has checked that the provider does not have it
		presentation.mark_not_taken()
		self.assertRaises(frappe.ValidationError, presentation.send_to_provider)
		self.assertEqual(len(FakeCollectAdapter.calls), 2)

		# the provider's own event settles it
		presentation.apply_provider_update({"provider_txn_id": "NPT-LATE"})
		self.assertEqual(presentation.status, "Sent")

	def read_logs(self, presentation):
		return frappe.get_all(
			"Integration Request",
			filters={"reference_docname": presentation.name, "request_description": "Get Debit"},
			fields=["status", "output"],
		)

	def test_refresh_status_logs_what_the_provider_answered(self):
		presentation = self.sent()
		FakeCollectAdapter.responses["get_debit"] = {
			"update": {"status": "Sent"},
			"response": {"state": "processing", "customer_vpa": "a@bank", "customer_name": "A", "customer_identifier": "a@b.com"},
		}

		presentation.refresh_from_provider()
		presentation.refresh_from_provider()

		logs = self.read_logs(presentation)
		self.assertEqual([log.status for log in logs], ["Completed", "Completed"])
		answer = frappe.parse_json(logs[0].output)["response"]
		self.assertEqual(answer["state"], "processing")
		self.assertEqual(answer["customer_vpa"], "***")
		self.assertEqual(answer["customer_name"], "***")
		self.assertEqual(answer["customer_identifier"], "***")

	def test_a_failed_read_keeps_its_log(self):
		presentation = self.sent()
		FakeCollectAdapter.responses["get_debit"] = Exception("Digio answered 500")
		frappe.db.commit.reset_mock()

		with patch("frappe.log_error"), self.assertRaises(frappe.ValidationError):
			presentation.refresh_from_provider()

		frappe.db.commit.assert_called_once()
		self.assertEqual([log.status for log in self.read_logs(presentation)], ["Failed"])

	def test_only_an_active_mandate_with_room_can_be_debited(self):
		draft = make_mandate(self.loan.name)

		with self.assertRaises(frappe.ValidationError):
			make_presentation(draft)

		with self.assertRaises(frappe.ValidationError):
			make_presentation(self.mandate, amount=100001)

		with self.assertRaises(frappe.ValidationError):
			make_presentation(self.mandate, due_date=add_days(nowdate(), 400))

		# a Monthly one gives one collected debit a month
		self.mandate.db_set({"frequency": "Monthly", "collection_amount": 10000})
		make_presentation(self.mandate).db_set({"status": "Collected", "loan_repayment": "LR-TEST"})
		self.assertIn("once a month", mandate_collection.next_attempt(self.mandate.name, nowdate())["blocked"])
		self.assertRaises(frappe.ValidationError, make_presentation, self.mandate)
		self.assertTrue(make_presentation(self.mandate, due_date=add_months(nowdate(), 2)))

	def test_one_open_debit_per_loan(self):
		second_mandate = make_mandate(self.loan.name, mandate_type="TestRail")
		second_mandate.apply_provider_update({"status": "Active", "umrn": "UMRN2"})
		frappe.db.set_single_value("Lending Settings", "auto_present_debits", 0)
		planned = mandate_collection.create_due_presentations()
		self.assertEqual(len([p for p in planned if p["loan"] == self.loan.name]), 1)

		presentation = make_presentation(self.mandate)
		for values in ({"status": "Draft"}, {"status": "Collected", "collected_on": nowdate()}):
			presentation.db_set(values)
			for mandate in (self.mandate, second_mandate):
				self.assertRaises(frappe.ValidationError, make_presentation, mandate)

	def test_a_saved_draft_is_checked_again_before_it_is_sent(self):
		presentation = make_presentation(self.mandate)

		for fieldname, value in (("status", "Closed"), ("repayment_schedule_type", "Line of Credit")):
			before = frappe.db.get_value("Loan", self.loan.name, fieldname)
			frappe.db.set_value("Loan", self.loan.name, fieldname, value)
			with self.assertRaises(frappe.ValidationError):
				presentation.send_to_provider()
			frappe.db.set_value("Loan", self.loan.name, fieldname, before)

		self.mandate.apply_provider_update({"status": "Revoked"})
		with self.assertRaises(frappe.ValidationError):
			presentation.send_to_provider()
		self.assertEqual(FakeCollectAdapter.calls, [])

	def test_send_marks_it_sent_and_keeps_provider_ids(self):
		presentation = self.sent()

		self.assertEqual(presentation.status, "Sent")
		self.assertEqual(presentation.provider_txn_id, "NPT1")
		self.assertEqual(FakeCollectAdapter.calls[0][1]["umrn"], "UMRN1")

		# what the bank was asked for, and what it told us, cannot be changed by hand
		for doc, values in (
			(presentation, {"amount": 20000}),
			(presentation, {"status": "Collected"}),
			(self.mandate, {"maximum_amount": 200000}),
		):
			saved = frappe.get_doc(doc.doctype, doc.name).update(values)
			with self.assertRaises(frappe.ValidationError):
				saved.save()
		self.assertRaises(frappe.ValidationError, presentation.delete)

	def test_debit_notice_is_kept_and_the_debit_stays_open(self):
		presentation = self.sent()
		presentation.apply_provider_update({"customer_notified_on": "2026-11-26 11:57:00"})
		presentation.apply_provider_update({"notice_error": "Customer could not be told"})

		presentation.reload()
		self.assertEqual(presentation.status, "Sent")
		self.assertEqual(str(presentation.customer_notified_on), "2026-11-26 11:57:00")
		self.assertEqual(presentation.notice_error, "Customer could not be told")

	def test_cancel_a_sent_debit_before_its_date(self):
		presentation = self.sent()
		FakeCollectAdapter.responses["cancel_debit"] = {"external_id": "NPT1", "update": {"status": "Cancelled"}}

		presentation.cancel_with_provider()
		self.assertEqual(presentation.status, "Cancelled")
		self.assertEqual(FakeCollectAdapter.calls[-1][1]["provider_txn_id"], "NPT1")

	def test_cancel_refused_on_or_after_the_debit_date(self):
		presentation = self.sent()
		frappe.db.set_value("Mandate Presentation", presentation.name, "due_date", nowdate())
		presentation.reload()

		with self.assertRaises(frappe.ValidationError):
			presentation.cancel_with_provider()

	def test_collected_posts_one_repayment_even_if_told_twice(self):
		presentation = self.sent()
		update = {"status": "Collected", "utr": "UTR123"}

		presentation.apply_provider_update(update)
		presentation.apply_provider_update(update)

		self.assertEqual(presentation.status, "Collected")
		self.assertTrue(presentation.loan_repayment)
		repayments = frappe.get_all(
			"Loan Repayment", {"against_loan": self.loan.name, "reference_number": "UTR123", "docstatus": 1}
		)
		self.assertEqual(len(repayments), 1)
		self.assertEqual(
			frappe.db.get_value("Loan Repayment", repayments[0].name, "amount_paid"), 10000
		)

		# a cancelled repayment opens the dues again, but the bank already took the money
		frappe.db.set_value("Loan Repayment", repayments[0].name, "docstatus", 2)
		self.assertFalse(mandate_collection.can_present(self.mandate.name, nowdate()))

		with patch.object(frappe, "log_error") as log_error:
			presentation.apply_provider_update({"status": "Failed", "failure_code": "04"})
		self.assertIn("returned after", log_error.call_args.kwargs["title"])
		self.assertEqual(presentation.status, "Collected")
		self.assertFalse(mandate_collection.can_present(self.mandate.name, nowdate()))
		self.assertEqual(
			mandate_collection.next_attempt(self.mandate.name, nowdate(), manual=True),
			{"representation_of": presentation.name, "attempt_no": 2},
		)

		# a draft with the same reference is not a posted repayment
		presentation.db_set("loan_repayment", None)
		frappe.db.set_value("Loan Repayment", repayments[0].name, "docstatus", 0)
		presentation.post_repayment()
		self.assertFalse(presentation.loan_repayment)
		self.assertIn(repayments[0].name, presentation.posting_error)

	def test_an_old_copy_of_the_debit_does_not_post_a_second_repayment(self):
		presentation = self.sent()
		old_copy = frappe.get_doc("Mandate Presentation", presentation.name)

		presentation.apply_provider_update({"status": "Collected"})
		old_copy.post_repayment()

		self.assertEqual(
			frappe.db.count("Loan Repayment", {"against_loan": self.loan.name, "reference_number": "NPT1", "docstatus": 1}),
			1,
		)

		# the same transaction id from another provider is other money
		other = self.sent()
		other.apply_provider_update({"status": "Collected", "utr": "UTR778"})
		self.assertEqual(frappe.db.get_value("Loan Repayment", other.loan_repayment, "reference_number"), "UTR778")

	def test_money_on_a_closed_debit_is_raised_for_a_person(self):
		presentation = self.sent()
		presentation.apply_provider_update({"status": "Failed", "failure_code": "04"})

		with patch.object(frappe, "log_error") as log_error:
			presentation.apply_provider_update({"status": "Collected", "utr": "LATE"})

		self.assertIn("collected after", log_error.call_args.kwargs["title"])
		self.assertIn("not posted", mandate_collection.next_attempt(self.mandate.name, nowdate(), manual=True)["blocked"])

		# once a person has posted the money, the daily job links it
		repayment = create_repayment_entry(self.loan.name, nowdate(), presentation.amount)
		repayment.reference_number = "LATE"
		repayment.submit()
		mandate_collection.post_pending_repayments()
		self.assertEqual(frappe.db.get_value("Mandate Presentation", presentation.name, "loan_repayment"), repayment.name)

	def test_debit_result_is_emailed_to_the_borrower(self):
		turn_on_notification(self, "Mandate Debit Failed", self.loan.applicant)
		turn_on_notification(self, "Mandate Debit Collected", self.loan.applicant)
		frappe.get_doc(
			{"doctype": "Bounce Reason", "rail": "TestRail", "reason_code": "05", "reason_name": "Account Closed"}
		).insert(ignore_permissions=True)

		failed = self.sent()
		failed.apply_provider_update({"status": "Failed", "failure_code": "05"})
		self.assertEqual(failed.applicant_email, "borrower@example.com")
		[message] = queued_emails("Mandate Presentation", failed.name)
		self.assertIn("could not be collected", message)
		self.assertIn("Reason given by the bank: Account Closed", message)

		# a repeat of the same result sends nothing more
		failed.apply_provider_update({"status": "Failed", "failure_code": "05"})
		self.assertEqual(len(queued_emails("Mandate Presentation", failed.name)), 1)

		collected = self.sent(txn="NPT2")
		collected.apply_provider_update({"status": "Collected", "utr": "UTR2"})
		[message] = queued_emails("Mandate Presentation", collected.name)
		self.assertIn("We have received", message)

	def test_no_debit_email_while_the_notifications_are_off(self):
		frappe.db.set_value("Customer", self.loan.applicant, "email_id", "borrower@example.com")
		presentation = self.sent()
		presentation.apply_provider_update({"status": "Collected", "utr": "UTR1"})
		self.assertEqual(queued_emails("Mandate Presentation", presentation.name), [])

	def test_failed_debit_keeps_the_reason_and_cannot_turn_into_collected(self):
		frappe.get_doc(
			{"doctype": "Bounce Reason", "rail": "TestRail", "reason_code": "04", "reason_name": "Balance Insufficient"}
		).insert(ignore_permissions=True)
		presentation = self.sent()

		presentation.apply_provider_update(
			{"status": "Failed", "failure_code": "04", "failure_reason": "Balance Insufficient"}
		)
		self.assertEqual(presentation.status, "Failed")
		self.assertEqual(presentation.bounce_reason, "TestRail-04")

		# an older or repeated message must not change the outcome
		presentation.apply_provider_update({"status": "Collected", "utr": "LATE"})
		self.assertEqual(presentation.status, "Failed")
		self.assertFalse(presentation.loan_repayment)

	def test_repayment_waits_when_the_demand_is_missing_then_posts(self):
		"""One instalment of the last debit is not raised yet, though older dues are."""
		presentation = self.sent()
		schedule = frappe.db.get_value("Loan Repayment Schedule", {"loan": self.loan.name, "status": "Active", "docstatus": 1})
		row = frappe.db.get_value(
			"Repayment Schedule", {"parent": schedule, "demand_generated": 1}, ["name", "principal_amount", "interest_amount", "payment_date"], order_by="idx desc", as_dict=True
		)
		dues = mandate_collection.get_collectible_amount(self.loan.name, nowdate())
		frappe.db.set_value("Repayment Schedule", row.name, {"demand_generated": 0, "total_payment": 999999})
		self.assertAlmostEqual(
			mandate_collection.get_collectible_amount(self.loan.name, nowdate()) - dues, row.principal_amount + row.interest_amount
		)

		presentation.apply_provider_update({"status": "Collected", "utr": "UTR9"})
		self.assertFalse(presentation.loan_repayment)
		self.assertTrue(presentation.posting_error)

		# an instalment after the freeze date is never raised, so it is neither asked for nor waited for
		frappe.db.set_value("Loan", self.loan.name, "freeze_date", row.payment_date)
		self.assertAlmostEqual(mandate_collection.get_collectible_amount(self.loan.name, nowdate()), dues)
		presentation.post_repayment()
		self.assertTrue(presentation.loan_repayment)

	def test_daily_job_only_reports_when_automatic_presenting_is_off(self):
		frappe.db.set_single_value("Lending Settings", "auto_present_debits", 0)
		planned = mandate_collection.create_due_presentations()

		self.assertTrue([p for p in planned if p["loan_mandate"] == self.mandate.name])
		self.assertFalse(frappe.db.exists("Mandate Presentation", {"loan_mandate": self.mandate.name}))
		self.assertEqual(FakeCollectAdapter.calls, [])

	def test_daily_job_presents_once_and_skips_while_a_debit_is_open(self):
		FakeCollectAdapter.responses["create_debit"] = {
			"external_id": "NPT2",
			"update": {"status": "Sent", "provider_plan_id": "NSP2", "provider_txn_id": "NPT2"},
		}
		# a job still in the queue sends nothing once the provider is cleared
		frappe.db.set_single_value("Lending Settings", "collection_provider", "")
		mandate_collection.create_due_presentations()
		self.assertEqual(calls_for(self.mandate), [])
		frappe.db.set_single_value("Lending Settings", "collection_provider", FakeCollectAdapter.key)

		mandate_collection.create_due_presentations()
		mandate_collection.create_due_presentations()

		rows = frappe.get_all("Mandate Presentation", {"loan_mandate": self.mandate.name}, ["status", "amount"])
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Sent")
		self.assertGreater(rows[0].amount, 0)
		self.assertEqual(len(calls_for(self.mandate)), 1)

		# a long day goes on in a new job, from the mandate it stopped at
		with patch.object(mandate_collection, "MAX_PRESENT_SECONDS", -1), patch.object(frappe, "enqueue") as enqueue:
			self.assertEqual(mandate_collection.create_due_presentations(), [])
		[left] = mandate_collection.get_mandates_to_collect(add_days(nowdate(), 2), enqueue.call_args.kwargs["after"])
		self.assertEqual(left.name, self.mandate.name)

	def test_daily_job_waits_after_a_failed_debit(self):
		presentation = self.sent()
		presentation.apply_provider_update({"status": "Failed", "failure_code": "04"})

		self.assertFalse(mandate_collection.can_present(self.mandate.name, nowdate()))

	def test_sync_reads_debits_whose_date_has_passed(self):
		unknown = self.sent("NPT-UNKNOWN")
		unknown.db_set("status", "Cancelled")
		other = self.sent("NPT-OTHER")
		other.db_set("status", "Cancelled")
		presentation = self.sent()
		for name in (unknown.name, other.name, presentation.name):
			frappe.db.set_value("Mandate Presentation", name, {"status": "Sent", "due_date": add_days(nowdate(), -1)})

		other_mandate = make_mandate(self.loan.name, mandate_type="TestRail")
		other_mandate.db_set("provider", FakeCollectAdapter.key)
		other.db_set("loan_mandate", other_mandate.name)

		# a debit that cannot be read goes last next time, and holds back only those of its provider
		FakeCollectAdapter.calls = []
		FakeCollectAdapter.responses["get_debit"] = Exception("not found")
		with patch.object(frappe.db, "rollback"):
			mandate_collection.sync_open_presentations()
		self.assertCountEqual(
			FakeCollectAdapter.calls, [("get_debit", {"id": "NPT-UNKNOWN"}), ("get_debit", {"id": "NPT-OTHER"})]
		)

		for debit in (unknown, other):
			debit.db_set("due_date", nowdate())
		FakeCollectAdapter.responses["get_debit"] = {"update": {"status": "Collected", "utr": "UTR55"}}
		mandate_collection.sync_open_presentations()
		self.assertGreater(unknown.reload().last_synced_on, unknown.creation)

		presentation.reload()
		self.assertEqual(presentation.status, "Collected")
		self.assertEqual(presentation.utr, "UTR55")
		self.assertEqual([log.status for log in self.read_logs(presentation)], ["Completed"])

	def test_the_daily_job_fills_in_a_bank_reference_that_came_later(self):
		self.mandate.db_set("provider", FakeCollectAdapter.key)
		# the debit is read from the provider of its mandate, whatever is set now
		frappe.db.set_single_value("Lending Settings", "collection_provider", "another_provider")
		too_old = self.sent("NPT-OLD")
		too_old.apply_provider_update({"status": "Collected"})
		too_old.db_set("collected_on", add_days(nowdate(), -(mandate_collection.REFERENCE_READ_DAYS + 1)))
		presentation = self.sent("NPT-NEW")
		presentation.apply_provider_update({"status": "Collected"})
		repayment = presentation.loan_repayment
		FakeCollectAdapter.calls = []
		FakeCollectAdapter.responses["get_debit"] = {"update": {"status": "Collected", "utr": "UTR88"}}

		with patch.object(mandate_collection.time, "sleep"):
			mandate_collection.sync_missing_references()

		presentation.reload()
		self.assertEqual(presentation.utr, "UTR88")
		self.assertEqual(presentation.loan_repayment, repayment)
		self.assertEqual(frappe.db.count("Loan Repayment", {"against_loan": self.loan.name, "docstatus": 1, "reference_number": ["in", ["UTR88", "NPT-NEW"]]}), 1)
		self.assertEqual(FakeCollectAdapter.calls, [("get_debit", {"id": "NPT-NEW"})])


class TestMandateBounce(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		cls.loan, _disbursement = create_disbursed_loan()

		for code, can_represent, limit in (("04", 1, 2), ("01", 0, 0)):
			if not frappe.db.exists("Bounce Reason", f"TestRail-{code}"):
				frappe.get_doc(
					{
						"doctype": "Bounce Reason",
						"rail": "TestRail",
						"reason_code": code,
						"reason_name": code,
						"can_represent": can_represent,
						"monthly_limit": limit,
					}
				).insert(ignore_permissions=True)

	def setUp(self):
		patch_side_effects(self)
		install_fake_adapter()
		frappe.db.set_single_value("Lending Settings", "auto_present_debits", 1)

		self.mandate = make_mandate(self.loan.name, mandate_type="TestRail")
		self.mandate.apply_provider_update({"status": "Active", "umrn": "UMRN1"})

	def failed(self, code, txn="NPT1", days_ago=5, status="Failed"):
		FakeCollectAdapter.responses["create_debit"] = {
			"external_id": txn,
			"update": {"status": "Sent", "provider_txn_id": txn},
		}
		presentation = make_presentation(self.mandate)
		presentation.send_to_provider()
		presentation.apply_provider_update({"status": status, "failure_code": code})
		frappe.db.set_value(
			"Mandate Presentation", presentation.name, "modified", add_days(nowdate(), -days_ago), update_modified=False
		)
		frappe.db.set_value(
			"Mandate Presentation", presentation.name, "creation", add_days(nowdate(), -days_ago), update_modified=False
		)
		presentation.reload()
		return presentation

	def test_job_presents_again_as_a_re_presentation(self):
		first = self.failed("04")
		FakeCollectAdapter.responses["create_debit"] = {
			"external_id": "NPT2",
			"update": {"status": "Sent", "provider_txn_id": "NPT2"},
		}

		mandate_collection.create_due_presentations()

		again = frappe.get_all(
			"Mandate Presentation",
			{"loan_mandate": self.mandate.name, "name": ["!=", first.name]},
			["name", "representation_of", "attempt_no", "status"],
		)
		self.assertEqual(len(again), 1)
		self.assertEqual(again[0].representation_of, first.name)
		self.assertEqual(again[0].attempt_no, 2)
		self.assertEqual(calls_for(self.mandate)[-1][1]["represent_txn_id"], "NPT1")

		# had it been for a new instalment, its retry is of that debit and not of the older one
		frappe.db.set_value("Mandate Presentation", again[0].name, {"status": "Failed", "attempt_no": 1})
		frappe.get_doc("Mandate Presentation", again[0].name).present_again()
		self.assertEqual(calls_for(self.mandate)[-1][1]["represent_txn_id"], "NPT2")

	def test_job_waits_before_presenting_again(self):
		self.failed("04", days_ago=0)
		self.assertTrue(mandate_collection.next_attempt(self.mandate.name, nowdate()).get("blocked"))

	def test_code_that_does_not_allow_it_stops_presenting(self):
		first = self.failed("01")
		with self.assertRaises(frappe.ValidationError):
			first.present_again()

		# not even for a new instalment, or when the debit was refused before it reached the bank
		first.db_set("due_date", add_days(nowdate(), -45), update_modified=False)
		for debit in (first, self.failed("01", status="Not Sent")):
			self.assertIn("TestRail-01", mandate_collection.next_attempt(self.mandate.name, nowdate())["blocked"], debit.status)

	def test_unknown_code_is_left_to_a_person(self):
		first = self.failed("ZZ")
		self.assertTrue(mandate_collection.next_attempt(self.mandate.name, nowdate()).get("blocked"))

		FakeCollectAdapter.responses["create_debit"] = {
			"external_id": "NPT3",
			"update": {"status": "Sent", "provider_txn_id": "NPT3"},
		}
		again = frappe.get_doc("Mandate Presentation", first.present_again())
		self.assertEqual(again.attempt_no, 2)
		self.assertEqual(again.status, "Sent")

		# one that never reached the customer's bank is tried again by the job, up to the limit
		again.db_set("status", "Cancelled")
		self.failed("ZZ", days_ago=4, status="Not Sent")
		self.assertEqual(mandate_collection.next_attempt(self.mandate.name, nowdate()).get("attempt_no"), 2)

	def test_attempt_limit(self):
		frappe.db.set_single_value("Lending Settings", "max_presentation_attempts", 1)
		for code, days_ago in (("ZZ", 6), ("04", 5)):
			failed = self.failed(code, days_ago=days_ago)
			self.assertTrue(mandate_collection.next_attempt(self.mandate.name, nowdate()).get("blocked"))
			with self.assertRaises(frappe.ValidationError):
				failed.present_again()

		# the limit is for that debit, not for an instalment that fell due after it
		failed.db_set("due_date", add_days(nowdate(), -45), update_modified=False)
		self.assertEqual(
			mandate_collection.next_attempt(self.mandate.name, nowdate()),
			{"representation_of": failed.name, "attempt_no": 1},
		)
		# nor is one that falls due only after the debit date a reason to start again
		self.assertFalse(mandate_collection.has_new_instalment(self.loan.name, add_days(nowdate(), -45), add_days(nowdate(), -41)))

	def test_bounce_charge_is_raised_once_when_turned_on(self):
		from lending.tests.test_utils import create_charge_master

		create_charge_master("Bounce Charge Test")
		product = frappe.get_doc("Loan Product", self.loan.loan_product)
		product.append(
			"loan_charges",
			{
				"charge_type": "Bounce Charge Test",
				"charge_based_on": "Fixed Amount",
				"amount": 500,
				"income_account": "Processing Fee Income Account - _TC",
				"receivable_account": "Processing Fee Receivable Account - _TC",
				"waiver_account": "Processing Fee Waiver Account - _TC",
			},
		)
		product.save()
		frappe.db.set_single_value("Lending Settings", "bounce_charge_type", "Bounce Charge Test")
		frappe.db.set_single_value("Lending Settings", "levy_bounce_charge_automatically", 1)

		presentation = self.failed("04")
		self.assertTrue(presentation.bounce_charge_invoice)
		self.assertEqual(frappe.db.get_value("Sales Invoice", presentation.bounce_charge_invoice, "grand_total"), 500)
		self.assertTrue(
			frappe.db.exists(
				"Loan Demand",
				{"loan": self.loan.name, "sales_invoice": presentation.bounce_charge_invoice, "demand_type": "Charges"},
			)
		)

		with self.assertRaises(frappe.ValidationError):
			presentation.levy_bounce_charge()

		old_copy = frappe.get_doc("Mandate Presentation", presentation.name)
		old_copy.bounce_charge_invoice = None
		with self.assertRaises(frappe.ValidationError):
			old_copy.levy_bounce_charge()

		presentation.db_set("bounce_charge_invoice", None)
		for doctype, name, fieldname in (
			("Bounce Reason", "TestRail-04", "levy_charge"),
			("Company", self.loan.company, "enable_loan_accounting"),
		):
			before = frappe.db.get_value(doctype, name, fieldname)
			frappe.db.set_value(doctype, name, fieldname, 0)
			with self.assertRaises(frappe.ValidationError):
				presentation.levy_bounce_charge()
			frappe.db.set_value(doctype, name, fieldname, before)

	def test_no_charge_when_turned_off(self):
		frappe.db.set_single_value("Lending Settings", "levy_bounce_charge_automatically", 0)
		presentation = self.failed("04")
		self.assertFalse(presentation.bounce_charge_invoice)

	def test_monthly_re_presentation_limit_of_the_return_code(self):
		frappe.db.set_value("Bounce Reason", "TestRail-04", "monthly_limit", 1)
		first = self.failed("04")

		FakeCollectAdapter.responses["create_debit"] = {
			"external_id": "NPT4",
			"update": {"status": "Sent", "provider_txn_id": "NPT4"},
		}
		again = frappe.get_doc("Mandate Presentation", first.present_again())
		again.apply_provider_update({"status": "Failed", "failure_code": "04"})
		frappe.db.set_value("Mandate Presentation", again.name, "modified", add_days(nowdate(), -5), update_modified=False)

		self.assertIn("1", mandate_collection.next_attempt(self.mandate.name, nowdate()).get("blocked", ""))

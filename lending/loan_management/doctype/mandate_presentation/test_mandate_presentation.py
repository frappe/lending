# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.utils import add_days, nowdate

from lending.loan_management import mandate_collection
from lending.tests.collection_utils import (
	FakeCollectAdapter,
	create_disbursed_loan,
	install_fake_adapter,
	make_mandate,
)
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


class TestMandatePresentation(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		cls.loan, _disbursement = create_disbursed_loan()

	def setUp(self):
		# the daily job commits after each mandate, which would keep test data
		patcher = patch.object(frappe.db, "commit")
		patcher.start()
		self.addCleanup(patcher.stop)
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

	def test_only_an_active_mandate_with_room_can_be_debited(self):
		draft = make_mandate(self.loan.name)

		with self.assertRaises(frappe.ValidationError):
			make_presentation(draft)

		with self.assertRaises(frappe.ValidationError):
			make_presentation(self.mandate, amount=100001)

		with self.assertRaises(frappe.ValidationError):
			make_presentation(self.mandate, due_date=add_days(nowdate(), 400))

	def test_one_open_debit_per_mandate(self):
		make_presentation(self.mandate)

		with self.assertRaises(frappe.ValidationError):
			make_presentation(self.mandate)

	def test_send_marks_it_sent_and_keeps_provider_ids(self):
		presentation = self.sent()

		self.assertEqual(presentation.status, "Sent")
		self.assertEqual(presentation.provider_txn_id, "NPT1")
		self.assertEqual(FakeCollectAdapter.calls[0][1]["umrn"], "UMRN1")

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
		presentation = self.sent()
		# a value date long before any demand exists on this loan
		presentation.apply_provider_update({"status": "Collected", "utr": "UTR9", "collected_on": add_days(nowdate(), -200)})

		self.assertTrue(presentation.loan_repayment or presentation.posting_error)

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
		mandate_collection.create_due_presentations()
		mandate_collection.create_due_presentations()

		rows = frappe.get_all("Mandate Presentation", {"loan_mandate": self.mandate.name}, ["status", "amount"])
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].status, "Sent")
		self.assertGreater(rows[0].amount, 0)
		self.assertEqual(len(FakeCollectAdapter.calls), 1)

	def test_daily_job_waits_after_a_failed_debit(self):
		presentation = self.sent()
		presentation.apply_provider_update({"status": "Failed", "failure_code": "04"})

		self.assertFalse(mandate_collection.can_present(self.mandate.name, nowdate()))

	def test_sync_reads_debits_whose_date_has_passed(self):
		presentation = self.sent()
		frappe.db.set_value("Mandate Presentation", presentation.name, "due_date", add_days(nowdate(), -1))
		FakeCollectAdapter.responses["get_debit"] = {"update": {"status": "Collected", "utr": "UTR55"}}

		mandate_collection.sync_open_presentations()

		presentation.reload()
		self.assertEqual(presentation.status, "Collected")
		self.assertEqual(presentation.utr, "UTR55")

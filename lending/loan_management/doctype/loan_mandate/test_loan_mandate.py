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


class TestLoanMandate(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		cls.loan, _disbursement = create_disbursed_loan()

	def setUp(self):
		# a refused call commits to keep its log, which would keep test data
		# an Error Log is written outside the test transaction, so it would stay after the test
		for patcher in (patch.object(frappe.db, "commit"), patch.object(frappe, "log_error")):
			patcher.start()
			self.addCleanup(patcher.stop)
		install_fake_adapter()

	def test_crn_is_made_and_fits_the_provider_limit(self):
		mandate = make_mandate(self.loan.name)

		self.assertRegex(mandate.crn, r"^[A-Z0-9]{1,20}$")
		self.assertEqual(mandate.applicant, self.loan.applicant)
		self.assertEqual(mandate.status, "Draft")

	def test_refresh_status_logs_what_the_provider_answered(self):
		mandate = make_mandate(self.loan.name)
		mandate.apply_provider_update({"status": "Pending Authorisation", "provider_mandate_id": "ENA1"})
		mandate.db_set("provider", FakeCollectAdapter.key)
		FakeCollectAdapter.responses["get_mandate"] = {
			"update": {"status": "Active", "umrn": "UMRN1"},
			"response": {"status": "register_success"},
		}

		mandate.refresh_from_provider()

		self.assertEqual(mandate.status, "Active")
		output = frappe.db.get_value(
			"Integration Request",
			{"reference_docname": mandate.name, "request_description": "Get Mandate"},
			"output",
		)
		self.assertEqual(frappe.parse_json(output)["response"]["status"], "register_success")

	def test_the_daily_job_reads_a_mandate_still_waiting_on_the_bank(self):
		waiting = make_mandate(self.loan.name)
		waiting.db_set(
			{"provider": FakeCollectAdapter.key, "provider_mandate_id": "ENA-W1", "status": "Pending Registration"}
		)
		too_old = make_mandate(self.loan.name)
		too_old.db_set(
			{
				"provider": FakeCollectAdapter.key,
				"provider_mandate_id": "ENA-W2",
				"status": "Pending Registration",
				"creation": add_days(nowdate(), -(mandate_collection.MANDATE_READ_DAYS + 1)),
			}
		)
		FakeCollectAdapter.responses["get_mandate"] = {"update": {"status": "Active", "umrn": "UMRN-W1"}}

		with patch.object(mandate_collection.time, "sleep"):
			mandate_collection.sync_pending_mandates()

		self.assertEqual(frappe.db.get_value("Loan Mandate", waiting.name, ["status", "umrn"]), ("Active", "UMRN-W1"))
		self.assertEqual(FakeCollectAdapter.calls, [("get_mandate", {"id": "ENA-W1"})])

	def test_bad_terms_are_refused(self):
		with self.assertRaises(frappe.ValidationError):
			make_mandate(self.loan.name, frequency="Monthly")

		with self.assertRaises(frappe.ValidationError):
			make_mandate(self.loan.name, final_collection_date=frappe.utils.nowdate())

	def test_send_to_provider_moves_to_pending_authorisation(self):
		FakeCollectAdapter.responses = {
			"create_mandate": {
				"external_id": "ENA1",
				"update": {
					"status": "Pending Authorisation",
					"provider_mandate_id": "ENA1",
					"authentication_url": "https://example.com/auth",
				},
			}
		}
		mandate = make_mandate(self.loan.name)
		mandate.send_to_provider()

		self.assertEqual(mandate.status, "Pending Authorisation")
		self.assertEqual(mandate.provider_mandate_id, "ENA1")
		self.assertEqual(mandate.provider, "fake_collect")

		# the bank details never reach the request log
		data = frappe.db.get_value(
			"Integration Request", {"reference_docname": mandate.name}, "data"
		)
		self.assertNotIn("1234567890", data)
		self.assertNotIn("HDFC0000001", data)

		# sending again must not ask the provider twice
		with self.assertRaises(frappe.ValidationError):
			mandate.send_to_provider()
		self.assertEqual(len(FakeCollectAdapter.calls), 1)

	def test_failed_call_leaves_a_draft_that_can_be_sent_again(self):
		FakeCollectAdapter.responses = {"create_mandate": RuntimeError("timeout")}
		mandate = make_mandate(self.loan.name)

		with self.assertRaises(frappe.ValidationError):
			mandate.send_to_provider()

		self.assertEqual(frappe.db.get_value("Loan Mandate", mandate.name, "status"), "Draft")

		FakeCollectAdapter.responses = {
			"create_mandate": {"external_id": "ENA2", "update": {"status": "Pending Authorisation"}}
		}
		mandate.reload()
		mandate.send_to_provider()
		self.assertEqual(mandate.status, "Pending Authorisation")

	def test_states_only_move_forward_and_terminal_states_stay(self):
		mandate = make_mandate(self.loan.name)
		mandate.apply_provider_update({"status": "Active", "umrn": "UMRN1"})
		self.assertEqual(mandate.status, "Active")
		self.assertIsNotNone(mandate.registered_on)

		# a late, older message must not move an active mandate backwards
		mandate.apply_provider_update({"status": "Pending Authorisation"})
		self.assertEqual(mandate.status, "Active")

		mandate.apply_provider_update({"status": "Revoked"})
		self.assertEqual(mandate.status, "Revoked")

		# nor bring a revoked one back
		mandate.apply_provider_update({"status": "Active"})
		self.assertEqual(mandate.status, "Revoked")
		self.assertEqual(mandate.umrn, "UMRN1")

	def test_cancel_before_the_provider_knows_it(self):
		mandate = make_mandate(self.loan.name)
		mandate.cancel_with_provider()

		self.assertEqual(mandate.status, "Cancelled")
		self.assertEqual(FakeCollectAdapter.calls, [])

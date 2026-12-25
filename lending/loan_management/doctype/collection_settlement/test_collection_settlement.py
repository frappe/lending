# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.utils import add_days, nowdate

from lending.loan_management import mandate_collection
from lending.loan_management.doctype.collection_settlement.collection_settlement import (
	record_settlement,
)
from lending.tests.collection_utils import (
	FakeCollectAdapter,
	create_disbursed_loan,
	install_fake_adapter,
	make_mandate,
)
from lending.tests.utils import LendingTestSuite

PROVIDER = FakeCollectAdapter.key


class TestCollectionSettlement(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		cls.loan, _disbursement = create_disbursed_loan()

	def setUp(self):
		# a settlement commits what the provider said before it reads the debits
		# an Error Log is written outside the test transaction, so it would stay after the test
		for patcher in (patch.object(frappe.db, "commit"), patch.object(frappe, "log_error")):
			patcher.start()
			self.addCleanup(patcher.stop)
		install_fake_adapter()

		mandate = make_mandate(self.loan.name, mandate_type="TestRail")
		mandate.apply_provider_update({"status": "Active", "umrn": "UMRN1"})
		self.collected = frappe.get_doc(
			{
				"doctype": "Mandate Presentation",
				"loan_mandate": mandate.name,
				"amount": 100,
				"due_date": add_days(nowdate(), 2),
			}
		).insert(ignore_permissions=True)
		self.collected.db_set({"status": "Collected", "provider_txn_id": "NPT-S1"})

	def provider_lists(self, *debits):
		FakeCollectAdapter.responses["get_settlement"] = {
			"update": {"status": "Settled"},
			"debits": [{"provider_txn_id": txn, "amount": amount} for txn, amount in debits],
		}

	def test_events_only_move_the_settlement_forward(self):
		record_settlement(PROVIDER, {"provider_settlement_id": "C-T1", "status": "Initiated", "gross_amount": 100})
		settlement = record_settlement(PROVIDER, {"provider_settlement_id": "C-T1", "status": "Created"})

		self.assertEqual(settlement.status, "Initiated")
		self.assertEqual(frappe.db.count("Collection Settlement", {"provider_settlement_id": "C-T1"}), 1)
		# the debits are read only once the money is paid out
		self.assertEqual(FakeCollectAdapter.calls, [])

	def test_paid_out_settlement_links_its_debits_by_itself(self):
		self.provider_lists(("NPT-S1", 100))

		settlement = record_settlement(
			PROVIDER,
			{"provider_settlement_id": "C-T2", "status": "Settled", "gross_amount": 100, "bank_utr": "UTR-S1"},
		)

		self.assertEqual((settlement.match_status, settlement.difference), ("Matched", 0))
		self.assertEqual(settlement.debits[0].mandate_presentation, self.collected.name)
		self.assertEqual(settlement.company, self.loan.company)
		self.assertEqual(
			frappe.db.get_value("Mandate Presentation", self.collected.name, "collection_settlement"),
			settlement.name,
		)

		# a repeat of the paid out event does not read again
		record_settlement(PROVIDER, {"provider_settlement_id": "C-T2", "status": "Settled"})
		self.assertEqual(FakeCollectAdapter.calls, [("get_settlement", {"id": "C-T2"})])

	def test_what_does_not_add_up_is_left_for_a_person(self):
		self.provider_lists(("NPT-S1", 100), ("NPT-NOT-OURS", 1))

		settlement = record_settlement(
			PROVIDER, {"provider_settlement_id": "C-T3", "status": "Settled", "gross_amount": 150}
		)

		self.assertEqual((settlement.match_status, settlement.difference), ("Needs Review", 49))
		self.assertIn("NPT-NOT-OURS was not sent from here", settlement.match_note)
		self.assertIn("add up to", settlement.match_note)

	def test_the_daily_job_reads_again_what_failed(self):
		FakeCollectAdapter.responses["get_settlement"] = Exception("provider down")

		# only the failed read is rolled back, and the test's own data must stay
		with patch.object(frappe.db, "rollback"):
			settlement = record_settlement(
				PROVIDER, {"provider_settlement_id": "C-T4", "status": "Settled", "gross_amount": 100}
			)

		self.assertEqual(
			frappe.db.get_value("Collection Settlement", settlement.name, ["status", "match_status"]),
			("Settled", "Pending"),
		)

		self.provider_lists(("NPT-S1", 100))
		with patch.object(mandate_collection.time, "sleep"):
			mandate_collection.sync_open_settlements()

		self.assertEqual(frappe.db.get_value("Collection Settlement", settlement.name, "match_status"), "Matched")

	def test_the_daily_job_finishes_a_settlement_whose_paid_out_event_never_came(self):
		settlement = record_settlement(PROVIDER, {"provider_settlement_id": "C-T5", "status": "Created", "gross_amount": 100})
		self.provider_lists(("NPT-S1", 100))
		FakeCollectAdapter.responses["get_settlement"]["update"]["bank_utr"] = "UTR-S5"

		with patch.object(mandate_collection.time, "sleep"):
			mandate_collection.sync_open_settlements()

		settlement.reload()
		self.assertEqual(
			(settlement.status, settlement.match_status, settlement.bank_utr), ("Settled", "Matched", "UTR-S5")
		)

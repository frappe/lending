# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import getdate

from lending.loan_management.doctype.loan_disbursement.loan_disbursement import (
	get_disbursal_amount,
)
from lending.loan_management.utils import get_ld_matching_query
from lending.tests.test_utils import (
	create_loan,
	make_loan_disbursement_entry,
	set_loan_accrual_frequency,
)
from lending.tests.utils import LendingTestSuite


class TestLoanDisbursement(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

	def test_disbursal_uses_saved_maximum_loan_amount_without_security_assignment(self):
		loan = create_loan(
			"_Test Customer 1",
			"Personal Loan",
			50000,
			"Repay Over Number of Periods",
			2,
		)
		loan.is_secured_loan = 1
		loan.maximum_loan_amount = 50000
		loan.save()
		loan.submit()

		self.assertEqual(get_disbursal_amount(loan.name), (50000, 0))

		disbursement = make_loan_disbursement_entry(loan.name, 50000)
		self.assertEqual(disbursement.docstatus, 1)

	def test_maximum_loan_amount_mandatory_for_secured_loan_without_loan_application(self):
		loan = create_loan(
			"_Test Customer 1",
			"Personal Loan",
			50000,
			"Repay Over Number of Periods",
			2,
		)
		loan.is_secured_loan = 1
		loan.maximum_loan_amount = 0

		self.assertRaises(frappe.ValidationError, loan.save)

	def test_bank_reconciliation_matching_query(self):
		loan = create_loan("_Test Customer 1", "Personal Loan", 50000, "Repay Over Number of Periods", 2)
		loan.submit()
		disbursement = make_loan_disbursement_entry(
			loan.name, 50000, loan_disbursement_charges=[{"charge": "Processing Fee", "amount": 1000}]
		)
		disbursement.db_set("reference_number", "REF-LD-1")

		# the charge is posted back to the bank account, so the bank pays out the net amount
		charges = frappe.db.get_value(
			"Sales Invoice", {"loan_disbursement": disbursement.name, "docstatus": 1}, "grand_total"
		)
		net_amount = 50000 - charges
		transaction = frappe._dict(
			party_type="Customer", party="_Test Customer 1", reference_number="REF-LD-1"
		)

		def get_match(exact_match, amount):
			transaction.unallocated_amount = amount
			rows = get_ld_matching_query(disbursement.disbursement_account, exact_match, transaction).run(
				as_dict=True
			)
			return next((row for row in rows if row.name == disbursement.name), None)

		# the Bank Reconciliation Tool dialog reads these columns by name
		row = get_match(False, net_amount)
		self.assertEqual(row.rank, 3)  # reference + party + base
		self.assertEqual(row.paid_amount, net_amount)
		self.assertEqual(row.reference_no, "REF-LD-1")
		self.assertEqual(row.posting_date, getdate(disbursement.disbursement_date))
		self.assertEqual(row.party, loan.applicant)
		self.assertEqual(row.party_type, loan.applicant_type)
		currency = frappe.get_cached_value("Company", loan.company, "default_currency")
		self.assertEqual(row.currency, currency)

		# exact match uses the net bank amount, not the disbursed amount
		self.assertIsNotNone(get_match(True, net_amount))
		self.assertIsNone(get_match(True, 50000))
		self.assertIsNone(get_match(True, net_amount - 1))

		# no reference or party match only keeps the base rank
		transaction.update(party="_Test Customer 2", reference_number="REF-OTHER")
		self.assertEqual(get_match(False, net_amount).rank, 1)

	def test_total_payment_and_tranche_number_on_demand_loan_disbursement(self):
		loan = create_loan(
			"_Test Customer 1",
			"Demand Loan",
			50000,
			None,
			rate_of_interest=12,
			posting_date="2024-08-01",
			repayment_start_date="2024-08-01",
		)
		loan.submit()

		d1 = make_loan_disbursement_entry(loan.name, 25000, disbursement_date="2024-08-01")
		d2 = make_loan_disbursement_entry(loan.name, 25000, disbursement_date="2024-08-11")

		loan.reload()
		self.assertEqual(loan.status, "Disbursed")
		self.assertEqual(loan.total_payment, 50000)
		self.assertEqual(get_disbursal_amount(loan.name), (0, 50000))
		self.assertEqual(frappe.db.get_value("Loan Disbursement", d1.name, "tranche_number"), 1)
		self.assertEqual(frappe.db.get_value("Loan Disbursement", d2.name, "tranche_number"), 2)


class TestSanctionedLoanDisbursement(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			2,
			"Customer",
			"2024-07-15",
			"2024-06-25",
			10,
		)
		loan.submit()
		cls.loan = loan.name

	def test_sales_invoice_created_on_loan_disbursement_with_charges(self):
		loan = frappe.get_doc("Loan", self.loan)

		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2024-06-25",
			repayment_start_date="2024-07-15",
			loan_disbursement_charges=[{"charge": "Processing Fee", "amount": 5000}],
		)

		invoices = frappe.get_all(
			"Sales Invoice",
			filters={
				"docstatus": 1,
				"customer": "_Test Customer 1",
				"loan": loan.name,
			},
		)

		self.assertTrue(
			len(invoices) == 1, "Expected 1 Sales Invoice to be created for Loan Disbursement charge."
		)

	def test_tranche_number_assignment_on_loan_disbursement(self):
		loan = frappe.get_doc("Loan", self.loan)

		disbursement_1 = make_loan_disbursement_entry(
			loan.name,
			50000,
			disbursement_date="2024-07-15",
			repayment_start_date="2024-08-05",
		)

		disbursement_2 = make_loan_disbursement_entry(
			loan.name,
			30000,
			disbursement_date="2024-07-20",
			repayment_start_date="2024-08-05",
		)

		disbursement_3 = make_loan_disbursement_entry(
			loan.name,
			20000,
			disbursement_date="2024-07-10",
			repayment_start_date="2024-08-05",
		)

		disbursement_1.load_from_db()
		disbursement_2.load_from_db()
		disbursement_3.load_from_db()

		self.assertEqual(disbursement_1.tranche_number, 2)
		self.assertEqual(disbursement_2.tranche_number, 3)
		self.assertEqual(disbursement_3.tranche_number, 1)

		schedules_before = frappe.get_all(
			"Loan Repayment Schedule",
			filters={"loan": loan.name, "docstatus": 1},
			fields=["status", "loan_disbursement"],
		)
		status_map_before = {s.loan_disbursement: s.status for s in schedules_before}

		self.assertEqual(status_map_before.get(disbursement_1.name), "Outdated")
		self.assertEqual(status_map_before.get(disbursement_2.name), "Active")
		self.assertEqual(status_map_before.get(disbursement_3.name), "Outdated")

		disbursement_3.cancel()

		disbursement_1.load_from_db()
		disbursement_2.load_from_db()
		disbursement_3.load_from_db()

		self.assertEqual(disbursement_1.tranche_number, 1)
		self.assertEqual(disbursement_2.tranche_number, 2)
		self.assertEqual(disbursement_3.tranche_number, 0)

		schedules_after = frappe.get_all(
			"Loan Repayment Schedule",
			filters={"loan": loan.name, "docstatus": 1},
			fields=["status", "loan_disbursement"],
		)
		status_map_after = {s.loan_disbursement: s.status for s in schedules_after}

		self.assertEqual(status_map_after.get(disbursement_1.name), "Outdated")
		self.assertEqual(status_map_after.get(disbursement_2.name), "Active")

	def test_cancel_on_loan_disbursement_with_missing_repayment_schedule(self):
		loan = frappe.get_doc("Loan", self.loan)

		disbursement = make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2024-06-25",
			repayment_start_date="2024-07-15",
		)

		schedule_name = frappe.db.get_value(
			"Loan Repayment Schedule",
			{"loan_disbursement": disbursement.name, "docstatus": 1},
			"name",
		)
		schedule = frappe.get_doc("Loan Repayment Schedule", schedule_name)

		self.assertRaises(frappe.ValidationError, schedule.cancel)

		frappe.db.sql("delete from `tabRepayment Schedule` where parent=%s", schedule_name)
		frappe.db.sql("delete from `tabLoan Repayment Schedule` where name=%s", schedule_name)

		disbursement.cancel()

		disbursement.load_from_db()
		loan.reload()
		self.assertEqual(disbursement.docstatus, 2)
		self.assertEqual(loan.status, "Sanctioned")
		self.assertEqual(loan.total_payment, 0)
		self.assertEqual(loan.total_interest_payable, 0)

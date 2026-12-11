# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import get_datetime

from lending.loan_management.doctype.loan_demand.loan_demand import create_loan_demand
from lending.loan_management.doctype.loan_repayment.loan_repayment import calculate_amounts
from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
	process_daily_loan_demands,
)
from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
	process_loan_interest_accrual_for_loans,
)
from lending.tests.test_utils import (
	create_loan,
	create_loan_write_off,
	create_repayment_entry,
	make_loan_disbursement_entry,
	set_loan_accrual_frequency,
)
from lending.tests.utils import LendingTestSuite


class TestLoanWriteOff(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

	def test_loan_write_off_status_on_submit_and_cancel(self):
		loan = create_loan(
			"_Test Customer 2",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			4,
			"Customer",
			repayment_start_date="2026-10-04",
			posting_date="2026-09-03",
			rate_of_interest=25,
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2026-09-03", repayment_start_date="2026-10-04"
		)
		loan_write_1 = create_loan_write_off(loan.name, "2026-10-04", write_off_amount=50000)
		loan.load_from_db()
		self.assertEqual(loan.status, "Written Off")

		loan_write_1.cancel()
		loan.load_from_db()
		self.assertEqual(loan.status, "Disbursed")

		loan_write_1 = create_loan_write_off(loan.name, "2026-10-04", write_off_amount=50000)
		loan_write_2 = create_loan_write_off(loan.name, "2026-10-04", write_off_amount=50000)

		loan.load_from_db()
		self.assertEqual(loan.status, "Written Off")

		loan_write_2.cancel()
		loan.load_from_db()
		self.assertEqual(loan.status, "Written Off")

		loan_write_1.cancel()
		loan.load_from_db()
		self.assertEqual(loan.status, "Disbursed")

		loan_repayments = frappe.db.get_all(
			"Loan Repayment",
			filters={
				"against_loan": loan.name,
				"value_date": ("<=", get_datetime("2026-10-04")),
				"docstatus": 2,
				"is_write_off_waiver": 1,
			},
			pluck="name",
		)
		self.assertEqual(len(loan_repayments), 2)

	def test_interest_waiver_and_write_off_of_demand_loan(self):
		frappe.db.set_value(
			"Loan Product",
			"Demand Loan",
			"collection_offset_sequence_for_standard_asset",
			"Test EMI Based Standard Loan Demand Offset Order",
		)
		loan = create_loan(
			"_Test Customer 2",
			"Demand Loan",
			100000,
			None,
			posting_date="2024-08-01",
			repayment_start_date="2024-08-01",
			rate_of_interest=12,
		)
		loan.submit()
		make_loan_disbursement_entry(loan.name, loan.loan_amount, disbursement_date="2024-08-01")
		process_loan_interest_accrual_for_loans(
			posting_date="2024-08-31", loan=loan.name, company="_Test Company"
		)
		process_daily_loan_demands(posting_date="2024-09-01", loan=loan.name)

		def interest_due(date):
			return calculate_amounts(loan.name, date)["interest_amount"]

		due = interest_due("2024-09-01")
		self.assertGreater(due, 0)

		waiver = create_repayment_entry(loan.name, "2024-09-01", 100, repayment_type="Interest Waiver")
		waiver.submit()
		self.assertAlmostEqual(interest_due("2024-09-01"), due - 100, 2)

		# The write off demands the interest accrued after the last demand, then waives all of it
		process_loan_interest_accrual_for_loans(
			posting_date="2024-09-10", loan=loan.name, company="_Test Company"
		)
		write_off = create_loan_write_off(loan.name, "2024-09-11", write_off_amount=100000)
		self.assertEqual(interest_due("2024-09-11"), 0)

		write_off.cancel()

		# Data Import makes the opening interest of a demand loan as an EMI demand
		create_loan_demand(loan.name, "2024-09-11", "EMI", "Interest", 100, is_imported=1)
		due = interest_due("2024-09-11")
		self.assertGreater(due, 100)

		repayment = create_repayment_entry(loan.name, "2024-09-11", due)
		repayment.submit()
		self.assertAlmostEqual(repayment.total_interest_paid, due, 2)
		self.assertEqual(interest_due("2024-09-11"), 0)

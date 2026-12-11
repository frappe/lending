# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import get_datetime

from lending.tests.test_utils import (
	create_loan,
	create_loan_write_off,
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

	def test_employee_loan_closed_on_write_off(self):
		if not frappe.db.has_column("Loan", "repay_from_salary"):
			from frappe.custom.doctype.custom_field.custom_field import create_custom_field

			create_custom_field(
				"Loan",
				{"fieldname": "repay_from_salary", "fieldtype": "Check", "label": "Repay From Salary"},
			)

		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "Test Loan Employee",
				"company": "_Test Company",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"status": "Active",
			}
		).insert(ignore_mandatory=True)

		loan = create_loan(
			employee.name,
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			4,
			"Employee",
			repayment_start_date="2026-10-04",
			posting_date="2026-09-03",
			rate_of_interest=0,
		)
		loan.submit()
		frappe.db.set_value("Loan", loan.name, "repay_from_salary", 1)

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2026-09-03", repayment_start_date="2026-10-04"
		)
		write_off = frappe.new_doc("Loan Write Off")
		write_off.loan = loan.name
		write_off.value_date = "2026-10-04"
		write_off.company = "_Test Company"
		write_off.write_off_account = "Write Off Account - _TC"
		write_off.is_settlement_write_off = 1
		write_off.write_off_amount = 100000
		write_off.save()
		write_off.submit()

		loan.load_from_db()
		self.assertEqual(loan.status, "Closed")


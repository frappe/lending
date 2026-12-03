# Copyright (c) 2023, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.utils import flt

from lending.loan_management.doctype.loan_repayment.loan_repayment import calculate_amounts
from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
	process_daily_loan_demands,
)
from lending.patches.v16_0 import create_demands_for_v15_accrued_installments as v15_demands_patch
from lending.tests.test_utils import create_loan, make_loan_disbursement_entry
from lending.tests.utils import LendingTestSuite


class TestLoanDemand(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		"""A loan migrated from version 15 with four accrued installments: paid, partly paid,
		interest waived and unpaid. The version 15 columns are not on a fresh site, so the patch
		is given their rows."""
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			120000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2024-12-05",
			posting_date="2024-11-05",
			rate_of_interest=12,
			applicant_type="Customer",
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-11-05", repayment_start_date="2024-12-05"
		)

		cls.loan = loan.name
		schedule = frappe.get_doc("Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1})
		cls.rows = [row for row in schedule.repayment_schedule if row.principal_amount]

		accruals, payments = [], []
		v15_payments = (
			("Normal Repayment", cls.rows[0].interest_amount, cls.rows[0].principal_amount),
			("Normal Repayment", cls.rows[1].interest_amount, 5000),
			("Interest Waiver", cls.rows[2].interest_amount, 0),
			None,
		)

		for row, payment in zip(cls.rows, v15_payments):
			frappe.db.set_value("Repayment Schedule", row.name, "demand_generated", 1)
			accrual = frappe.generate_hash(length=10)
			accruals.append(
				frappe._dict(
					name=accrual,
					loan=loan.name,
					interest_amount=row.interest_amount,
					payable_principal_amount=row.principal_amount,
					schedule_row=row.name,
					payment_date=row.payment_date,
					schedule=schedule.name,
					loan_disbursement=schedule.loan_disbursement,
				)
			)

			if not payment:
				continue

			repayment_type, paid_interest, paid_principal = payment
			repayment = frappe.get_doc(
				{
					"doctype": "Loan Repayment",
					"name": frappe.generate_hash(length=10),
					"against_loan": loan.name,
					"repayment_type": repayment_type,
					"posting_date": row.payment_date,
					"value_date": row.payment_date,
					"amount_paid": paid_interest + paid_principal,
					"docstatus": 1,
					"repayment_details": [{"name": frappe.generate_hash(length=10), "docstatus": 1}],
				}
			)
			repayment.db_insert()
			repayment.repayment_details[0].db_insert()
			payments.append(
				frappe._dict(
					name=repayment.repayment_details[0].name,
					parent=repayment.name,
					loan_interest_accrual=accrual,
					paid_interest_amount=paid_interest,
					paid_principal_amount=paid_principal,
					repayment_type=repayment_type,
				)
			)

		cls.part_paid_repayment = payments[1].parent

		with (
			patch.object(v15_demands_patch, "has_v15_accrual_columns", return_value=True),
			patch.object(v15_demands_patch, "query_v15_accruals", return_value=accruals),
			patch.object(v15_demands_patch, "get_v15_payments", return_value=payments),
		):
			# The second run must not make the demands again
			v15_demands_patch.execute()
			v15_demands_patch.execute()

	def test_demands_made_for_installments_accrued_in_v15(self):
		paid, part_paid, waived, unpaid = self.rows[:4]

		dues = calculate_amounts(self.loan, unpaid.payment_date)
		expected_due = part_paid.principal_amount - 5000 + waived.principal_amount + unpaid.total_payment
		self.assertEqual(flt(dues["payable_amount"], 2), flt(expected_due, 2))

		demands = frappe.get_all(
			"Loan Demand", filters={"loan": self.loan, "docstatus": 1}, fields=["name", "is_imported"]
		)
		self.assertEqual(len(demands), 8)
		self.assertTrue(all(d.is_imported for d in demands))
		self.assertFalse(
			frappe.db.exists("GL Entry", {"voucher_no": ("in", [d.name for d in demands])}),
			"Version 15 already posted the GL for these dues",
		)

		waived_interest = frappe.db.get_value(
			"Loan Demand",
			{"repayment_schedule_detail": waived.name, "demand_subtype": "Interest"},
			["paid_amount", "waived_amount", "outstanding_amount"],
		)
		self.assertEqual(waived_interest, (0, waived.interest_amount, 0))

		counts = frappe.db.get_value(
			"Loan Repayment Schedule",
			{"loan": self.loan, "docstatus": 1},
			["total_installments_raised", "total_installments_paid", "total_installments_overdue"],
		)
		self.assertEqual(counts, (4, 1, 3))

	def test_next_installment_after_v15_accruals_gets_normal_demand(self):
		next_row = self.rows[4]
		dues_before = calculate_amounts(self.loan, next_row.payment_date)["payable_amount"]

		process_daily_loan_demands(posting_date=next_row.payment_date, loan=self.loan)

		dues = calculate_amounts(self.loan, next_row.payment_date)
		self.assertEqual(flt(dues["payable_amount"], 2), flt(dues_before + next_row.total_payment, 2))
		self.assertEqual(
			frappe.db.count(
				"Loan Demand", {"repayment_schedule_detail": next_row.name, "docstatus": 1, "is_imported": 0}
			),
			2,
		)

	def test_v15_repayment_linked_to_demands_can_be_reversed(self):
		"""Cancel and repost of a version 15 repayment must take its payment back off the demands"""
		row = self.rows[1]
		repayment = frappe.get_doc("Loan Repayment", self.part_paid_repayment)

		linked = {d.demand_subtype: (d.loan_demand, d.paid_amount) for d in repayment.repayment_details}
		for subtype, paid_amount in (("Interest", row.interest_amount), ("Principal", 5000)):
			demand = frappe.db.get_value(
				"Loan Demand", {"repayment_schedule_detail": row.name, "demand_subtype": subtype}
			)
			self.assertEqual(linked[subtype], (demand, paid_amount))

		dues_before = calculate_amounts(self.loan, row.payment_date)["payable_amount"]

		# The same step cancel and repost run on a repayment
		repayment.update_demands(cancel=1)

		dues = calculate_amounts(self.loan, row.payment_date)
		self.assertEqual(flt(dues["payable_amount"], 2), flt(dues_before + row.interest_amount + 5000, 2))

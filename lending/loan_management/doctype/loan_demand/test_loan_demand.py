# Copyright (c) 2023, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

<<<<<<< HEAD
# import frappe
from frappe.tests.utils import FrappeTestCase


class TestLoanDemand(FrappeTestCase):
	pass
=======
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
	def test_demands_made_for_installments_accrued_in_v15(self):
		loan = make_loan()
		rows = get_schedule_rows(loan)
		paid, part_paid, unpaid = rows[:3]

		# Version 15 accrued three installments: one paid, one partly paid, one unpaid
		accruals = [make_v15_accrual(loan, row) for row in (paid, part_paid, unpaid)]
		payments = [
			make_v15_payment(loan, accruals[0], "Normal Repayment", paid.interest_amount, paid.principal_amount),
			make_v15_payment(loan, accruals[1], "Normal Repayment", part_paid.interest_amount, 5000),
		]
		run_patch(accruals, payments)

		expected_due = flt(part_paid.principal_amount - 5000 + unpaid.total_payment, 2)
		dues = calculate_amounts(loan, unpaid.payment_date)
		self.assertEqual(flt(dues["payable_amount"], 2), expected_due)

		demands = get_demands(loan)
		self.assertEqual(len(demands), 6)
		self.assertTrue(all(d.is_imported for d in demands))
		self.assertFalse(
			frappe.db.exists("GL Entry", {"voucher_no": ("in", [d.name for d in demands])}),
			"Version 15 already posted the GL for these dues",
		)

		counts = frappe.db.get_value(
			"Loan Repayment Schedule",
			{"loan": loan, "docstatus": 1, "status": "Active"},
			["total_installments_raised", "total_installments_paid", "total_installments_overdue"],
		)
		self.assertEqual(counts, (3, 1, 2))

		# Running again makes no new demands
		run_patch(accruals, payments)
		self.assertEqual(len(get_demands(loan)), 6)

	def test_next_installment_after_v15_accruals_gets_normal_demand(self):
		loan = make_loan()
		rows = get_schedule_rows(loan)
		run_patch([make_v15_accrual(loan, rows[0])])

		process_daily_loan_demands(posting_date=rows[1].payment_date, loan=loan)

		dues = calculate_amounts(loan, rows[1].payment_date)
		self.assertEqual(
			flt(dues["payable_amount"], 2), flt(rows[0].total_payment + rows[1].total_payment, 2)
		)
		self.assertEqual(len(get_demands(loan)), 4)

	def test_v15_repayment_linked_to_demands_can_be_reversed(self):
		"""Cancel and repost of a version 15 repayment must take its payment back off the demands"""
		loan = make_loan()
		row = get_schedule_rows(loan)[0]
		accrual = make_v15_accrual(loan, row)
		payment = make_v15_payment(loan, accrual, "Normal Repayment", row.interest_amount, 5000)

		run_patch([accrual], [payment])

		repayment = frappe.get_doc("Loan Repayment", payment.parent)
		linked = {d.demand_subtype: (d.loan_demand, d.paid_amount) for d in repayment.repayment_details}
		self.assertEqual(linked["Interest"], (get_demand(row, "Interest"), row.interest_amount))
		self.assertEqual(linked["Principal"], (get_demand(row, "Principal"), 5000))

		# The same step cancel and repost run on a repayment
		repayment.update_demands(cancel=1)

		dues = calculate_amounts(loan, row.payment_date)
		self.assertEqual(flt(dues["payable_amount"], 2), flt(row.total_payment, 2))

	def test_cancelled_v15_repayment_does_not_count_as_paid(self):
		"""Version 15 could leave a paid amount on the accrual after its repayment was cancelled"""
		loan = make_loan()
		row = get_schedule_rows(loan)[0]
		accrual = make_v15_accrual(loan, row)
		cancelled = make_v15_payment(loan, accrual, "Normal Repayment", row.interest_amount, 0)
		frappe.db.set_value("Loan Repayment", cancelled.parent, "docstatus", 2)

		# The patch reads only submitted repayments, so the cancelled one is not given here
		run_patch([accrual], [])

		dues = calculate_amounts(loan, row.payment_date)
		self.assertEqual(flt(dues["payable_amount"], 2), flt(row.total_payment, 2))

	def test_v15_interest_waiver_kept_as_waived_amount(self):
		loan = make_loan()
		row = get_schedule_rows(loan)[0]
		accrual = make_v15_accrual(loan, row)
		payment = make_v15_payment(loan, accrual, "Interest Waiver", row.interest_amount, 0)

		run_patch([accrual], [payment])

		demand = frappe.db.get_value(
			"Loan Demand",
			get_demand(row, "Interest"),
			["paid_amount", "waived_amount", "outstanding_amount"],
			as_dict=True,
		)
		self.assertEqual(
			(demand.paid_amount, demand.waived_amount, demand.outstanding_amount),
			(0, row.interest_amount, 0),
		)


def make_loan():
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
	return loan.name


def get_schedule_rows(loan):
	schedule = frappe.get_doc("Loan Repayment Schedule", {"loan": loan, "docstatus": 1, "status": "Active"})
	return [row for row in schedule.repayment_schedule if row.principal_amount]


def make_v15_accrual(loan, row):
	"""A row as the patch reads it from a version 15 Loan Interest Accrual"""
	frappe.db.set_value("Repayment Schedule", row.name, "demand_generated", 1)
	loan_disbursement = frappe.db.get_value("Loan Repayment Schedule", row.parent, "loan_disbursement")

	return frappe._dict(
		name=frappe.generate_hash(length=10),
		loan=loan,
		interest_amount=row.interest_amount,
		payable_principal_amount=row.principal_amount,
		schedule_row=row.name,
		payment_date=row.payment_date,
		schedule=row.parent,
		loan_disbursement=loan_disbursement,
	)


def make_v15_payment(loan, accrual, repayment_type, paid_interest, paid_principal):
	"""A submitted version 15 repayment with one row that paid the accrual"""
	repayment = frappe.get_doc(
		{
			"doctype": "Loan Repayment",
			"name": frappe.generate_hash(length=10),
			"against_loan": loan,
			"repayment_type": repayment_type,
			"posting_date": accrual.payment_date,
			"value_date": accrual.payment_date,
			"amount_paid": paid_interest + paid_principal,
			"docstatus": 1,
		}
	)
	repayment.db_insert()

	detail = frappe.get_doc(
		{
			"doctype": "Loan Repayment Detail",
			"name": frappe.generate_hash(length=10),
			"parent": repayment.name,
			"parenttype": "Loan Repayment",
			"parentfield": "repayment_details",
			"idx": 1,
			"docstatus": 1,
		}
	)
	detail.db_insert()

	return frappe._dict(
		name=detail.name,
		parent=repayment.name,
		loan_interest_accrual=accrual.name,
		paid_interest_amount=paid_interest,
		paid_principal_amount=paid_principal,
		repayment_type=repayment_type,
	)


def run_patch(accruals, payments=None):
	"""The version 15 columns are not on a fresh site, so their rows are given here"""
	with (
		patch.object(v15_demands_patch, "has_v15_accrual_columns", return_value=True),
		patch.object(v15_demands_patch, "query_v15_accruals", return_value=accruals),
		patch.object(v15_demands_patch, "get_v15_payments", return_value=payments or []),
	):
		v15_demands_patch.execute()


def get_demands(loan):
	return frappe.get_all(
		"Loan Demand",
		filters={"loan": loan, "docstatus": 1, "demand_type": "EMI"},
		fields=["name", "is_imported"],
	)


def get_demand(row, demand_subtype):
	return frappe.db.get_value(
		"Loan Demand",
		{"repayment_schedule_detail": row.name, "demand_subtype": demand_subtype, "docstatus": 1},
	)
>>>>>>> 244b6d7 (fix: make loan demands for installments accrued in version 15)

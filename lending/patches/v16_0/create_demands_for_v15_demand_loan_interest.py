from collections import defaultdict
from itertools import groupby

import frappe
from frappe.utils import flt

from lending.patches.v16_0.create_demands_for_v15_accrued_installments import (
	OPEN_LOAN_STATUSES,
	get_v15_payments,
	has_v15_accrual_columns,
	sum_paid,
)


def execute():
	"""Version 15 took every interest accrual of a demand loan as due. Version 16 reads dues only
	from Loan Demand, so the unpaid interest of these loans was lost after migrate."""
	if not has_v15_accrual_columns():
		return

	for loan, accruals in groupby(get_v15_accruals(), key=lambda row: row.loan):
		make_demands_for_loan(loan, list(accruals))


def get_v15_accruals():
	"""Only version 15 set a due date on accruals"""
	LIA = frappe.qb.DocType("Loan Interest Accrual")
	Loan = frappe.qb.DocType("Loan")
	LoanDemand = frappe.qb.DocType("Loan Demand")

	loans_with_demands = (
		frappe.qb.from_(LoanDemand)
		.select(LoanDemand.loan)
		.where(LoanDemand.docstatus == 1)
		.where(LoanDemand.is_imported == 1)
		.where(LoanDemand.loan.isnotnull())
	)

	return (
		frappe.qb.from_(LIA)
		.inner_join(Loan)
		.on(Loan.name == LIA.loan)
		.select(LIA.name, LIA.loan, LIA.due_date, LIA.interest_amount)
		.where(LIA.docstatus == 1)
		.where(LIA.due_date.isnotnull())
		.where(LIA.interest_amount > 0)
		.where(Loan.docstatus == 1)
		.where(Loan.is_term_loan == 0)
		.where(Loan.status.isin(OPEN_LOAN_STATUSES))
		.where(Loan.name.notin(loans_with_demands))
		.orderby(LIA.loan)
		.orderby(LIA.due_date)
		.run(as_dict=True)
	)


def make_demands_for_loan(loan, accruals):
	"""One loan at a time, so a bad loan is logged and does not stop the others"""
	frappe.db.savepoint("v15_interest_demands")

	try:
		payments = defaultdict(list)
		for payment in get_v15_payments(loan, [row.name for row in accruals]):
			payments[payment.loan_interest_accrual].append(payment)

		for row in accruals:
			link_payments(make_demand(row, payments[row.name]), payments[row.name])
	except Exception:
		frappe.db.rollback(save_point="v15_interest_demands")
		frappe.log_error(
			title="Could not make Loan Demands for version 15 interest",
			reference_doctype="Loan",
			reference_name=loan,
		)


def make_demand(row, payments):
	"""Imported, as version 15 already posted the GL"""
	amount = flt(row.interest_amount, frappe.get_precision("Loan Demand", "demand_amount"))
	waived = min(sum_paid(payments, "paid_interest_amount", waiver=True), amount)
	paid = min(sum_paid(payments, "paid_interest_amount", waiver=False), amount - waived)

	demand = frappe.get_doc(
		{
			"doctype": "Loan Demand",
			"loan": row.loan,
			"demand_date": row.due_date,
			"demand_type": "Normal",
			"demand_subtype": "Interest",
			"demand_amount": amount,
			"paid_amount": paid,
			"is_imported": 1,
		}
	)
	demand.submit()

	if waived:
		demand.db_set({"waived_amount": waived, "outstanding_amount": amount - paid - waived})

	return demand.name


def link_payments(demand, payments):
	for payment in payments:
		if flt(payment.paid_interest_amount):
			frappe.db.set_value(
				"Loan Repayment Detail",
				payment.name,
				{
					"loan_demand": demand,
					"paid_amount": payment.paid_interest_amount,
					"demand_type": "Normal",
					"demand_subtype": "Interest",
				},
				update_modified=False,
			)

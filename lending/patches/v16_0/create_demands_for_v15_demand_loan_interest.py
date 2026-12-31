from itertools import groupby

import frappe

from lending.patches.v16_0.create_demands_for_v15_accrued_installments import (
	OPEN_LOAN_STATUSES,
	has_v15_accrual_columns,
	make_demands_for_loan,
)


def execute():
	"""Version 15 took every interest accrual of a demand loan as due. Version 16 reads dues only
	from Loan Demand, so the unpaid interest of these loans was lost after migrate."""
	if not has_v15_accrual_columns():
		return

	# ERPNext version 13 and 14 accruals had no due date
	if not frappe.db.has_column("Loan Interest Accrual", "due_date"):
		return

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

	# Only version 15 set a due date on accruals
	accruals = (
		frappe.qb.from_(LIA)
		.inner_join(Loan)
		.on(Loan.name == LIA.loan)
		.select(LIA.name, LIA.loan, LIA.due_date.as_("payment_date"), LIA.interest_amount)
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

	for loan, rows in groupby(accruals, key=lambda row: row.loan):
		make_demands_for_loan(loan, list(rows), demand_type="Normal")

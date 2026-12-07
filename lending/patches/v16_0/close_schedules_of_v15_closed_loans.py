import frappe

from lending.patches.v16_0.create_demands_for_v15_accrued_installments import (
	has_v15_accrual_columns,
)

CLOSED_LOAN_STATUSES = ("Closed", "Loan Closure Requested")


def execute():
	"""Version 15 closed the loan but not its repayment schedule. Version 16 reopens a loan on
	repayment cancel only when its schedule is closed, so the loan stayed closed with dues."""
	if not has_v15_accrual_columns():
		return

	LRS = frappe.qb.DocType("Loan Repayment Schedule")
	Loan = frappe.qb.DocType("Loan")

	closed_loans = (
		frappe.qb.from_(Loan)
		.select(Loan.name)
		.where(Loan.docstatus == 1)
		.where(Loan.status.isin(CLOSED_LOAN_STATUSES))
	)

	(
		frappe.qb.update(LRS)
		.set(LRS.status, "Closed")
		.where(LRS.docstatus == 1)
		.where(LRS.status == "Active")
		.where(LRS.loan.isin(closed_loans))
		.run()
	)

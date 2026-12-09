import frappe

from lending.patches.v16_0.create_demands_for_v15_accrued_installments import (
	has_v15_accrual_columns,
)


def execute():
	"""Version 16 stops accrual, repayment and salary slips when a company has no Loan Accrual
	Frequency, and version 15 never set it. Version 15 booked interest about once a month (on each
	installment's due date for term loans, monthly for demand loans), so Monthly is the closest."""
	if not has_v15_accrual_columns():
		return

	Company = frappe.qb.DocType("Company")
	(
		frappe.qb.update(Company)
		.set(Company.loan_accrual_frequency, "Monthly")
		.where(Company.loan_accrual_frequency.isnull() | (Company.loan_accrual_frequency == ""))
		.run()
	)

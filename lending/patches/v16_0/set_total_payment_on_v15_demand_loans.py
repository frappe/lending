import frappe

from lending.patches.v16_0.create_demands_for_v15_accrued_installments import (
	has_v15_accrual_columns,
)


def execute():
	"""Version 15 kept the full loan amount in total payment of a demand loan. Version 16 keeps the
	disbursed amount and reads it in pending principal once the loan is no longer partly disbursed,
	so the undisbursed amount showed as pending and was written off on loan closure."""
	if not has_v15_accrual_columns():
		return

	Loan = frappe.qb.DocType("Loan")
	(
		frappe.qb.update(Loan)
		.set(Loan.total_payment, Loan.disbursed_amount)
		.where(Loan.docstatus == 1)
		.where(Loan.is_term_loan == 0)
		.where(Loan.repayment_schedule_type.isnull() | (Loan.repayment_schedule_type != "Line of Credit"))
		.where(Loan.disbursed_amount > 0)
		.where(Loan.total_payment != Loan.disbursed_amount)
		.run()
	)

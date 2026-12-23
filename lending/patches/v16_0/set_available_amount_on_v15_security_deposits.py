import frappe

from lending.patches.v16_0.create_demands_for_v15_accrued_installments import (
	has_v15_accrual_columns,
)


def execute():
	"""Version 15 had no available amount on security deposits, it used deposit minus allocated.
	Version 16 reads only the available amount, so v15 deposits showed 0."""
	if not has_v15_accrual_columns():
		return

	# a version 16 deposit with 0 available and no refund is fully allocated, so it is left alone
	SecurityDeposit = frappe.qb.DocType("Loan Security Deposit")
	(
		frappe.qb.update(SecurityDeposit)
		.set(SecurityDeposit.available_amount, SecurityDeposit.deposit_amount - SecurityDeposit.allocated_amount)
		.where(SecurityDeposit.docstatus == 1)
		.where(SecurityDeposit.available_amount == 0)
		.where(SecurityDeposit.refund_amount == 0)
		.where(SecurityDeposit.deposit_amount > SecurityDeposit.allocated_amount)
		.run()
	)

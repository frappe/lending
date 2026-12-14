import frappe
from frappe.query_builder.functions import Sum

from lending.patches.v16_0.create_demands_for_v15_accrued_installments import (
	has_v15_accrual_columns,
)

# version 15 document -> (amount field, Loan field that version 16 reads in pending principal)
V15_DOCUMENTS = {
	"Loan Write Off": ("write_off_amount", "credit_adjustment_amount"),
	"Loan Refund": ("refund_amount", "debit_adjustment_amount"),
}


def execute():
	"""Version 15 took the written off amount out of pending principal and added refunds back.
	Version 16 reads neither, so principal written off in version 15 became pending again and a
	refund showed as negative pending principal. The ledger is already right: a version 15 write
	off credited the loan account like a credit adjustment, and a refund debited it like a debit
	adjustment. So both are added to the loan's adjustment amounts, which version 16 reads in
	pending principal."""
	if not has_v15_accrual_columns():
		return

	Loan = frappe.qb.DocType("Loan")
	for doctype, (amount_field, loan_field) in V15_DOCUMENTS.items():
		for loan, amount in get_v15_amounts(doctype, amount_field):
			frappe.qb.update(Loan).set(Loan[loan_field], Loan[loan_field] + amount).where(
				Loan.name == loan
			).run()


def get_v15_amounts(doctype, amount_field):
	"""Version 16 fetches the loan product on every write off and refund, so an empty one marks
	a document made in version 15"""
	Doc = frappe.qb.DocType(doctype)
	return (
		frappe.qb.from_(Doc)
		.select(Doc.loan, Sum(Doc[amount_field]))
		.where(Doc.docstatus == 1)
		.where(Doc.loan_product.isnull() | (Doc.loan_product == ""))
		.groupby(Doc.loan)
		.having(Sum(Doc[amount_field]) != 0)
		.run()
	)

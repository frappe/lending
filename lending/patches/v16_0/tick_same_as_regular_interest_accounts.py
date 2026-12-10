import frappe

ADDITIONAL_INTEREST_ACCOUNTS = (
	"additional_interest_income",
	"additional_interest_accrued",
	"additional_interest_receivable",
	"additional_interest_suspense",
	"additional_interest_waiver",
)


def execute():
	"""Products with no additional interest account could not accrue interest on overdue loans
	with penalty (all products from version 15). They now use the regular interest accounts, as
	the checkbox says. Products with any additional interest account set are not changed."""
	LoanProduct = frappe.qb.DocType("Loan Product")
	query = frappe.qb.update(LoanProduct).set(LoanProduct.same_as_regular_interest_accounts, 1)
	for field in ADDITIONAL_INTEREST_ACCOUNTS:
		query = query.where(LoanProduct[field].isnull() | (LoanProduct[field] == ""))
	query.run()

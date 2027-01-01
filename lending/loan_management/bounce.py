# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt, today

from lending.loan_management.utils import loan_accounting_enabled


def raise_bounce_charge(loan: str, base_amount: float, remarks: str) -> str:
	"""Raise the bounce charge as a Sales Invoice on the loan, which raises a Charges demand."""
	charge = frappe.db.get_single_value("Lending Settings", "bounce_charge_type")
	if not charge:
		frappe.throw(_("Set a Bounce Charge in Lending Settings first."))

	loan_details = frappe.db.get_value(
		"Loan", loan, ["applicant_type", "applicant", "loan_product", "company"], as_dict=True
	)
	if loan_details.applicant_type != "Customer":
		frappe.throw(_("A bounce charge can be raised only for a loan given to a Customer."))

	# Without loan accounting no demand comes from the invoice, so the charge would never be collected.
	if not loan_accounting_enabled(loan_details.company):
		frappe.throw(
			_("Loan accounting is off for {0}. Use Apply Charge on the loan for the bounce charge.").format(
				loan_details.company
			)
		)

	amount, income_account = get_bounce_charge_amount(loan_details.loan_product, charge, base_amount)
	if amount <= 0:
		frappe.throw(
			_("No bounce charge amount is set for {0} on Loan Product {1}.").format(
				charge, loan_details.loan_product
			)
		)

	invoice = frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"customer": loan_details.applicant,
			"loan": loan,
			"company": loan_details.company,
			"posting_date": today(),
			"value_date": today(),
			"due_date": today(),
			"conversion_rate": 1,
			"ignore_default_payment_terms_template": 1,
			"remarks": remarks,
			"items": [{"item_code": charge, "qty": 1, "rate": amount, "income_account": income_account}],
		}
	)
	invoice.insert(ignore_permissions=True)
	invoice.submit()

	return invoice.name


def get_bounce_charge_amount(loan_product: str, charge: str, base_amount: float) -> tuple[float, str | None]:
	row = frappe.db.get_value(
		"Loan Charges",
		{"parent": loan_product, "parenttype": "Loan Product", "charge_type": charge},
		["charge_based_on", "amount", "percentage", "income_account"],
		as_dict=True,
	)

	if not row:
		return 0, None

	if row.charge_based_on == "Percentage":
		return flt(base_amount) * flt(row.percentage) / 100, row.income_account

	return flt(row.amount), row.income_account

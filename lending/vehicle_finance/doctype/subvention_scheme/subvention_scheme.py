# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate


class SubventionScheme(Document):
	def validate(self):
		if self.valid_upto and getdate(self.valid_upto) < getdate(self.valid_from):
			frappe.throw(_("Valid Upto cannot be before Valid From"))

		if self.basis == "Percentage of Finance Amount":
			self.amount_per_vehicle = 0
			if not 0 < flt(self.rate) <= 100:
				frappe.throw(_("Rate must be more than 0% and at most 100%"))
		else:
			self.rate = 0
			if flt(self.amount_per_vehicle) <= 0:
				frappe.throw(_("Enter the Amount per Vehicle"))

		if self.subvention_source == "Dealer":
			self.oem = None
		else:
			self.dealer = None


SCHEME_FIELDS = [
	"name",
	"subvention_source",
	"dealer",
	"oem",
	"disabled",
	"valid_from",
	"valid_upto",
	"vehicle_make",
	"loan_product",
	"basis",
	"rate",
	"amount_per_vehicle",
]


def get_vehicle_subvention(scheme, finance_amount):
	if scheme.basis == "Percentage of Finance Amount":
		return flt(finance_amount) * flt(scheme.rate) / 100
	return flt(scheme.amount_per_vehicle)


def get_scheme_problem(scheme, dealer, loan_product, on_date):
	# Why the scheme cannot apply to an order from this dealer on this loan product and date, or None
	on_date = getdate(on_date)
	if scheme.disabled:
		return _("it is disabled")
	if getdate(scheme.valid_from) > on_date or (scheme.valid_upto and getdate(scheme.valid_upto) < on_date):
		return _("it is not valid on {0}").format(frappe.format_value(on_date, {"fieldtype": "Date"}))
	if scheme.subvention_source == "Dealer" and scheme.dealer != dealer:
		return _("it is paid by dealer {0}").format(scheme.dealer)
	if scheme.loan_product and scheme.loan_product != loan_product:
		return _("it covers Loan Product {0} only").format(scheme.loan_product)
	return None

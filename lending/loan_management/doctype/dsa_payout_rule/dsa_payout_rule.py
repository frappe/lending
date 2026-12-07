# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, fmt_money, getdate

RULE_FIELDS = [
	"name",
	"dsa",
	"loan_product",
	"valid_from",
	"valid_upto",
	"basis",
	"rate",
	"amount_per_loan",
	"minimum_payout",
	"maximum_payout",
	"clawback_months",
]


class DSAPayoutRule(Document):
	def validate(self):
		if self.valid_upto and getdate(self.valid_upto) < getdate(self.valid_from):
			frappe.throw(_("Valid Upto cannot be before Valid From"))

		if self.basis == "Percentage":
			self.amount_per_loan = 0
			if not 0 < flt(self.rate) <= 100:
				frappe.throw(_("Commission % must be more than 0% and at most 100%"))
		else:
			# A fixed amount is the same on every loan, so a minimum or maximum would do nothing
			self.rate = self.minimum_payout = self.maximum_payout = 0
			if flt(self.amount_per_loan) <= 0:
				frappe.throw(_("Enter the Commission per Loan"))

		if flt(self.maximum_payout) and flt(self.maximum_payout) < flt(self.minimum_payout):
			frappe.throw(_("Maximum per Loan cannot be less than Minimum per Loan"))
		if cint(self.clawback_months) < 0:
			frappe.throw(_("Clawback Within (Months) cannot be negative"))

		self.set_title()

	def set_title(self):
		if self.basis == "Percentage":
			commission = f"{flt(self.rate):g}%"
		else:
			commission = _("{0} per loan").format(fmt_money(self.amount_per_loan, precision=0))
		self.title = " · ".join(
			(commission, self.dsa or _("All DSAs"), self.loan_product or _("All products"))
		)


def get_rules():
	return frappe.get_all("DSA Payout Rule", filters={"disabled": 0}, fields=RULE_FIELDS)


def pick_rule(rules, dsa, loan_product, on_date):
	# The most specific rule valid on the date wins: DSA and product, then DSA, then product, then any
	on_date = getdate(on_date)
	best, best_rank = None, -1
	for rule in rules:
		if getdate(rule.valid_from) > on_date or (rule.valid_upto and getdate(rule.valid_upto) < on_date):
			continue
		if (rule.dsa and rule.dsa != dsa) or (rule.loan_product and rule.loan_product != loan_product):
			continue
		rank = (2 if rule.dsa else 0) + (1 if rule.loan_product else 0)
		if rank > best_rank or (rank == best_rank and getdate(rule.valid_from) > getdate(best.valid_from)):
			best, best_rank = rule, rank
	return best


def get_commission(rule, disbursed_amount):
	if rule.basis == "Percentage":
		commission = flt(disbursed_amount) * flt(rule.rate) / 100
	elif rule.basis == "Fixed Amount":
		commission = flt(rule.amount_per_loan)
	else:
		# A rule saved with a basis this code does not know must not pay a wrong amount silently
		frappe.throw(
			_("DSA Payout Rule {0} has an unknown Basis {1}. Open the rule and pick its Basis again.").format(
				frappe.bold(rule.name), frappe.bold(rule.basis)
			)
		)
	commission = max(commission, flt(rule.minimum_payout))
	if flt(rule.maximum_payout):
		commission = min(commission, flt(rule.maximum_payout))
	return flt(commission, 2)

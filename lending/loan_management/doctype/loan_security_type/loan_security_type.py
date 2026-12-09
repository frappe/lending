# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from lending.collateral.mutual_fund.pledge import update_securities


class LoanSecurityType(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		collateral_type: DF.Literal["", "Shares", "Mutual Fund", "Precious Metal", "Vehicle"]
		disabled: DF.Check
		fund_type: DF.Literal["", "Equity", "Debt", "Hybrid", "Other"]
		haircut: DF.Percent
		is_mutual_fund: DF.Check
		loan_security_type: DF.Data
		loan_to_value_ratio: DF.Percent
		max_exposure_per_security: DF.Currency
		max_single_security_pct: DF.Percent
		metal: DF.Literal["", "Gold", "Silver"]
		price_validity_days: DF.Int
		sell_ltv: DF.Percent
	# end: auto-generated types

	def before_validate(self):
		# A type saved before Collateral Type existed keeps its flag, and Fund Type is then required
		if (
			self.is_mutual_fund
			and not self.collateral_type
			and (self.is_new() or not self.has_value_changed("collateral_type"))
		):
			self.collateral_type = "Mutual Fund"
		clear_collateral_subtype(self)
		self.is_mutual_fund = self.collateral_type == "Mutual Fund"

	def validate(self):
		validate_sell_ltv(self)
		self.validate_collateral_subtype()

	def validate_collateral_subtype(self):
		if self.collateral_type == "Mutual Fund" and not self.fund_type:
			frappe.throw(
				_("Set the Fund Type for Loan Security Type {0}").format(frappe.bold(self.name)),
				frappe.MandatoryError,
				title=_("Fund Type Missing"),
			)
		if self.collateral_type == "Precious Metal" and not self.metal:
			frappe.throw(
				_("Set the Metal for Loan Security Type {0}").format(frappe.bold(self.name)),
				frappe.MandatoryError,
				title=_("Metal Missing"),
			)

	def on_update(self):
		update_securities(self)


def clear_collateral_subtype(doc):
	if doc.collateral_type != "Mutual Fund":
		doc.fund_type = None
	if doc.collateral_type != "Precious Metal":
		doc.metal = None


def validate_sell_ltv(doc):
	if flt(doc.sell_ltv) and flt(doc.sell_ltv) < flt(doc.loan_to_value_ratio):
		frappe.throw(
			_("Sell LTV {0}% cannot be lower than the Loan To Value Ratio {1}%").format(
				flt(doc.sell_ltv), flt(doc.loan_to_value_ratio)
			)
		)

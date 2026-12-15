# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import math

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate, nowdate

from lending.collateral.mutual_fund.folio import (
	get_folio_balances,
	get_mutual_fund_securities,
	split_by_folio,
	validate_folio_units,
)
from lending.collateral.mutual_fund.registry import validate_redemption
from lending.loan_management.collections import get_applicant_email
from lending.loan_management.doctype.loan_repayment.loan_repayment import calculate_amounts
from lending.loan_management.doctype.loan_security_price.loan_security_price import (
	get_loan_security_price_map,
)
from lending.loan_management.doctype.loan_security_release.loan_security_release import (
	get_current_pledges,
	get_pledged_security_qty,
	lock_applicant,
	update_sanctioned_loan_amount_for_applicant,
)
from lending.loan_management.doctype.loan_security_sale.proceeds import SaleProceeds
from lending.loan_management.doctype.loan_security_shortfall.loan_security_shortfall import (
	get_ltv_ratio_map,
	recheck_loan_shortfall,
)
from lending.vehicle_finance.doctype.vehicle_repossession.vehicle_repossession import (
	mark_vehicles_sold,
	unmark_vehicles_sold,
	validate_repossession_costs,
	validate_sale_cancel,
	validate_vehicle_sale,
)
from lending.vehicle_finance.loan_hooks import get_fixed_security_values

SALE_QTY_FIELDS = ("qty", "sold_qty")


class LoanSecuritySale(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from lending.loan_management.doctype.loan_security_sale_item.loan_security_sale_item import (
			LoanSecuritySaleItem,
		)
		from lending.loan_management.doctype.loan_security_sale_repayment.loan_security_sale_repayment import (
			LoanSecuritySaleRepayment,
		)

		amended_from: DF.Link | None
		amount_to_recover: DF.Currency
		applicant: DF.DynamicLink | None
		applicant_email: DF.Data | None
		applicant_type: DF.Literal["Employee", "Member", "Customer"]
		charge_voucher: DF.DynamicLink | None
		charge_voucher_type: DF.Link | None
		charges: DF.Currency
		company: DF.Link | None
		deductions: DF.Currency
		gross_proceeds: DF.Currency
		items: DF.Table[LoanSecuritySaleItem]
		loan: DF.Link
		loan_security_shortfall: DF.Link | None
		net_proceeds: DF.Currency
		overdue_dues: DF.Currency
		posting_date: DF.Date
		proceeds_date: DF.Date | None
		reason: DF.Literal["Margin Call Not Cured", "Loan Default", "Borrower Request"]
		redemption_reference: DF.Data | None
		repayments: DF.Table[LoanSecuritySaleRepayment]
		shortfall_amount: DF.Currency
		status: DF.Literal["Draft", "Sold", "Proceeds Applied", "Cancelled"]
		surplus_amount: DF.Currency
	# end: auto-generated types

	def validate(self):
		if self.docstatus == 0:
			self.status = "Draft"
			self.set_amount_to_recover()
			self.applicant_email = get_applicant_email(self.applicant_type, self.applicant)
		self.validate_shortfall_loan()
		self.validate_items()
		validate_vehicle_sale(self)
		self.set_proceeds()

	def before_submit(self):
		self.validate_sold_items()
		validate_repossession_costs(self)
		validate_redemption(self)
		# Checked at submit, because a draft can carry deductions before the sold qty is entered
		if flt(self.net_proceeds) < 0:
			frappe.throw(_("Deductions and Charges together cannot be more than the Gross Proceeds"))
		self.validate_shortfall_open()
		if flt(self.charges) and not frappe.db.get_single_value("Lending Settings", "sale_charge"):
			frappe.throw(_("Set the Sale Charge in Lending Settings to charge a fee on the sale"))

	def on_submit(self):
		self.db_set("status", "Sold")
		mark_vehicles_sold(self)
		self.update_assignment_status()
		update_sanctioned_loan_amount_for_applicant(self.applicant, self.applicant_type)
		if self.loan_security_shortfall:
			self.trigger_shortfall_sale()
		# The sold units no longer cover the loan, so the repayments must cure the larger gap
		recheck_loan_shortfall(self.loan)

	def on_cancel(self):
		validate_sale_cancel(self)
		self.db_set("status", "Cancelled")
		# The submitted sale links to its repayments and charge, so none can be cancelled before it
		for row in reversed(self.repayments):
			self.cancel_linked("Loan Repayment", row.loan_repayment)
		self.cancel_linked(self.charge_voucher_type, self.charge_voucher)
		self.update_assignment_status()
		# After the assignment status, which a cancel sets back to Pledged though the vehicle is still taken
		unmark_vehicles_sold(self)
		update_sanctioned_loan_amount_for_applicant(self.applicant, self.applicant_type)
		self.reopen_cured_shortfall()
		recheck_loan_shortfall(self.loan)

	def reopen_cured_shortfall(self):
		# Undoing the sale undoes its cure; the recheck closes it again if the loan is still covered
		if not self.loan_security_shortfall:
			return
		status, cure_method = frappe.db.get_value(
			"Loan Security Shortfall", self.loan_security_shortfall, ["status", "cure_method"]
		)
		if status == "Completed" and cure_method == "Sale":
			frappe.db.set_value(
				"Loan Security Shortfall",
				self.loan_security_shortfall,
				{"status": "Sale Triggered", "cure_method": None},
			)

	def cancel_linked(self, doctype, name):
		if name and frappe.db.get_value(doctype, name, "docstatus") == 1:
			frappe.get_doc(doctype, name).cancel()

	@frappe.whitelist()
	def prefill_items(self):
		self.set_amount_to_recover()
		pledged_qty_map = get_pledged_security_qty(loan=self.loan)
		# A vehicle is sold only after it is repossessed, so staff add it by hand; a fall in the
		# price of other collateral never picks it
		fixed_values = get_fixed_security_values(list(pledged_qty_map))
		price_map = get_loan_security_price_map(
			[security for security in pledged_qty_map if security not in fixed_values]
		)
		cover_map = self.get_cover_per_unit(price_map)

		holdings = sorted(
			(
				(security, flt(qty), flt(price_map.get(security)))
				for security, qty in pledged_qty_map.items()
				if flt(qty) > 0 and cover_map.get(security, 0) > 0
			),
			key=lambda holding: holding[1] * holding[2],
			reverse=True,
		)

		self.set("items", [])
		remaining = flt(self.amount_to_recover)
		for security, qty, price in holdings:
			if remaining <= 0:
				break
			sell_qty = min(qty, math.ceil(remaining / cover_map[security]))
			self.append(
				"items",
				{"loan_security": security, "pledged_qty": qty, "qty": sell_qty, "expected_price": price},
			)
			remaining -= sell_qty * cover_map[security]

		folio_balances = self.get_folio_balances()
		split_by_folio(self, "items", SALE_QTY_FIELDS, folio_balances)
		self.set_pledged_qty(pledged_qty_map, folio_balances)

	@frappe.whitelist()
	def apply_proceeds(self, proceeds_date: str | None = None):
		# A locking read sees a parallel click's commit, and the reload drops any values the client sent
		status = frappe.db.get_value(self.doctype, self.name, "status", for_update=True)
		self.reload()
		self.check_permission("submit")
		frappe.has_permission("Loan Repayment", "create", throw=True)
		if self.docstatus != 1 or status != "Sold":
			frappe.throw(_("Only a sold Loan Security Sale can apply its proceeds"))

		# Proceeds held back by a moratorium are applied later, on a date past its end
		proceeds_date = getdate(proceeds_date or self.posting_date)
		if proceeds_date < getdate(self.posting_date):
			frappe.throw(_("Proceeds Date cannot be before the Posting Date of the sale"))
		if proceeds_date > getdate(nowdate()):
			frappe.throw(_("Proceeds Date cannot be in the future"))

		surplus_amount = SaleProceeds(self, proceeds_date).apply()
		self.db_set(
			{"status": "Proceeds Applied", "surplus_amount": surplus_amount, "proceeds_date": proceeds_date}
		)

	def set_amount_to_recover(self):
		if not self.loan:
			return
		if self.loan_security_shortfall:
			self.shortfall_amount = frappe.db.get_value(
				"Loan Security Shortfall", self.loan_security_shortfall, "shortfall_amount"
			)
			# Repaid from the proceeds before the principal, so they do not cure the shortfall
			amounts = calculate_amounts(self.loan, self.posting_date or nowdate())
			self.overdue_dues = (
				flt(amounts["interest_amount"])
				+ flt(amounts["penalty_amount"])
				+ flt(amounts["total_charges_payable"])
			)
			self.amount_to_recover = (
				flt(self.shortfall_amount) + self.overdue_dues + flt(self.deductions) + flt(self.charges)
			)
		elif not flt(self.amount_to_recover):
			self.amount_to_recover = calculate_amounts(
				self.loan, self.posting_date or nowdate(), payment_type="Loan Closure"
			)["payable_amount"]

	def get_cover_per_unit(self, price_map):
		# Selling a unit also removes its LTV share from the allowed amount, so it cures less than its price
		if not self.loan_security_shortfall:
			return {security: flt(price) for security, price in price_map.items()}
		ltv_ratio_map = get_ltv_ratio_map(list(price_map))
		return {
			security: flt(price) * (100 - flt(ltv_ratio_map.get(security))) / 100
			for security, price in price_map.items()
		}

	def get_folio_balances(self, for_update=False):
		return get_folio_balances(
			list(get_mutual_fund_securities({row.loan_security for row in self.items})),
			loan=self.loan,
			exclude=self.name,
			for_update=for_update,
		)

	def set_pledged_qty(self, pledged_qty_map, folio_balances):
		for row in self.items:
			if row.mutual_fund_holding:
				row.pledged_qty = flt(folio_balances.get((row.loan_security, row.mutual_fund_holding)))
			else:
				row.pledged_qty = flt(pledged_qty_map.get(row.loan_security))

	def validate_items(self):
		submitting = self.docstatus == 1
		if submitting:
			# Same lock order as a release approval: Loan, then applicant
			frappe.db.get_value("Loan", self.loan, "name", for_update=True)
			lock_applicant(self.applicant_type, self.applicant)
			# A plain read would see this transaction's snapshot, from before a release or
			# sale that committed while this submit waited for the lock
			pledged_qty_map = get_current_pledges(loan=self.loan, for_update=True)
		else:
			pledged_qty_map = get_pledged_security_qty(loan=self.loan)

		folio_balances = self.get_folio_balances(for_update=submitting)
		split_by_folio(self, "items", SALE_QTY_FIELDS, folio_balances)
		self.set_pledged_qty(pledged_qty_map, folio_balances)

		securities = [row.loan_security for row in self.items]
		price_map = get_loan_security_price_map(securities)
		# A vehicle has no market price: its pledged value is what the sale is expected to fetch
		price_map.update(get_fixed_security_values(securities))
		listed = set()
		sell_qty = {}
		for row in self.items:
			# A mutual fund scheme can repeat, once for each folio
			key = (row.loan_security, row.mutual_fund_holding or "")
			if key in listed:
				frappe.throw(
					_("Row {0}: Loan Security {1} is added more than once").format(
						row.idx, frappe.bold(row.loan_security)
					)
				)
			listed.add(key)

			row.expected_price = flt(price_map.get(row.loan_security))
			sell_qty[row.loan_security] = sell_qty.get(row.loan_security, 0) + max(
				flt(row.qty), flt(row.sold_qty)
			)
			pledged_qty = flt(pledged_qty_map.get(row.loan_security))
			if sell_qty[row.loan_security] > pledged_qty:
				frappe.throw(
					_("Row {0}: Only {1} of Loan Security {2} is pledged against Loan {3}").format(
						row.idx, pledged_qty, frappe.bold(row.loan_security), frappe.bold(self.loan)
					)
				)

		validate_folio_units(self, "items", SALE_QTY_FIELDS, folio_balances, _("Loan Security Sale Error"))

	def set_proceeds(self):
		for row in self.items:
			row.proceeds = flt(row.sold_qty) * flt(row.sale_price)
		self.gross_proceeds = sum(flt(row.proceeds) for row in self.items)
		self.net_proceeds = self.gross_proceeds - flt(self.deductions) - flt(self.charges)

	def validate_shortfall_loan(self):
		if not self.loan_security_shortfall:
			return
		shortfall_loan = frappe.db.get_value("Loan Security Shortfall", self.loan_security_shortfall, "loan")
		if shortfall_loan != self.loan:
			frappe.throw(
				_("Loan Security Shortfall {0} is for Loan {1}, not for Loan {2}").format(
					frappe.bold(self.loan_security_shortfall),
					frappe.bold(shortfall_loan or _("none")),
					frappe.bold(self.loan),
				)
			)

	def validate_shortfall_open(self):
		if (
			self.loan_security_shortfall
			and frappe.db.get_value("Loan Security Shortfall", self.loan_security_shortfall, "status")
			== "Completed"
		):
			frappe.throw(
				_(
					"Loan Security Shortfall {0} is already cured. To record this sale anyway, clear the shortfall and pick another reason"
				).format(frappe.bold(self.loan_security_shortfall))
			)

	def trigger_shortfall_sale(self):
		status = frappe.db.get_value("Loan Security Shortfall", self.loan_security_shortfall, "status")
		if status in ("Pending", "Notified", "Escalated"):
			frappe.db.set_value(
				"Loan Security Shortfall", self.loan_security_shortfall, "status", "Sale Triggered"
			)

	def validate_sold_items(self):
		if not any(flt(row.sold_qty) > 0 for row in self.items):
			frappe.throw(_("Enter the sold qty and sale price of at least one security"))
		for row in self.items:
			if flt(row.sold_qty) > 0 and flt(row.sale_price) <= 0:
				frappe.throw(
					_("Row {0}: Enter the sale price of Loan Security {1}").format(
						row.idx, frappe.bold(row.loan_security)
					)
				)

	def update_assignment_status(self):
		sold = {row.loan_security for row in self.items if flt(row.sold_qty) > 0}
		pledged_qty_map = get_pledged_security_qty(loan=self.loan)
		assignments = frappe.get_all(
			"Loan Security Assignment",
			filters={"loan": self.loan, "docstatus": 1, "status": ("in", ["Pledged", "Repossessed"])},
			fields=["name", "status"],
		)
		for assignment in assignments:
			securities = set(frappe.get_all("Pledge", {"parent": assignment.name}, pluck="loan_security"))
			if not securities & sold:
				continue
			fully_sold = all(flt(pledged_qty_map.get(security)) <= 0 for security in securities)
			status = "Repossessed" if fully_sold else "Pledged"
			if status != assignment.status:
				frappe.db.set_value("Loan Security Assignment", assignment.name, "status", status)


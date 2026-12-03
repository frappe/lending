# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, flt, fmt_money, getdate

from lending.vehicle_finance.doctype.subvention_scheme.subvention_scheme import (
	SCHEME_FIELDS,
	get_scheme_problem,
	get_vehicle_subvention,
)
from lending.vehicle_finance.loan_hooks import get_fixed_securities, get_loan_vehicles

VALIDITY_DAYS = 30
# A delivery order promises the dealer money that is still to be disbursed
OPEN_LOAN_STATUSES = ("Sanctioned", "Partially Disbursed")


class VehicleDeliveryOrder(Document):
	def validate(self):
		self.validate_loan()
		if not self.valid_till:
			self.valid_till = add_days(self.posting_date, VALIDITY_DAYS)
		if getdate(self.valid_till) < getdate(self.posting_date):
			frappe.throw(_("Valid Till cannot be before the Posting Date"))
		self.validate_vehicles()
		self.set_amounts()
		self.validate_loan_amount()
		self.set_subvention()

	def set_subvention(self):
		loan_product = frappe.db.get_value("Loan", self.loan, "loan_product")
		makes = dict(
			frappe.get_all(
				"Loan Vehicle",
				filters={"name": ("in", [row.vehicle for row in self.items])},
				fields=["name", "make"],
				as_list=True,
			)
		)

		if not self.subvention_scheme:
			self.subvention_source = None
			self.subvention_amount = 0
			return

		scheme = frappe.get_all(
			"Subvention Scheme", filters={"name": self.subvention_scheme}, fields=SCHEME_FIELDS
		)[0]
		problem = get_scheme_problem(scheme, self.dealer, loan_product, self.posting_date)
		if problem:
			frappe.throw(
				_("Subvention Scheme {0} cannot apply to this order: {1}").format(
					frappe.bold(self.subvention_scheme), problem
				)
			)

		amount = flt(get_order_subvention(self, scheme, makes), 2)
		if not amount:
			frappe.throw(
				_("Subvention Scheme {0} covers none of the vehicles on this order").format(
					frappe.bold(self.subvention_scheme)
				)
			)
		if amount > flt(self.total_finance_amount):
			frappe.throw(
				_("Subvention {0} is more than the total finance amount {1}").format(
					fmt_money(amount, currency=self.get_currency()),
					fmt_money(self.total_finance_amount, currency=self.get_currency()),
				)
			)
		self.subvention_source = scheme.subvention_source
		self.subvention_amount = amount

	def validate_loan(self):
		docstatus, status = frappe.db.get_value("Loan", self.loan, ["docstatus", "status"])
		if docstatus != 1 or status not in OPEN_LOAN_STATUSES:
			frappe.throw(
				_(
					"A delivery order can be issued only for a sanctioned loan that is not fully disbursed. Loan {0} is {1}."
				).format(frappe.bold(self.loan), status)
			)

	def validate_vehicles(self):
		on_loan = set(get_loan_vehicles(self.loan))
		dealers = dict(
			frappe.get_all(
				"Loan Vehicle",
				filters={"name": ("in", [row.vehicle for row in self.items])},
				fields=["name", "dealer"],
				as_list=True,
			)
		)

		listed = set()
		for row in self.items:
			if row.vehicle in listed:
				frappe.throw(
					_("Row {0}: Vehicle {1} is added more than once").format(row.idx, frappe.bold(row.vehicle))
				)
			listed.add(row.vehicle)

			if row.vehicle not in on_loan:
				frappe.throw(
					_("Row {0}: Vehicle {1} is not pledged against Loan {2}").format(
						row.idx, frappe.bold(row.vehicle), frappe.bold(self.loan)
					)
				)
			if not dealers.get(row.vehicle):
				frappe.throw(
					_("Row {0}: Vehicle {1} has no dealer. Set its Dealer first.").format(
						row.idx, frappe.bold(row.vehicle)
					)
				)
			if dealers[row.vehicle] != self.dealer:
				frappe.throw(
					_("Row {0}: Vehicle {1} was sold by {2}, not by {3}").format(
						row.idx, frappe.bold(row.vehicle), dealers[row.vehicle], self.dealer
					)
				)

		for row in get_open_order_rows(listed, exclude=self.name):
			frappe.throw(
				_("Vehicle {0} is already on Vehicle Delivery Order {1}").format(
					frappe.bold(row.vehicle), frappe.bold(row.parent)
				)
			)

	def set_amounts(self):
		defaults = get_vehicle_amounts(self.loan, [row.vehicle for row in self.items])
		for row in self.items:
			invoice_value, eligible = defaults.get(row.vehicle, (0.0, 0.0))
			row.invoice_value = flt(row.invoice_value) or invoice_value
			row.finance_amount = flt(row.finance_amount) or eligible
			row.margin_money = flt(row.invoice_value) - flt(row.finance_amount)
			if row.margin_money < 0:
				frappe.throw(
					_("Row {0}: Finance Amount {1} is more than the Invoice Value {2}").format(
						row.idx,
						fmt_money(row.finance_amount, currency=self.get_currency()),
						fmt_money(row.invoice_value, currency=self.get_currency()),
					)
				)

		self.total_invoice_value = sum(flt(row.invoice_value) for row in self.items)
		self.total_finance_amount = sum(flt(row.finance_amount) for row in self.items)
		self.total_margin_money = sum(flt(row.margin_money) for row in self.items)

	def validate_loan_amount(self):
		loan_amount = flt(frappe.db.get_value("Loan", self.loan, "loan_amount"))
		promised = get_promised_amount(self.loan, exclude=self.name) + flt(self.total_finance_amount)
		if flt(promised, 2) > flt(loan_amount, 2):
			frappe.throw(
				_("Delivery orders on Loan {0} would promise dealers {1}, more than its loan amount of {2}").format(
					frappe.bold(self.loan),
					fmt_money(promised, currency=self.get_currency()),
					fmt_money(loan_amount, currency=self.get_currency()),
				)
			)

	def get_currency(self):
		return frappe.get_cached_value("Company", self.company, "default_currency")


def get_order_subvention(order, scheme, makes):
	return sum(
		get_vehicle_subvention(scheme, row.finance_amount)
		for row in order.items
		if not scheme.vehicle_make or makes.get(row.vehicle) == scheme.vehicle_make
	)


def find_subvention_scheme(order, loan_product, makes):
	# Only when exactly one scheme fits is it picked, so a choice between schemes stays with the user
	candidates = frappe.get_all(
		"Subvention Scheme",
		filters={"disabled": 0, "valid_from": ("<=", getdate(order.posting_date))},
		fields=SCHEME_FIELDS,
	)
	fitting = [
		scheme.name
		for scheme in candidates
		if not get_scheme_problem(scheme, order.dealer, loan_product, order.posting_date)
		and get_order_subvention(order, scheme, makes)
	]
	return fitting[0] if len(fitting) == 1 else None


def get_vehicle_amounts(loan, vehicles):
	# {vehicle: (invoice value, eligible value)}: the price the dealer quoted, and what the LTV rule lends
	if not vehicles:
		return {}
	rows = frappe.get_all(
		"Loan Vehicle",
		filters={"name": ("in", vehicles)},
		fields=["name", "loan_security", "invoice_value", "asset_value"],
	)
	fixed = get_fixed_securities([row.loan_security for row in rows], loan=loan)
	return {
		row.name: (
			flt(row.invoice_value) or flt(row.asset_value),
			flt(fixed[row.loan_security].eligible) if row.loan_security in fixed else 0.0,
		)
		for row in rows
	}


def get_open_order_rows(vehicles, exclude=None):
	if not vehicles:
		return []
	filters = {"vehicle": ("in", list(vehicles)), "docstatus": 1}
	if exclude:
		filters["parent"] = ("!=", exclude)
	return frappe.get_all("Vehicle Delivery Order Item", filters=filters, fields=["vehicle", "parent"])


def get_promised_amount(loan, exclude=None):
	filters = {"loan": loan, "docstatus": 1}
	if exclude:
		filters["name"] = ("!=", exclude)
	return sum(
		flt(amount)
		for amount in frappe.get_all("Vehicle Delivery Order", filters=filters, pluck="total_finance_amount")
	)


def get_vehicles_awaiting_order(loan):
	vehicles = frappe.get_all(
		"Loan Vehicle",
		filters={"name": ("in", get_loan_vehicles(loan) or [""])},
		fields=["name", "dealer"],
		order_by="name",
	)
	ordered = {row.vehicle for row in get_open_order_rows([v.name for v in vehicles])}
	return [v for v in vehicles if v.dealer and v.name not in ordered]


@frappe.whitelist()
def get_order_dealers(loan: str):
	# The dealers that still have a vehicle on this loan without a submitted delivery order
	frappe.has_permission("Loan", "read", doc=loan, throw=True)
	return sorted({v.dealer for v in get_vehicles_awaiting_order(loan)})


@frappe.whitelist()
def get_item_amounts(loan: str, vehicle: str):
	frappe.has_permission("Loan", "read", doc=loan, throw=True)
	frappe.has_permission("Loan Vehicle", "read", doc=vehicle, throw=True)
	invoice_value, finance_amount = get_vehicle_amounts(loan, [vehicle]).get(vehicle, (0.0, 0.0))
	return {"invoice_value": invoice_value, "finance_amount": finance_amount}


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def subvention_scheme_query(
	doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict
):
	# Only the schemes the server would accept on this order, by the same rule
	loan, dealer, posting_date = filters.get("loan"), filters.get("dealer"), filters.get("posting_date")
	if not all(isinstance(value or "", str) for value in (loan, dealer, posting_date)):
		frappe.throw(_("Loan, Dealer and Posting Date must be plain values"), frappe.ValidationError)

	loan_product = None
	if loan:
		frappe.has_permission("Loan", "read", doc=loan, throw=True)
		loan_product = frappe.db.get_value("Loan", loan, "loan_product")

	schemes = frappe.get_list(
		"Subvention Scheme",
		filters=[["disabled", "=", 0], ["name", "like", f"%{txt}%"]],
		fields=[*SCHEME_FIELDS, "scheme_name"],
		order_by="name",
	)
	fitting = [
		[scheme.name, scheme.scheme_name]
		for scheme in schemes
		if not get_scheme_problem(scheme, dealer, loan_product, posting_date or getdate())
	]
	return fitting[start : start + page_len]


@frappe.whitelist()
def make_delivery_order(source_name: str, target_doc: str | None = None, dealer: str | None = None):
	frappe.has_permission("Loan", "read", doc=source_name, throw=True)
	frappe.has_permission("Vehicle Delivery Order", "create", throw=True)

	waiting = get_vehicles_awaiting_order(source_name)

	if not dealer:
		dealers = {v.dealer for v in waiting}
		if len(dealers) != 1:
			frappe.throw(_("Pick the dealer to issue the delivery order to"))
		dealer = dealers.pop()

	rows = [v.name for v in waiting if v.dealer == dealer]
	if not rows:
		frappe.throw(_("Every vehicle sold by {0} on Loan {1} already has a delivery order").format(dealer, source_name))

	order = frappe.new_doc("Vehicle Delivery Order")
	order.loan = source_name
	order.dealer = dealer

	# Promise no more than the loan still has room for, spread over the vehicles by their eligible value
	amounts = get_vehicle_amounts(source_name, rows)
	room = max(flt(frappe.db.get_value("Loan", source_name, "loan_amount")) - get_promised_amount(source_name), 0)
	eligible_total = sum(eligible for _invoice, eligible in amounts.values())
	target = flt(min(room, eligible_total), 2)
	allocated = 0.0
	for idx, vehicle in enumerate(rows):
		invoice_value, eligible = amounts[vehicle]
		if idx == len(rows) - 1:
			# The last vehicle takes what rounding left, so the order never promises a paisa more
			finance_amount = flt(target - allocated, 2)
		else:
			finance_amount = flt(eligible * target / eligible_total, 2) if eligible_total else 0.0
		allocated += finance_amount
		order.append(
			"items",
			{"vehicle": vehicle, "invoice_value": invoice_value, "finance_amount": finance_amount},
		)

	# Prefilled here, not in validate, so the user sees the scheme and can clear it before saving
	makes = dict(
		frappe.get_all(
			"Loan Vehicle", filters={"name": ("in", rows)}, fields=["name", "make"], as_list=True
		)
	)
	order.subvention_scheme = find_subvention_scheme(
		order, frappe.db.get_value("Loan", source_name, "loan_product"), makes
	)
	return order

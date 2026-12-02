# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import functions as fn
from frappe.utils import add_months, cint, flt, getdate

from lending.loan_management.doctype.dsa_payout_rule.dsa_payout_rule import (
	get_commission,
	get_rules,
	pick_rule,
)

DSA_COMMISSION_ITEM = "DSA Commission"
CLAWBACK_STATUSES = ("Closed", "Settled", "Written Off")


class ProcessDSAPayout(Document):
	def validate(self):
		if getdate(self.to_date) < getdate(self.from_date):
			frappe.throw(_("To Date cannot be before From Date"))
		self.validate_loans_paid_once()
		self.total_commission = sum(flt(row.commission) for row in self.items if not row.is_clawback)
		self.total_clawback = sum(-flt(row.commission) for row in self.items if row.is_clawback)

	def before_submit(self):
		if not self.items:
			frappe.throw(_("No loan is due a commission or a clawback. Use Get Loans first."))
		if not frappe.db.exists("Item", DSA_COMMISSION_ITEM):
			frappe.throw(
				_("Item {0} is missing. It is made with the lending defaults; create it to bill the commission.").format(
					frappe.bold(DSA_COMMISSION_ITEM)
				)
			)

	def on_submit(self):
		by_dsa = {}
		for row in self.items:
			by_dsa.setdefault((row.dsa, cint(row.is_clawback)), []).append(row)
		for (dsa, is_clawback), rows in by_dsa.items():
			self.make_invoice(dsa, rows, is_clawback)

	def on_cancel(self):
		invoices = {row.purchase_invoice for row in self.items if row.purchase_invoice}
		submitted = [name for name in invoices if frappe.db.get_value("Purchase Invoice", name, "docstatus") == 1]
		if submitted:
			frappe.throw(
				_("Cancel Purchase Invoice {0} before you cancel this payout").format(
					", ".join(frappe.bold(name) for name in sorted(submitted))
				)
			)
		for row in self.items:
			row.db_set("purchase_invoice", None)
		for name in invoices:
			if frappe.db.get_value("Purchase Invoice", name, "docstatus") == 0:
				frappe.delete_doc("Purchase Invoice", name, ignore_permissions=True)

	@frappe.whitelist()
	def get_loans(self):
		self.set("items", [])
		rows, without_rule = get_commission_rows(self.company, self.from_date, self.to_date)
		for row in rows:
			self.append("items", row)
		if without_rule:
			frappe.msgprint(
				_("No DSA Payout Rule covers these loans, so they earn nothing: {0}").format(
					", ".join(without_rule)
				),
				title=_("Loans Without a Payout Rule"),
				indicator="orange",
			)
		for row in get_clawback_rows(self.company, self.to_date):
			self.append("items", row)
		self.validate()

	def validate_loans_paid_once(self):
		# A loan earns its commission once and loses it once, across every submitted payout
		listed = set()
		for row in self.items:
			key = (row.loan, cint(row.is_clawback))
			if key in listed:
				frappe.throw(_("Row {0}: Loan {1} is listed twice").format(row.idx, frappe.bold(row.loan)))
			listed.add(key)

		if not listed:
			return

		locking = self.docstatus == 1
		if locking:
			# Payout submits for a company run one at a time, and the locking read below sees what an
			# earlier one committed, not this transaction's snapshot, so no loan is paid twice
			frappe.db.get_value("Company", self.company, "name", for_update=True)

		item = frappe.qb.DocType("DSA Payout Item")
		query = (
			frappe.qb.from_(item)
			.select(item.loan, item.is_clawback, item.parent)
			.where(item.loan.isin([loan for loan, _clawback in listed]))
			.where(item.docstatus == 1)
			.where(item.parent != self.name)
		)
		if locking:
			query = query.for_update()
		for paid in query.run(as_dict=True):
			if (paid.loan, cint(paid.is_clawback)) in listed:
				frappe.throw(
					_("Loan {0} is already {1} in Process DSA Payout {2}").format(
						frappe.bold(paid.loan),
						_("clawed back") if paid.is_clawback else _("paid"),
						frappe.bold(paid.parent),
					)
				)

	def make_invoice(self, dsa, rows, is_clawback):
		# A draft for staff to check: ERPNext adds TDS from the DSA's withholding category, and GST from
		# the tax template. A clawback is a Debit Note.
		invoice = frappe.new_doc("Purchase Invoice")
		invoice.update(
			{
				"supplier": dsa,
				"company": self.company,
				"set_posting_time": 1,
				"posting_date": self.posting_date,
				"is_return": is_clawback,
				"remarks": _("DSA payout {0} for {1} to {2}").format(self.name, self.from_date, self.to_date),
			}
		)
		if not is_clawback and frappe.db.get_value("Supplier", dsa, "tax_withholding_category"):
			invoice.apply_tds = 1
		# One line with the loans listed: ERPNext refuses the same item twice unless Buying Settings allow it
		heading = _("Clawback on these loans") if is_clawback else _("Commission on these loans")
		lines = "<br>".join(
			f"{row.loan}: {frappe.format_value(abs(flt(row.commission)), {'fieldtype': 'Currency'})}"
			for row in rows
		)
		invoice.append(
			"items",
			{
				"item_code": DSA_COMMISSION_ITEM,
				"qty": -1 if is_clawback else 1,
				"rate": sum(abs(flt(row.commission)) for row in rows),
				"description": f"{heading}:<br>{lines}",
			},
		)
		invoice.set_missing_values()
		# The user submitting the payout may not create purchase invoices
		invoice.insert(ignore_permissions=True)
		for row in rows:
			row.db_set("purchase_invoice", invoice.name)


def get_commission_rows(company, from_date, to_date):
	loans = frappe.get_all(
		"Loan",
		filters={
			"company": company,
			"docstatus": 1,
			"sourcing_channel": (
				"in",
				frappe.get_all("Sourcing Channel", filters={"sourced_by_partner": 1}, pluck="name"),
			),
			"dsa": ("is", "set"),
			"disbursement_date": ("between", [getdate(from_date), getdate(to_date)]),
		},
		fields=["name", "dsa", "loan_product", "disbursed_amount", "disbursement_date"],
		order_by="disbursement_date, name",
	)
	if not loans:
		return [], []

	paid = set(
		frappe.get_all(
			"DSA Payout Item",
			filters={"loan": ("in", [loan.name for loan in loans]), "docstatus": 1, "is_clawback": 0},
			pluck="loan",
		)
	)
	rules = get_rules()
	rows, without_rule = [], []
	for loan in loans:
		if loan.name in paid:
			continue
		rule = pick_rule(rules, loan.dsa, loan.loan_product, loan.disbursement_date)
		if not rule:
			without_rule.append(loan.name)
			continue
		commission = get_commission(rule, loan.disbursed_amount)
		if commission > 0:
			rows.append(
				{
					"dsa": loan.dsa,
					"loan": loan.name,
					"payout_rule": rule.name,
					"disbursed_amount": loan.disbursed_amount,
					"commission": commission,
				}
			)
	return rows, without_rule


def get_clawback_rows(company, to_date):
	item = frappe.qb.DocType("DSA Payout Item")
	loan = frappe.qb.DocType("Loan")
	rule = frappe.qb.DocType("DSA Payout Rule")
	paid = (
		frappe.qb.from_(item)
		.inner_join(loan)
		.on(item.loan == loan.name)
		.inner_join(rule)
		.on(item.payout_rule == rule.name)
		.select(
			item.loan,
			item.dsa,
			item.payout_rule,
			item.commission,
			loan.status,
			loan.disbursement_date,
			loan.closure_date,
			loan.settlement_date,
			rule.clawback_months,
		)
		.where(item.docstatus == 1)
		.where(item.is_clawback == 0)
		.where(loan.company == company)
		.where(loan.status.isin(CLAWBACK_STATUSES))
		.where(rule.clawback_months > 0)
	).run(as_dict=True)
	if not paid:
		return []

	loans = [row.loan for row in paid]
	clawed_back = set(
		frappe.get_all(
			"DSA Payout Item", filters={"loan": ("in", loans), "docstatus": 1, "is_clawback": 1}, pluck="loan"
		)
	)
	written_off_on = get_write_off_dates(loans)

	rows = []
	for row in paid:
		if row.loan in clawed_back:
			continue
		ended_on = {
			"Closed": row.closure_date,
			"Settled": row.settlement_date,
			"Written Off": written_off_on.get(row.loan),
		}.get(row.status)
		if not ended_on or getdate(ended_on) > getdate(to_date):
			continue
		if getdate(ended_on) > getdate(add_months(row.disbursement_date, row.clawback_months)):
			continue
		rows.append(
			{
				"dsa": row.dsa,
				"loan": row.loan,
				"payout_rule": row.payout_rule,
				"commission": -flt(row.commission),
				"is_clawback": 1,
			}
		)
	return rows


def get_write_off_dates(loans):
	write_off = frappe.qb.DocType("Loan Write Off")
	return dict(
		(
			frappe.qb.from_(write_off)
			.select(write_off.loan, fn.Max(write_off.value_date))
			.where(write_off.loan.isin(loans))
			.where(write_off.docstatus == 1)
			.groupby(write_off.loan)
		).run()
	)

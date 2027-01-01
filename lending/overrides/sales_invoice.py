from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt

from erpnext.accounts.general_ledger import make_gl_entries

from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
	create_loan_demand,
)
from lending.loan_management.utils import loan_accounting_enabled


def generate_demand(self, method=None):
	if not loan_accounting_enabled(self.company):
		return

	if self.get("loan") and not self.get("loan_disbursement") and not self.get("is_return"):
		total_demand_amount = 0
		total_items = len(self.get("items") or [])
		tax_amounts = get_item_wise_tax_amounts(self)
		for i, item in enumerate(self.get("items")):
			demand_amount = item.base_net_amount + tax_amounts[item.name]
			total_demand_amount += demand_amount
			if i == total_items - 1:
				precision_diff = self.rounded_total - total_demand_amount
				if abs(precision_diff) < 1 and demand_amount + precision_diff > 0:
					demand_amount += flt(precision_diff, 2)

			create_loan_demand(
				self.loan,
				self.value_date,
				"Charges",
				item.item_code,
				flt(demand_amount, 2),
				sales_invoice=self.name,
			)


def update_waived_amount_in_demand(self, method=None):
	loan_status = frappe.db.get_value("Loan", self.loan, "status")

	if loan_status not in ["Active", "Disbursed"]:
		return

	precision = cint(frappe.db.get_default("currency_precision")) or 2

	if self.get("is_return") and not self.get("loan_repayment"):
		tax_amounts = get_item_wise_tax_amounts(self)
		consumed_demands = set()
		for item in self.get("items"):
			waived_amount = flt(abs(item.base_net_amount + tax_amounts[item.name]), precision)

			# The same charge can appear more than once on an invoice, so several Loan Demands
			# share demand_subtype and sales_invoice (generate_demand makes one per invoice row).
			# They can have different amounts and be waived across more than one credit note, so
			# match this row to a demand that still has enough outstanding to absorb it and has
			# not already been matched in this return. This keeps one demand from being waived
			# twice and the others from being missed.
			candidates = [
				candidate
				for candidate in frappe.db.get_all(
					"Loan Demand",
					filters={
						"loan": self.loan,
						"docstatus": 1,
						"demand_subtype": item.item_code,
						"sales_invoice": self.get("return_against"),
					},
					fields=["name", "outstanding_amount"],
					order_by="outstanding_amount asc",
				)
				if candidate.name not in consumed_demands
			]

			# Prefer the smallest demand whose outstanding can absorb the row (a rounding diff is
			# allowed); that keeps larger demands free for larger rows.
			demand_details = next(
				(c for c in candidates if flt(c.outstanding_amount) - flt(waived_amount) > -1),
				None,
			)

			if not demand_details:
				if candidates:
					# A demand for this charge remains but none can absorb the waiver: the waived
					# amount is greater than the outstanding. Keep the original guard reachable.
					frappe.throw(
						_("Waived amount {0} cannot be greater than outstanding amount {1}").format(
							flt(waived_amount), flt(candidates[-1].outstanding_amount)
						)
					)
				# No demand for this charge on the invoice: nothing to waive.
				continue

			consumed_demands.add(demand_details.name)

			precision_loss = flt(demand_details.outstanding_amount, precision) - flt(
				waived_amount, precision
			)

			if -1 < precision_loss < 1:
				waived_amount += precision_loss

			loan_demand = frappe.qb.DocType("Loan Demand")
			frappe.qb.update(loan_demand).set(
				loan_demand.waived_amount, loan_demand.waived_amount + waived_amount
			).set(
				loan_demand.outstanding_amount, loan_demand.outstanding_amount - waived_amount
			).where(
				loan_demand.name == demand_details.name
			).run()


def make_partner_charge_gl_entries(doc, method):
	if doc.get("loan_partner"):
		accounting_enabled = frappe.db.get_value(
			"Loan Partner", doc.loan_partner, "enable_partner_accounting"
		)

		if not accounting_enabled:
			return

		gl_entries = []
		partner_details = frappe._dict(
			frappe.db.get_all(
				"Loan Partner Shareable",
				filters={"parent": doc.loan_partner},
				fields=["shareable_type", "partner_collection_percentage"],
				as_list=1,
			)
		)

		partner_payable_account = frappe.db.get_value(
			"Loan Partner", doc.loan_partner, "payable_account"
		)

		for item in doc.get("items"):
			share_percentage = partner_details.get(item.item_code, 0)
			income_amount = item.base_amount * share_percentage / 100

			if income_amount > 0:
				gl_entries = make_partner_gl_entries(
					doc, item, income_amount, item.income_account, partner_payable_account, gl_entries
				)

		items = {item.name: item for item in doc.get("items")}
		tax_accounts = {tax.name: tax.account_head for tax in doc.get("taxes")}
		for row in doc.get("item_wise_tax_details") or []:
			item = items[row.item_row]
			tax_amount = row.amount * partner_details.get(item.item_code, 0) / 100
			if tax_amount > 0:
				gl_entries = make_partner_gl_entries(
					doc, item, tax_amount, tax_accounts[row.tax_row], partner_payable_account, gl_entries
				)

		if loan_accounting_enabled(doc.company):
			make_gl_entries(gl_entries)


def make_suspense_gl_entry_for_charges(doc, method):
	from lending.loan_management.doctype.loan.loan import move_receivable_charges_to_suspense_ledger

	is_npa = frappe.db.get_value("Loan", doc.loan, "is_npa")
	if is_npa:
		move_receivable_charges_to_suspense_ledger(
			doc.loan, doc.company, doc.posting_date, doc.value_date, invoice=doc.name
		)


def make_partner_gl_entries(
	doc, item, amount, item_tax_account, partner_payable_account, gl_entries
):
	gl_entries.append(
		doc.get_gl_dict(
			{
				"account": item_tax_account,
				"against": doc.customer,
				"debit": amount,
				"debit_in_account_currency": amount,
				"cost_center": item.cost_center,
				"project": item.project or doc.project,
			},
			item=item,
		)
	)
	gl_entries.append(
		doc.get_gl_dict(
			{
				"account": partner_payable_account,
				"against": doc.customer,
				"credit": amount,
				"credit_in_account_currency": amount,
				"cost_center": item.cost_center,
				"project": item.project or doc.project,
			},
			item=item,
		)
	)

	return gl_entries


def cancel_demand(self, method=None):
	if not loan_accounting_enabled(self.company):
		return

	if self.get("loan"):
		demand = frappe.db.get_value("Loan Demand", {"sales_invoice": self.name})
		if demand:
			doc = frappe.get_doc("Loan Demand", demand)
			doc.flags.ignore_links = True
			doc.cancel()


def get_item_wise_tax_amounts(doc):
	tax_amounts = defaultdict(float)
	for row in doc.get("item_wise_tax_details") or []:
		tax_amounts[row.item_row] += flt(row.amount)

	return tax_amounts


def validate(doc, method):
	if doc.get("loan"):
		doc.against_voucher_type = "Loan"
		doc.against_voucher = doc.loan

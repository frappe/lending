# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.query_builder import functions as fn
from frappe.utils import flt, getdate

OUTSTANDING_PRINCIPAL = "Outstanding Principal"
INTEREST_DUE = "Principal and Interest Due"
PAYABLE_AT_MATURITY = "Total Payable at Maturity"


def get_ltv_basis(loan_product):
	return frappe.get_cached_value("Loan Product", loan_product, "ltv_basis") or OUTSTANDING_PRINCIPAL


def get_interest_for_ltv(loan):
	# The loan's own copy: a sanctioned loan keeps its basis when the product changes
	basis = loan.ltv_basis or OUTSTANDING_PRINCIPAL
	if basis == INTEREST_DUE:
		return get_interest_due(loan.name)
	if basis == PAYABLE_AT_MATURITY:
		return get_unpaid_interest(loan.name) + get_scheduled_interest([loan.name], unbilled_only=True).get(
			loan.name, 0
		)
	return 0.0


def get_interest_for_ltv_by_applicant(applicant=None):
	loan = DocType("Loan")

	# One query for every applicant: only loans on an interest basis need any work
	query = (
		frappe.qb.from_(loan)
		.select(loan.name, loan.ltv_basis, loan.applicant)
		.where(loan.status.isin(["Disbursed", "Partially Disbursed"]))
		.where(loan.ltv_basis.isin([INTEREST_DUE, PAYABLE_AT_MATURITY]))
	)
	if applicant:
		query = query.where(loan.applicant == applicant)

	interest = {}
	for row in query.run(as_dict=True):
		interest[row.applicant] = interest.get(row.applicant, 0) + get_interest_for_ltv(row)
	return interest


def validate_payable_at_disbursal(loan_name):
	from lending.gold_loan.ltv import set_gold_ltv_cap
	from lending.loan_management.doctype.loan_disbursement.loan_disbursement import (
		get_total_pledged_security_value,
	)
	from lending.loan_management.doctype.loan_repayment.loan_repayment import (
		get_pending_principal_amount,
	)
	from lending.loan_management.doctype.loan_security_price.loan_security_price import (
		get_loan_security_price_map,
	)
	from lending.loan_management.doctype.loan_security_release.loan_security_release import (
		get_pledged_security_qty,
	)

	is_secured_loan, ltv_basis = frappe.db.get_value("Loan", loan_name, ["is_secured_loan", "ltv_basis"])
	if not is_secured_loan or ltv_basis != PAYABLE_AT_MATURITY:
		return

	loan = frappe.get_doc("Loan", loan_name)
	# A loan sanctioned without its interest known gets its slab again now that the schedule has it
	previous_cap = flt(loan.gold_ltv_cap)
	set_gold_ltv_cap(loan)
	if flt(loan.gold_ltv_cap) != previous_cap:
		loan.db_set("gold_ltv_cap", loan.gold_ltv_cap)

	# The limit is at today's prices, where a security without one would count as nothing
	pledged = list(get_pledged_security_qty(loan=loan.name))
	unpriced = sorted(set(pledged) - set(get_loan_security_price_map(pledged)))
	if unpriced:
		frappe.throw(
			_("Set a current Loan Security Price for {0} to check that the security covers Loan {1}").format(
				", ".join(frappe.bold(security) for security in unpriced), frappe.bold(loan.name)
			),
			title=_("Loan Security Price missing"),
		)

	owed = get_pending_principal_amount(loan) + get_interest_for_ltv(loan)
	limit = get_total_pledged_security_value(loan.name)
	if flt(owed, 2) > flt(limit, 2):
		frappe.throw(
			_(
				"Loan {0} would owe {1}, interest included, but its pledged security supports only {2}"
			).format(
				frappe.bold(loan.name),
				frappe.format_value(owed, "Currency"),
				frappe.format_value(limit, "Currency"),
			),
			title=_("Loan To Value ratio breach"),
		)


def get_interest_due(loan):
	from lending.loan_management.doctype.loan_repayment.loan_repayment import (
		get_amounts,
		init_amounts,
	)

	# The same interest a closure today would collect: billed, accrued but unbilled, and not yet accrued
	amounts = get_amounts(init_amounts(), loan, getdate())
	return flt(amounts["interest_amount"] + amounts["unbooked_interest"] + amounts["unaccrued_interest"])


def get_unpaid_interest(loan):
	demand = DocType("Loan Demand")
	return flt(
		frappe.qb.from_(demand)
		.select(fn.Sum(demand.outstanding_amount))
		.where(demand.loan == loan)
		.where(demand.docstatus == 1)
		.where(demand.demand_subtype == "Interest")
		.run()[0][0]
	)


def get_scheduled_interest(loans, unbilled_only=False):
	if not loans:
		return {}

	schedule = DocType("Loan Repayment Schedule")
	row = DocType("Repayment Schedule")

	query = (
		frappe.qb.from_(row)
		.inner_join(schedule)
		.on(row.parent == schedule.name)
		.select(schedule.loan, fn.Sum(row.interest_amount))
		.where(row.parenttype == "Loan Repayment Schedule")
		.where(schedule.loan.isin(loans))
		.where(schedule.docstatus == 1)
		.where(schedule.status == "Active")
		.groupby(schedule.loan)
	)
	if unbilled_only:
		query = query.where(row.demand_generated == 0)

	return {loan: flt(interest) for loan, interest in query.run()}

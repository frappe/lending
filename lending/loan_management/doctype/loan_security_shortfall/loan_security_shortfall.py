# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe.model.document import Document
from frappe.query_builder import functions as fn
from frappe.utils import flt, get_datetime

from lending.gold_loan.ltv import cap_ltv_map, get_gold_ltv_cap, get_metal_securities
from lending.loan_management.doctype.loan_security_release.loan_security_release import (
	get_pledged_security_qty,
)
from lending.loan_management.ltv_basis import (
	get_interest_for_ltv,
	get_interest_for_ltv_by_applicant,
)


class LoanSecurityShortfall(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		applicant: DF.DynamicLink | None
		applicant_type: DF.Literal["Employee", "Member", "Customer"]
		loan: DF.Link | None
		loan_amount: DF.Currency
		process_loan_security_shortfall: DF.Link | None
		security_value: DF.Currency
		shortfall_amount: DF.Currency
		shortfall_percentage: DF.Percent
		shortfall_time: DF.Datetime | None
		status: DF.Literal["", "Pending", "Completed"]
	# end: auto-generated types

	pass


def update_shortfall_status(loan, security_value, on_cancel=0):
	loan_security_shortfall = frappe.db.get_value(
		"Loan Security Shortfall",
		{"loan": loan, "status": "Pending"},
		["name", "shortfall_amount"],
		as_dict=1,
		for_update=True,
	)

	if not loan_security_shortfall:
		return

	if security_value >= loan_security_shortfall.shortfall_amount:
		frappe.db.set_value(
			"Loan Security Shortfall",
			loan_security_shortfall.name,
			{
				"status": "Completed",
				"shortfall_amount": loan_security_shortfall.shortfall_amount,
				"shortfall_percentage": 0,
			},
		)
	else:
		frappe.db.set_value(
			"Loan Security Shortfall",
			loan_security_shortfall.name,
			"shortfall_amount",
			loan_security_shortfall.shortfall_amount - security_value,
		)


@frappe.whitelist()
def add_security(loan: str):
	frappe.has_permission("Loan", "read", doc=loan, throw=True)

	loan_details = frappe.db.get_value(
		"Loan", loan, ["applicant", "company", "applicant_type"], as_dict=1
	)

	loan_security_assignment = frappe.new_doc("Loan Security Assignment")
	loan_security_assignment.loan = loan
	loan_security_assignment.company = loan_details.company
	loan_security_assignment.applicant_type = loan_details.applicant_type
	loan_security_assignment.applicant = loan_details.applicant
	loan_security_assignment.security_owner_type = loan_details.applicant_type
	loan_security_assignment.security_owner = loan_details.applicant

	return loan_security_assignment.as_dict()


def check_for_ltv_shortfall(process_loan_security_shortfall, loan=None, applicant=None):
	from lending.loan_management.doctype.loan_disbursement.loan_disbursement import (
		get_total_pledged_security_value,
	)
	from lending.loan_management.doctype.loan_repayment.loan_repayment import (
		get_pending_principal_amount,
	)

	update_time = get_datetime()

	loan_security_price_map = frappe._dict(
		frappe.get_all(
			"Loan Security Price",
			fields=["loan_security", "loan_security_price"],
			filters={"valid_from": ("<=", update_time), "valid_upto": (">=", update_time)},
			as_list=1,
		)
	)

	filters={"status": ("in", ["Disbursed", "Partially Disbursed"]), "is_secured_loan": 1}

	if loan:
		filters["name"] = loan

	if applicant:
		filters["applicant"] = applicant

	loans = frappe.get_all(
		"Loan",
		fields=[
			"name",
			"ltv_basis",
			"loan_amount",
			"total_principal_paid",
			"total_payment",
			"total_interest_payable",
			"disbursed_amount",
			"debit_adjustment_amount",
			"credit_adjustment_amount",
			"repayment_schedule_type",
			"status",
			"gold_ltv_cap",
		],
		filters=filters,
	)

	applicant_filters = {}
	if applicant:
		applicant_filters["name"] = applicant

	applicants= frappe.db.get_all("Customer", filters=applicant_filters, pluck="name")

	loan_shortfall_map = frappe._dict(
		frappe.get_all(
			"Loan Security Shortfall", fields=["loan", "name"], filters={"status": "Pending"}, as_list=1
		)
	)

	ltv_ratio_map = get_ltv_ratio_map()
	metal_securities = get_metal_securities(list(ltv_ratio_map))

	# Loan-wise shortfall processing
	for loan in loans:
		outstanding_amount = get_pending_principal_amount(loan) + get_interest_for_ltv(loan)

		pledged_securities = get_pledged_security_qty(loan=loan.name)
		loan_ltv_ratio_map = cap_ltv_map(ltv_ratio_map, loan.gold_ltv_cap, metal_securities)
		security_value = 0.0
		allowed_amount = 0.0

		for security, qty in pledged_securities.items():
			value = flt(loan_security_price_map.get(security)) * flt(qty)
			security_value += value
			allowed_amount += value * flt(loan_ltv_ratio_map.get(security)) / 100

		shortfall_amount = outstanding_amount - allowed_amount
		if security_value and flt(shortfall_amount, 6) > 0:
			current_ratio = (outstanding_amount / security_value) * 100
			create_loan_security_shortfall(
				outstanding_amount,
				security_value,
				shortfall_amount,
				current_ratio,
				process_loan_security_shortfall,
				loan=loan.name,
			)
		elif loan_shortfall_map.get(loan.name) and flt(shortfall_amount, 6) <= 0:
			update_pending_shortfall(loan_shortfall_map.get(loan.name))

	# Applicant-wise shortfall processing
	interest_by_applicant = get_interest_for_ltv_by_applicant(applicant)
	for applicant in applicants:
		security_value = get_total_pledged_security_value(applicant=applicant, on_shortfall_check=True)
		ltv_amount = get_pending_principal_amount_for_applicant(applicant) + interest_by_applicant.get(
			applicant, 0
		)

		shortfall_amount = security_value - ltv_amount
		if flt(shortfall_amount) < 0:
			current_ratio = (abs(shortfall_amount)/ltv_amount) * 100
			create_loan_security_shortfall(
				ltv_amount,
				security_value,
				abs(shortfall_amount),
				current_ratio,
				process_loan_security_shortfall,
				applicant=applicant,
			)

		sanctioned_limit = frappe.db.get_value(
			"Sanctioned Loan Amount", {"applicant": applicant}, "name"
		)
		if sanctioned_limit:
			frappe.db.set_value(
				"Sanctioned Loan Amount", sanctioned_limit, "sanctioned_amount_limit", security_value
			)


def create_loan_security_shortfall(
	loan_amount,
	security_value,
	shortfall_amount,
	shortfall_ratio,
	process_loan_security_shortfall,
	loan=None,
	applicant=None,
):

	if loan:
		filters = {"loan": loan, "status": "Pending"}
	elif applicant:
		# Exclude loan-linked shortfalls: the applicant field is auto-filled via
		# fetch_from="loan.applicant", so without this guard the applicant-wise path
		# would find and overwrite loan-wise shortfalls with wrong security_value.
		filters = {"applicant": applicant, "status": "Pending", "loan": ("is", "not set")}

	existing_shortfall = frappe.db.get_value(
		"Loan Security Shortfall", filters=filters, fieldname="name"
	)

	if existing_shortfall:
		ltv_shortfall = frappe.get_doc("Loan Security Shortfall", existing_shortfall)
	else:
		ltv_shortfall = frappe.new_doc("Loan Security Shortfall")
		ltv_shortfall.loan = loan

	ltv_shortfall.applicant_type = "Customer"
	ltv_shortfall.applicant = applicant
	ltv_shortfall.shortfall_time = get_datetime()
	ltv_shortfall.loan_amount = loan_amount
	ltv_shortfall.security_value = security_value
	ltv_shortfall.shortfall_amount = shortfall_amount
	ltv_shortfall.shortfall_percentage = shortfall_ratio
	ltv_shortfall.process_loan_security_shortfall = process_loan_security_shortfall
	ltv_shortfall.save()


def get_ltv_ratio_map(loan_securities=None, loan=None, applicant=None):
	security = frappe.qb.DocType("Loan Security")
	security_type = frappe.qb.DocType("Loan Security Type")

	query = (
		frappe.qb.from_(security)
		.left_join(security_type)
		.on(security.loan_security_type == security_type.name)
		.select(
			security.name,
			security.loan_to_value_ratio,
			security_type.loan_to_value_ratio.as_("type_ltv_ratio"),
		)
	)
	if loan_securities:
		query = query.where(security.name.isin(loan_securities))

	ltv_ratio_map = {
		row.name: flt(row.loan_to_value_ratio) or flt(row.type_ltv_ratio)
		for row in query.run(as_dict=True)
	}
	if loan or applicant:
		ltv_ratio_map = cap_ltv_map(ltv_ratio_map, get_gold_ltv_cap(loan, applicant))

	return ltv_ratio_map


def update_pending_shortfall(shortfall):
	# Get all pending loan security shortfall
	frappe.db.set_value(
		"Loan Security Shortfall",
		shortfall,
		{"status": "Completed", "shortfall_amount": 0, "shortfall_percentage": 0},
	)

def get_pending_principal_amount_for_applicant(applicant):
	loan = frappe.qb.DocType("Loan")
	pending_principal_amount = frappe.qb.from_(loan).select(
		fn.Sum(loan.total_payment) - fn.Sum(loan.total_interest_payable) - fn.Sum(loan.total_principal_paid)
	).where(
		(loan.applicant == applicant) & (loan.status.isin(["Disbursed", "Partially Disbursed"]))
	).run()

	return flt(pending_principal_amount[0][0])

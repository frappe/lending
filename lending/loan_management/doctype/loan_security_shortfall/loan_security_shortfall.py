# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe.model.document import Document
from frappe.query_builder import functions as fn
from frappe.utils import flt, get_datetime

from lending.loan_management.doctype.loan_security_price.loan_security_price import (
	get_current_prices,
)
from lending.loan_management.doctype.loan_security_release.loan_security_release import (
	get_pledged_security_qty,
)
from lending.vehicle_finance.loan_hooks import get_fixed_securities, get_fixed_security_values


class LoanSecurityShortfall(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		applicant: DF.DynamicLink | None
		applicant_email: DF.Data | None
		applicant_type: DF.Literal["Employee", "Member", "Customer"]
		cure_by: DF.Date | None
		cure_method: DF.Literal["", "Repayment", "Additional Pledge", "Price Recovery", "Sale"]
		email_missing: DF.Check
		loan: DF.Link | None
		loan_amount: DF.Currency
		missing_price: DF.Check
		notified_on: DF.Datetime | None
		process_loan_security_shortfall: DF.Link | None
		reminded_on: DF.Datetime | None
		security_value: DF.Currency
		shortfall_amount: DF.Currency
		shortfall_percentage: DF.Percent
		shortfall_time: DF.Datetime | None
		status: DF.Literal["", "Pending", "Notified", "Escalated", "Sale Triggered", "Completed"]
	# end: auto-generated types

	pass


OPEN_STATUSES = ("Pending", "Notified", "Escalated", "Sale Triggered")
DRAWN_SECURED_LOANS = {"status": ("in", ["Disbursed", "Partially Disbursed"]), "is_secured_loan": 1}
OUTSTANDING_FIELDS = [
	"name",
	"loan_amount",
	"total_principal_paid",
	"total_payment",
	"total_interest_payable",
	"disbursed_amount",
	"debit_adjustment_amount",
	"credit_adjustment_amount",
	"repayment_schedule_type",
	"status",
]


class CollateralValuation:
	def __init__(self, price_map=None):
		self.price_map = price_map if price_map is not None else get_current_price_map()
		self.ltv_ratio_map = get_ltv_ratio_map()
		self.sell_ltv_map = get_ltv_ratio_map(field="sell_ltv")

	def value_loan(self, loan, pledged_qty=None, fixed_securities=None):
		collateral = frappe._dict(
			pledged_qty=get_pledged_security_qty(loan=loan) if pledged_qty is None else pledged_qty,
			security_value=0.0,
			allowed_amount=0.0,
			sell_amount=0.0,
			has_sell_level=False,
			missing_price=False,
		)
		if fixed_securities is None:
			fixed_securities = get_fixed_securities(collateral.pledged_qty, loan=loan)

		for security, qty in collateral.pledged_qty.items():
			# Fully released or sold securities stay in the map at 0 and must not bring their sell level
			if flt(qty) <= 0:
				continue
			# A vehicle has no price: it counts at its pledged value and covers its eligible value
			if fixed := fixed_securities.get(security):
				collateral.security_value += fixed.value * flt(qty)
				collateral.allowed_amount += fixed.eligible * flt(qty)
				collateral.sell_amount += fixed.eligible * flt(qty)
				continue
			collateral.missing_price = collateral.missing_price or not flt(self.price_map.get(security))
			value = flt(self.price_map.get(security)) * flt(qty)
			sell_ltv = flt(self.sell_ltv_map.get(security))
			collateral.security_value += value
			collateral.allowed_amount += value * flt(self.ltv_ratio_map.get(security)) / 100
			# A security with no sell level never triggers an early sale by itself
			collateral.sell_amount += value * (sell_ltv or 100) / 100
			collateral.has_sell_level = collateral.has_sell_level or bool(sell_ltv)
		return collateral


def get_current_price_map():
	return frappe._dict(
		{security: price.loan_security_price for security, price in get_current_prices().items()}
	)


def get_outstanding_amount(loan):
	from lending.loan_management.doctype.loan_repayment.loan_repayment import (
		get_pending_principal_amount,
	)

	return get_pending_principal_amount(loan)


def get_current_ltv(loan_amount, security_value):
	return (flt(loan_amount) / security_value) * 100 if security_value else 0


def update_shortfall_status(loan, security_value, on_cancel=0, cure_method=None):
	loan_security_shortfall = frappe.db.get_value(
		"Loan Security Shortfall",
		{"loan": loan, "status": ("in", OPEN_STATUSES)},
		["name", "shortfall_amount", "creation"],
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
				"cure_method": cure_method or get_cure_method(loan_security_shortfall, loan),
			},
		)
		discard_untouched_sales(loan_security_shortfall.name)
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

	loan_security_price_map = get_current_price_map()

	filters = dict(DRAWN_SECURED_LOANS)

	if loan:
		filters["name"] = loan

	if applicant:
		filters["applicant"] = applicant

	loans = frappe.get_all("Loan", fields=OUTSTANDING_FIELDS, filters=filters)

	# Only a customer who pledged without a loan has collateral that covers all their loans.
	# Every other pledge belongs to one loan and is checked with it above.
	applicant_filters = {"applicant_type": "Customer"}
	if applicant:
		applicant_filters["applicant"] = applicant

	applicants = set(frappe.get_all("Sanctioned Loan Amount", filters=applicant_filters, pluck="applicant"))

	loan_shortfall_map = frappe._dict(
		frappe.get_all(
			"Loan Security Shortfall",
			fields=["loan", "name"],
			filters={"status": ("in", OPEN_STATUSES)},
			as_list=1,
		)
	)

	applicant_shortfall_map = frappe._dict(
		frappe.get_all(
			"Loan Security Shortfall",
			fields=["applicant", "name"],
			filters={"status": ("in", OPEN_STATUSES), "loan": ("is", "not set")},
			as_list=1,
		)
	)

	valuation = CollateralValuation(loan_security_price_map)

	# Loan-wise shortfall processing
	for loan in loans:
		collateral = value_loan_collateral(valuation, loan)
		if not collateral:
			continue

		outstanding_amount = collateral.outstanding_amount
		shortfall_amount = outstanding_amount - collateral.allowed_amount
		# A security with no current price is valued at 0, so a missing price raises a shortfall
		if has_pledged_qty(collateral.pledged_qty) and flt(shortfall_amount, 6) > 0:
			create_loan_security_shortfall(
				outstanding_amount,
				collateral.security_value,
				shortfall_amount,
				get_current_ltv(outstanding_amount, collateral.security_value),
				process_loan_security_shortfall,
				loan=loan.name,
				# A missing price counts as 0 and would start a sale on data, not on a price fall
				sale_triggered=not collateral.missing_price
				and collateral.has_sell_level
				and flt(outstanding_amount - collateral.sell_amount, 6) > 0,
				missing_price=collateral.missing_price,
			)
		elif loan_shortfall_map.get(loan.name) and flt(shortfall_amount, 6) <= 0:
			update_pending_shortfall(loan_shortfall_map.get(loan.name), loan.name)

	# Before the loop below, which reuses the name applicant
	for shortfall_applicant, shortfall in applicant_shortfall_map.items():
		if shortfall_applicant not in applicants and (not applicant or shortfall_applicant == applicant):
			close_shortfall_without_cover(shortfall)

	# Applicant-wise shortfall processing
	for applicant in applicants:
		pledged_securities = get_pledged_security_qty(applicant=applicant)
		fixed_values = get_fixed_security_values(
			[security for security, qty in pledged_securities.items() if flt(qty) > 0]
		)
		if only_fixed_valuation_securities(pledged_securities, fixed_values):
			continue

		security_value = get_total_pledged_security_value(applicant=applicant, on_shortfall_check=True)
		pending_principal_amount = get_pending_principal_amount_for_applicant(applicant)

		shortfall_amount = security_value - pending_principal_amount
		if flt(shortfall_amount) < 0:
			collateral = get_applicant_collateral(pledged_securities, fixed_values, loan_security_price_map)
			create_loan_security_shortfall(
				pending_principal_amount,
				security_value,
				abs(shortfall_amount),
				get_current_ltv(pending_principal_amount, collateral.security_value),
				process_loan_security_shortfall,
				applicant=applicant,
				missing_price=collateral.missing_price,
			)
		elif applicant_shortfall_map.get(applicant):
			update_pending_shortfall(applicant_shortfall_map[applicant], loan=None)

		sanctioned_limit = frappe.db.get_value(
			"Sanctioned Loan Amount", {"applicant": applicant}, "name"
		)
		if sanctioned_limit:
			frappe.db.set_value(
				"Sanctioned Loan Amount", sanctioned_limit, "sanctioned_amount_limit", security_value
			)


def value_loan_collateral(valuation, loan):
	# loan carries OUTSTANDING_FIELDS. None when only fixed-value securities are pledged.
	pledged_securities = get_pledged_security_qty(loan=loan.name)
	fixed_securities = get_fixed_securities(pledged_securities, loan=loan.name)
	if only_fixed_valuation_securities(pledged_securities, fixed_securities):
		return None

	collateral = valuation.value_loan(loan.name, pledged_securities, fixed_securities)
	collateral.outstanding_amount = get_outstanding_amount(loan)
	return collateral


def close_shortfall_without_cover(shortfall):
	# Raised against a customer who never pledged without a loan, so there was nothing to cure
	frappe.db.set_value(
		"Loan Security Shortfall",
		shortfall,
		{"status": "Completed", "shortfall_amount": 0, "shortfall_percentage": 0},
	)


def create_loan_security_shortfall(
	loan_amount,
	security_value,
	shortfall_amount,
	shortfall_ratio,
	process_loan_security_shortfall,
	loan=None,
	applicant=None,
	sale_triggered=False,
	missing_price=False,
):

	if loan:
		filters = {"loan": loan, "status": ("in", OPEN_STATUSES)}
	elif applicant:
		# Exclude loan-linked shortfalls: the applicant field is auto-filled via
		# fetch_from="loan.applicant", so without this guard the applicant-wise path
		# would find and overwrite loan-wise shortfalls with wrong security_value.
		filters = {"applicant": applicant, "status": ("in", OPEN_STATUSES), "loan": ("is", "not set")}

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
	ltv_shortfall.missing_price = missing_price
	if sale_triggered:
		ltv_shortfall.status = "Sale Triggered"
	ltv_shortfall.save()


def get_ltv_ratio_map(loan_securities=None, field="loan_to_value_ratio"):
	security = frappe.qb.DocType("Loan Security")
	security_type = frappe.qb.DocType("Loan Security Type")

	query = (
		frappe.qb.from_(security)
		.left_join(security_type)
		.on(security.loan_security_type == security_type.name)
		.select(
			security.name,
			security[field].as_("security_ratio"),
			security_type[field].as_("type_ratio"),
		)
	)
	if loan_securities:
		query = query.where(security.name.isin(loan_securities))

	return {
		row.name: flt(row.security_ratio) or flt(row.type_ratio)
		for row in query.run(as_dict=True)
	}


def only_fixed_valuation_securities(pledged_securities, fixed_securities=None):
	securities = [security for security, qty in pledged_securities.items() if flt(qty) > 0]
	if fixed_securities is None:
		fixed_securities = get_fixed_security_values(securities)
	return bool(securities) and all(security in fixed_securities for security in securities)


def has_pledged_qty(pledged_securities):
	return any(flt(qty) > 0 for qty in pledged_securities.values())


def get_applicant_collateral(pledged_securities, fixed_values, loan_security_price_map):
	security_value = 0.0
	missing_price = False
	for security, qty in pledged_securities.items():
		if flt(qty) <= 0:
			continue
		# A fixed-value security such as a vehicle has its own value and no market price
		if security in fixed_values:
			security_value += fixed_values[security] * flt(qty)
			continue
		price = flt(loan_security_price_map.get(security))
		security_value += price * flt(qty)
		missing_price = missing_price or not price

	return frappe._dict(security_value=security_value, missing_price=missing_price)


def recheck_loan_shortfall(loan, cure_method=None):
	shortfall = frappe.db.get_value(
		"Loan Security Shortfall",
		{"loan": loan, "status": ("in", OPEN_STATUSES)},
		"name",
		for_update=True,
	)
	if not shortfall:
		return

	collateral = value_loan_collateral(
		CollateralValuation(), frappe.db.get_value("Loan", loan, OUTSTANDING_FIELDS, as_dict=1)
	)
	if not collateral:
		return

	outstanding_amount = collateral.outstanding_amount
	shortfall_amount = outstanding_amount - collateral.allowed_amount

	if flt(shortfall_amount, 6) <= 0:
		update_pending_shortfall(shortfall, loan, cure_method)
	else:
		frappe.db.set_value(
			"Loan Security Shortfall",
			shortfall,
			{
				"security_value": collateral.security_value,
				"shortfall_amount": shortfall_amount,
				"shortfall_percentage": get_current_ltv(outstanding_amount, collateral.security_value),
			},
		)


def update_pending_shortfall(shortfall, loan, cure_method=None):
	shortfall_details = frappe.db.get_value(
		"Loan Security Shortfall", shortfall, ["name", "creation", "applicant"], as_dict=1
	)
	frappe.db.set_value(
		"Loan Security Shortfall",
		shortfall,
		{
			"status": "Completed",
			"shortfall_amount": 0,
			"shortfall_percentage": 0,
			"cure_method": cure_method or get_cure_method(shortfall_details, loan),
		},
	)
	discard_untouched_sales(shortfall)


def discard_untouched_sales(shortfall):
	for sale in frappe.get_all(
		"Loan Security Sale", filters={"loan_security_shortfall": shortfall, "docstatus": 0}, pluck="name"
	):
		if not frappe.db.exists("Loan Security Sale Item", {"parent": sale, "sold_qty": (">", 0)}):
			frappe.delete_doc("Loan Security Sale", sale, ignore_permissions=True)


def get_cure_method(shortfall, loan):
	if frappe.db.exists("Loan Security Sale", {"loan_security_shortfall": shortfall.name, "docstatus": 1}):
		return "Sale"

	since = {"creation": (">=", shortfall.creation), "docstatus": 1}
	# An applicant-wise shortfall has no loan, so look at everything the applicant did
	repayments = {"against_loan": loan} if loan else {"applicant": shortfall.applicant}
	pledges = {"loan": loan} if loan else {"applicant": shortfall.applicant}

	if frappe.db.exists("Loan Repayment", {**repayments, **since}):
		return "Repayment"
	if frappe.db.exists("Loan Security Assignment", {**pledges, "status": "Pledged", **since}):
		return "Additional Pledge"
	return "Price Recovery"


def get_pending_principal_amount_for_applicant(applicant):
	loan = frappe.qb.DocType("Loan")
	pending_principal_amount = frappe.qb.from_(loan).select(
		fn.Sum(loan.total_payment) - fn.Sum(loan.total_interest_payable) - fn.Sum(loan.total_principal_paid)
	).where(
		(loan.applicant == applicant) & (loan.status.isin(["Disbursed", "Partially Disbursed"]))
	).run()

	return flt(pending_principal_amount[0][0])

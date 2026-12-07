# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import math
import re
from difflib import SequenceMatcher

import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.query_builder import functions as fn
from frappe.utils import add_days, add_months, flt, getdate, nowdate

from erpnext.accounts.utils import get_balance_on

from lending.loan_management.utils import loan_accounting_enabled

MONTHS = [
	"January",
	"February",
	"March",
	"April",
	"May",
	"June",
	"July",
	"August",
	"September",
	"October",
	"November",
	"December",
]
RC_NAME_MATCH_THRESHOLD = 0.85
SUBVENTION_ITEM = "Vehicle Subvention"
OPEN_PDD_STATUSES = ("Pending", "Overdue")


def is_fixed_valuation_security(loan_security):
	loan_security_type = frappe.db.get_value("Loan Security", loan_security, "loan_security_type")
	return (
		frappe.db.get_value("Loan Security Type", loan_security_type, "valuation_method") == "Fixed Valuation"
	)


def get_fixed_security_value(loan_security):
	if is_fixed_valuation_security(loan_security):
		return flt(frappe.db.get_value("Loan Security", loan_security, "original_security_value"))


@frappe.whitelist()
def get_vehicle_pledge_values(
	loan_security: str,
	loan_product: str | None = None,
	loan: str | None = None,
	loan_application: str | None = None,
):
	vehicle_name = frappe.db.get_value("Loan Security", loan_security, "vehicle")
	if not vehicle_name:
		return {}

	vehicle = frappe.get_doc("Loan Vehicle", vehicle_name)
	vehicle.check_permission("read")

	if not loan_product and loan:
		frappe.has_permission("Loan", "read", loan, throw=True)
		loan_product = frappe.db.get_value("Loan", loan, "loan_product")
	elif not loan_product and loan_application:
		frappe.has_permission("Loan Application", "read", loan_application, throw=True)
		loan_product = frappe.db.get_value("Loan Application", loan_application, "loan_product")

	# The form shows the same haircut that apply_vehicle_rule sets on save
	rule = loan_product and get_ltv_rule(frappe.get_cached_doc("Loan Product", loan_product), vehicle)
	return {
		"vehicle": vehicle.name,
		"value": vehicle.asset_value,
		"haircut": 100 - flt(rule.max_ltv_percent) if rule else None,
	}


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def pledge_security_query(
	doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict
):
	# A list here would be read as a filter operator and match every applicant
	applicant_type, applicant = filters.get("applicant_type"), filters.get("applicant")
	if not isinstance(applicant_type, str) or not isinstance(applicant or "", str):
		frappe.throw(_("Applicant Type and Applicant must be plain values"), frappe.ValidationError)

	# Other securities as usual, plus only this applicant's vehicles that are still to be pledged
	vehicles = frappe.get_list(
		"Loan Vehicle",
		filters={"applicant_type": applicant_type, "applicant": applicant or "", "status": "Proposed"},
		pluck="name",
	)
	return frappe.get_list(
		"Loan Security",
		fields=["name", "loan_security_name"],
		# Frappe's own link search hides disabled records; keep that
		filters=[["name", "like", f"%{txt}%"], ["disabled", "!=", 1]],
		or_filters=[["vehicle", "is", "not set"], ["vehicle", "in", vehicles or [""]]],
		order_by="name",
		limit_start=start,
		limit_page_length=page_len,
		as_list=True,
	)


def get_fixed_security_values(loan_securities):
	# One query for any number of securities: a loan against shares has many and no vehicle
	if not loan_securities:
		return {}

	security = DocType("Loan Security")
	security_type = DocType("Loan Security Type")
	rows = (
		frappe.qb.from_(security)
		.inner_join(security_type)
		.on(security.loan_security_type == security_type.name)
		.select(security.name, security.original_security_value)
		.where(security.name.isin(list(loan_securities)))
		.where(security_type.valuation_method == "Fixed Valuation")
	).run(as_dict=True)

	return {row.name: flt(row.original_security_value) for row in rows}


def get_fixed_securities(loan_securities, loan=None, applicant=None):
	# {security: _dict(value, eligible)} for one loan, or across all of one applicant's loans
	if loan:
		return get_fixed_securities_by_loan({loan: loan_securities}).get(loan, {})

	fixed = {
		security: frappe._dict(value=value, eligible=0.0)
		for security, value in get_fixed_security_values(loan_securities).items()
	}
	if not fixed:
		return fixed

	totals = {}
	for row in get_pledged_fixed_amounts(list(fixed), applicant=applicant):
		amount, pledged_value, qty = totals.get(row.loan_security, (0.0, 0.0, 0.0))
		totals[row.loan_security] = (
			amount + flt(row.amount),
			pledged_value + flt(row.pledged_value),
			qty + flt(row.qty),
		)
	for security, (amount, pledged_value, qty) in totals.items():
		fixed[security].eligible = get_eligible_per_unit(fixed[security].value, amount, pledged_value, qty)

	return fixed


def get_fixed_securities_by_loan(securities_by_loan):
	# {loan: {security: _dict(value, eligible)}} in two queries for any number of loans
	values = get_fixed_security_values(
		{security for securities in securities_by_loan.values() for security in securities}
	)
	if not values:
		return {}

	fixed_by_loan = {}
	for loan, securities in securities_by_loan.items():
		fixed = {
			security: frappe._dict(value=values[security], eligible=0.0)
			for security in securities
			if security in values
		}
		if fixed:
			fixed_by_loan[loan] = fixed
	if not fixed_by_loan:
		return {}

	for row in get_pledged_fixed_amounts(list(values), loans=list(fixed_by_loan)):
		fixed = fixed_by_loan[row.loan].get(row.loan_security)
		if fixed:
			fixed.eligible = get_eligible_per_unit(fixed.value, row.amount, row.pledged_value, row.qty)

	return fixed_by_loan


def get_eligible_per_unit(value, eligible_amount, pledged_value, qty):
	# A value that fell since the pledge, as after a re-valuation of a repossessed vehicle, lowers
	# the eligible value by the same LTV; a higher value never lends more than was sanctioned
	if not flt(qty):
		return 0.0
	eligible_per_unit = flt(eligible_amount) / flt(qty)
	value_at_pledge = flt(pledged_value) / flt(qty)
	if value_at_pledge and flt(value) < value_at_pledge:
		return eligible_per_unit * flt(value) / value_at_pledge
	return eligible_per_unit


def get_pledged_fixed_amounts(securities, loans=None, applicant=None):
	# Pledged qty and eligible amount per loan and security, on assignments still pledged
	pledge = DocType("Pledge")
	assignment = DocType("Loan Security Assignment")
	query = (
		frappe.qb.from_(pledge)
		.inner_join(assignment)
		.on(pledge.parent == assignment.name)
		.select(
			assignment.loan,
			pledge.loan_security,
			fn.Sum(pledge.post_haircut_amount).as_("amount"),
			fn.Sum(pledge.amount).as_("pledged_value"),
			fn.Sum(pledge.qty).as_("qty"),
		)
		.where(pledge.loan_security.isin(securities))
		.where(assignment.docstatus == 1)
		.where(assignment.status == "Pledged")
		.groupby(assignment.loan, pledge.loan_security)
	)
	if loans is not None:
		query = query.where(assignment.loan.isin(loans))
	if applicant:
		query = query.where(assignment.applicant == applicant)

	return query.run(as_dict=True)


def get_loan_vehicles(loan):
	pledge = DocType("Pledge")
	assignment = DocType("Loan Security Assignment")
	loan_security = DocType("Loan Security")

	return (
		frappe.qb.from_(pledge)
		.inner_join(assignment)
		.on(pledge.parent == assignment.name)
		.inner_join(loan_security)
		.on(pledge.loan_security == loan_security.name)
		.select(loan_security.vehicle)
		.distinct()
		.where(assignment.loan == loan)
		.where(assignment.docstatus == 1)
		.where(assignment.status == "Pledged")
		.where(loan_security.vehicle.isnotnull())
	).run(pluck=True)


def get_vehicles_for_securities(securities):
	if not securities:
		return []

	return frappe.get_all(
		"Loan Security",
		filters={"name": ("in", securities), "vehicle": ("is", "set")},
		pluck="vehicle",
	)


def get_assignment_vehicles(loan_security_assignment):
	return get_vehicles_for_securities(
		frappe.get_all("Pledge", filters={"parent": loan_security_assignment}, pluck="loan_security")
	)


def get_vehicle_age_in_years(vehicle, on_date):
	on_date = getdate(on_date)
	month = MONTHS.index(vehicle.manufacturing_month) + 1
	months = (on_date.year - vehicle.manufacturing_year) * 12 + on_date.month - month
	return months / 12


def get_ltv_rule(loan_product, vehicle):
	rules = [
		rule
		for rule in loan_product.get("vehicle_ltv_rules")
		if rule.asset_condition == vehicle.asset_condition
		and (not rule.segment or rule.segment == vehicle.segment)
	]
	rules.sort(key=lambda rule: 0 if rule.segment else 1)
	return rules[0] if rules else None


def normalise_name(name):
	return re.sub(r"[^a-z0-9 ]", "", re.sub(r"\s+", " ", (name or "").casefold())).strip()


def get_application_vehicle_rows(doc):
	vehicle_rows = []
	for row in doc.get("proposed_pledges"):
		if row.vehicle:
			row.loan_security = frappe.db.get_value("Loan Vehicle", row.vehicle, "loan_security")
		elif row.loan_security:
			row.vehicle = frappe.db.get_value("Loan Security", row.loan_security, "vehicle")

		if row.vehicle:
			vehicle_rows.append(row)

	return vehicle_rows


def validate_loan_application(doc):
	vehicle_rows = get_application_vehicle_rows(doc)
	if not vehicle_rows:
		return

	context = get_vehicle_rule_context("Loan Application", doc.name, doc)
	validate_vehicle_count(len(vehicle_rows), context)

	for row in vehicle_rows:
		apply_vehicle_rule(row, get_proposed_vehicle(row, doc), context)


def validate_loan_application_approval(doc):
	if doc.status != "Approved":
		return

	vehicle_rows = [row for row in doc.get("proposed_pledges") if row.vehicle]
	if not vehicle_rows:
		return

	context = get_vehicle_rule_context("Loan Application", doc.name, doc)
	for row in vehicle_rows:
		vehicle = frappe.get_doc("Loan Vehicle", row.vehicle)
		validate_vehicle_for_approval(row, vehicle, get_ltv_rule(context.loan_product, vehicle), context)


def validate_assignment_vehicles(doc):
	vehicle_rows = []
	for row in doc.get("securities"):
		row.vehicle = row.loan_security and frappe.db.get_value("Loan Security", row.loan_security, "vehicle")
		if row.vehicle:
			vehicle_rows.append(row)

	if not vehicle_rows:
		return

	if doc.loan:
		context = get_vehicle_rule_context("Loan", doc.loan)
	elif doc.loan_application:
		context = get_vehicle_rule_context("Loan Application", doc.loan_application)
	else:
		frappe.throw(_("A vehicle can only be pledged against a Loan or a Loan Application"))

	pledged_vehicles = set(get_loan_vehicles(doc.loan)) if doc.loan else set()
	validate_vehicle_count(len(pledged_vehicles | {row.vehicle for row in vehicle_rows}), context)

	for row in vehicle_rows:
		vehicle = get_proposed_vehicle(row, doc)
		rule = apply_vehicle_rule(row, vehicle, context)
		validate_vehicle_for_approval(row, vehicle, rule, context)


def get_vehicle_rule_context(doctype, name, doc=None):
	if doc:
		values = doc
	elif doctype == "Loan":
		values = frappe.db.get_value(
			"Loan",
			name,
			[
				"loan_product",
				"posting_date",
				"applicant_name",
				"loan_amount",
				"rate_of_interest",
				"repayment_method",
				"repayment_periods",
				"repayment_frequency",
				"repayment_start_date",
				"monthly_repayment_amount",
			],
			as_dict=1,
		)
	else:
		values = frappe.db.get_value(
			doctype,
			name,
			[
				"loan_product",
				"posting_date",
				"applicant_name",
				"loan_amount",
				"rate_of_interest",
				"repayment_method",
				"repayment_periods",
				"repayment_amount",
			],
			as_dict=1,
		)

	context = frappe._dict(
		loan_product=frappe.get_cached_doc("Loan Product", values.loan_product),
		posting_date=getdate(values.posting_date),
		applicant_name=values.get("applicant_name"),
		repayment_frequency=values.get("repayment_frequency") or "Monthly",
		repayment_start_date=values.get("repayment_start_date"),
		repayment_periods=values.get("repayment_periods"),
	)
	if not context.repayment_periods and values.get("repayment_method") == "Repay Fixed Amount per Period":
		context.repayment_periods = get_periods_for_fixed_amount(
			values.get("loan_amount"),
			values.get("rate_of_interest"),
			values.get("monthly_repayment_amount") or values.get("repayment_amount"),
			context.repayment_frequency,
		)

	return context


PERIODS_PER_YEAR = {"Monthly": 12, "Quarterly": 4, "Weekly": 52, "Bi-Weekly": 26, "Daily": 365}


def get_periods_for_fixed_amount(loan_amount, rate_of_interest, repayment_amount, repayment_frequency):
	loan_amount, repayment_amount = flt(loan_amount), flt(repayment_amount)
	periods_per_year = PERIODS_PER_YEAR.get(repayment_frequency)
	if not loan_amount or not repayment_amount or not periods_per_year:
		return None

	rate = flt(rate_of_interest) / (100 * periods_per_year)
	if not rate:
		return math.ceil(loan_amount / repayment_amount)

	if repayment_amount <= loan_amount * rate:
		return None

	return math.ceil(
		(math.log(repayment_amount) - math.log(repayment_amount - loan_amount * rate)) / math.log(1 + rate)
	)


def get_maturity_date(context):
	if context.repayment_frequency == "One Time":
		return getdate(context.repayment_start_date) if context.repayment_start_date else None

	if not context.repayment_periods:
		return None

	if context.repayment_start_date:
		start, periods = getdate(context.repayment_start_date), context.repayment_periods - 1
	else:
		start, periods = context.posting_date, context.repayment_periods

	if context.repayment_frequency == "Quarterly":
		return add_months(start, 3 * periods)
	if context.repayment_frequency == "Weekly":
		return add_days(start, 7 * periods)
	if context.repayment_frequency == "Bi-Weekly":
		return add_days(start, 14 * periods)
	if context.repayment_frequency == "Daily":
		return add_days(start, periods)
	return add_months(start, periods)


def validate_vehicle_count(count, context):
	max_vehicles = context.loan_product.max_vehicles_per_loan or 1
	if count > max_vehicles:
		frappe.throw(
			_("Loan Product {0} allows at most {1} vehicle(s) per loan").format(
				frappe.bold(context.loan_product.name), max_vehicles
			)
		)


def get_proposed_vehicle(row, doc):
	vehicle = frappe.get_doc("Loan Vehicle", row.vehicle)
	if (vehicle.applicant_type, vehicle.applicant) != (doc.applicant_type, doc.applicant):
		frappe.throw(
			_("Row {0}: Vehicle {1} belongs to {2}, not to the applicant {3}").format(
				row.idx,
				frappe.bold(vehicle.name),
				frappe.bold(vehicle.applicant),
				frappe.bold(doc.applicant or doc.get("applicant_name") or ""),
			)
		)

	if vehicle.status in ("Financed", "Repossessed"):
		frappe.throw(
			_("Row {0}: Vehicle {1} is already financed under Loan {2}").format(
				row.idx, frappe.bold(vehicle.name), frappe.bold(vehicle.current_loan)
			)
		)

	if vehicle.status != "Proposed":
		frappe.throw(
			_("Row {0}: Vehicle {1} is {2}. Only a Proposed vehicle can be added.").format(
				row.idx, frappe.bold(vehicle.name), vehicle.status
			)
		)

	return vehicle


def apply_vehicle_rule(row, vehicle, context):
	rule = get_ltv_rule(context.loan_product, vehicle)
	if not rule:
		frappe.throw(
			_("Row {0}: Loan Product {1} has no LTV rule for a {2} {3} vehicle").format(
				row.idx, frappe.bold(context.loan_product.name), vehicle.asset_condition, vehicle.segment
			)
		)

	if not vehicle.asset_value:
		frappe.throw(
			_("Row {0}: Vehicle {1} has no asset value. Set the invoice value or submit a valuation.").format(
				row.idx, frappe.bold(vehicle.name)
			)
		)

	row.qty = 1
	row.loan_security_price = vehicle.asset_value
	row.haircut = 100 - flt(rule.max_ltv_percent)
	return rule


def validate_vehicle_for_approval(row, vehicle, rule, context):
	if rule.max_age_at_sanction_years:
		age = get_vehicle_age_in_years(vehicle, context.posting_date)
		if age > rule.max_age_at_sanction_years:
			frappe.throw(
				_("Row {0}: Vehicle {1} is {2} years old, above the {3} year limit at sanction").format(
					row.idx, frappe.bold(vehicle.name), flt(age, 1), rule.max_age_at_sanction_years
				)
			)

	maturity_date = rule.max_age_at_maturity_years and get_maturity_date(context)
	if maturity_date:
		age = get_vehicle_age_in_years(vehicle, maturity_date)
		if age > rule.max_age_at_maturity_years:
			frappe.throw(
				_("Row {0}: Vehicle {1} will be {2} years old at maturity, above the {3} year limit").format(
					row.idx, frappe.bold(vehicle.name), flt(age, 1), rule.max_age_at_maturity_years
				)
			)

	if vehicle.asset_condition != "New":
		validity_days = context.loan_product.valuation_validity_days or 90
		valuation_date = vehicle.valuation and frappe.db.get_value(
			"Vehicle Valuation", vehicle.valuation, "valuation_date"
		)
		if not valuation_date or getdate(valuation_date) < getdate(add_days(nowdate(), -validity_days)):
			frappe.throw(
				_("Row {0}: Vehicle {1} needs a valuation from the last {2} days").format(
					row.idx, frappe.bold(vehicle.name), validity_days
				)
			)

	validate_rc_owner_name(context, row, vehicle)


def validate_rc_owner_name(context, row, vehicle):
	applicant_name = context.applicant_name or vehicle.applicant_name
	if not vehicle.rc_owner_name or not applicant_name:
		return

	ratio = SequenceMatcher(
		None, normalise_name(vehicle.rc_owner_name), normalise_name(applicant_name)
	).ratio()
	if ratio >= RC_NAME_MATCH_THRESHOLD:
		return

	message = _("Row {0}: RC owner {1} does not match applicant {2}").format(
		row.idx, frappe.bold(vehicle.rc_owner_name), frappe.bold(applicant_name)
	)
	if frappe.db.get_single_value("Lending Settings", "block_on_rc_owner_name_mismatch"):
		frappe.throw(message, title=_("RC Owner Mismatch"))

	frappe.msgprint(message, title=_("RC Owner Mismatch"), indicator="orange")


def mark_vehicles_financed(loan_security_assignment, loan):
	company = frappe.db.get_value("Loan", loan, "company")
	for vehicle in get_assignment_vehicles(loan_security_assignment):
		values = {"status": "Financed", "current_loan": loan}
		if not frappe.db.get_value("Loan Vehicle", vehicle, "hypothecated_to"):
			values["hypothecated_to"] = company
		frappe.db.set_value("Loan Vehicle", vehicle, values)


def revert_vehicles_to_proposed(loan_security_assignment):
	for vehicle in get_assignment_vehicles(loan_security_assignment):
		frappe.db.set_value("Loan Vehicle", vehicle, {"status": "Proposed", "current_loan": None})


def update_vehicles_on_security_release(doc, cancel=False):
	from lending.loan_management.doctype.loan_security_release.loan_security_release import (
		get_pledged_security_qty,
	)

	if not doc.loan:
		return

	securities = [row.loan_security for row in doc.securities]
	if cancel:
		restore_released_assignments(doc.name)

	pledged_qty = get_pledged_security_qty(loan=doc.loan)
	vehicles = frappe.get_all(
		"Loan Security",
		filters={"name": ("in", securities), "vehicle": ("is", "set")},
		fields=["name", "vehicle"],
	)

	for row in vehicles:
		vehicle = frappe.db.get_value(
			"Loan Vehicle", row.vehicle, ["name", "status", "hypothecation_status"], as_dict=1
		)
		if cancel:
			if vehicle.status == "Released" and flt(pledged_qty.get(row.name)) > 0:
				values = {"status": "Financed", "noc_issued_on": None, "noc_issued_by": None}
				if vehicle.hypothecation_status == "Termination Requested":
					values["hypothecation_status"] = "Endorsed"
				frappe.db.set_value("Loan Vehicle", vehicle.name, values)
		elif vehicle.status == "Financed" and flt(pledged_qty.get(row.name)) <= 0:
			values = {"status": "Released"}
			if vehicle.hypothecation_status == "Endorsed":
				values["hypothecation_status"] = "Termination Requested"
			frappe.db.set_value("Loan Vehicle", vehicle.name, values)


def restore_released_assignments(loan_security_release):
	for assignment in frappe.get_all(
		"Loan Security Assignment",
		filters={"released_by": loan_security_release, "status": "Released", "docstatus": 1},
		pluck="name",
	):
		frappe.db.set_value(
			"Loan Security Assignment",
			assignment,
			{"status": "Pledged", "release_time": None, "released_by": None},
		)


def validate_disbursement(doc):
	vehicles = get_loan_vehicles(doc.against_loan)
	if not vehicles:
		return

	vehicle_rows = frappe.get_all(
		"Loan Vehicle",
		filters={"name": ("in", vehicles)},
		fields=["name", "asset_condition", "chassis_number", "engine_number", "dealer"],
	)
	for vehicle in vehicle_rows:
		if vehicle.asset_condition == "New" and not (vehicle.chassis_number and vehicle.engine_number):
			frappe.throw(
				_("Vehicle {0} needs a chassis and engine number before disbursement").format(
					frappe.bold(vehicle.name)
				)
			)

	validate_dealer_payee(doc, vehicle_rows)
	validate_delivery_order(doc)

	blocking = frappe.get_all(
		"Post Disbursal Document",
		filters={
			"loan": doc.against_loan,
			"blocks_next_disbursement": 1,
			"status": ("in", ("Pending", "Overdue")),
			"due_date": ("<", getdate(doc.disbursement_date)),
		},
		fields=["name", "document_type", "vehicle"],
	)
	if blocking:
		documents = ", ".join(f"{d.document_type} ({d.vehicle})" for d in blocking)
		frappe.throw(
			_("Overdue post disbursal documents block this disbursement: {0}").format(documents),
			title=_("Pending PDD"),
		)


def validate_dealer_payee(doc, vehicle_rows):
	dealers = {vehicle.dealer for vehicle in vehicle_rows if vehicle.dealer}

	# Only when one dealer sold every vehicle on the loan does the money go to that dealer by default
	sold_by_one_dealer = len(dealers) == 1 and all(vehicle.dealer for vehicle in vehicle_rows)
	if not doc.payee_type and sold_by_one_dealer:
		doc.payee_type = "Dealer"
		doc.payee = next(iter(dealers))

	if doc.payee_type == "Dealer" and dealers and doc.payee not in dealers:
		frappe.throw(
			_("Dealer {0} did not sell a vehicle on Loan {1}. Pay one of: {2}").format(
				frappe.bold(doc.payee),
				frappe.bold(doc.against_loan),
				", ".join(sorted(dealers)),
			),
			title=_("Wrong Dealer"),
		)


def get_open_delivery_order(loan, dealer, disbursement_date):
	return frappe.db.get_value(
		"Vehicle Delivery Order",
		{
			"loan": loan,
			"dealer": dealer,
			"docstatus": 1,
			"posting_date": ("<=", disbursement_date),
			"valid_till": (">=", disbursement_date),
		},
		"name",
		order_by="posting_date desc, creation desc",
	)


def get_paid_against_order(delivery_order, exclude=None):
	filters = {"delivery_order": delivery_order, "docstatus": 1}
	if exclude:
		filters["name"] = ("!=", exclude)
	return sum(flt(amount) for amount in frappe.get_all("Loan Disbursement", filters=filters, pluck="disbursed_amount"))


@frappe.whitelist()
def get_dealer_payout(
	loan: str, payee: str | None = None, disbursement_date: str | None = None, delivery_order: str | None = None
):
	# What the disbursement form needs to pay a dealer: the same defaults the server applies on save
	frappe.has_permission("Loan", "read", doc=loan, throw=True)
	vehicles = frappe.get_all(
		"Loan Vehicle", filters={"name": ("in", get_loan_vehicles(loan) or [""])}, fields=["dealer"]
	)
	dealers = sorted({vehicle.dealer for vehicle in vehicles if vehicle.dealer})
	sold_by_one_dealer = len(dealers) == 1 and all(vehicle.dealer for vehicle in vehicles)
	payee = payee or (dealers[0] if sold_by_one_dealer else None)

	if payee and not delivery_order:
		delivery_order = get_open_delivery_order(loan, payee, getdate(disbursement_date))

	remaining = None
	if delivery_order:
		frappe.has_permission("Vehicle Delivery Order", "read", doc=delivery_order, throw=True)
		promised = flt(frappe.db.get_value("Vehicle Delivery Order", delivery_order, "total_finance_amount"))
		remaining = max(flt(promised - get_paid_against_order(delivery_order), 2), 0)

	return {
		"dealers": dealers,
		"sold_by_one_dealer": sold_by_one_dealer,
		"payee": payee,
		"delivery_order": delivery_order,
		"remaining": remaining,
	}


def validate_delivery_order(doc):
	if doc.payee_type != "Dealer":
		doc.delivery_order = None
		return

	disbursement_date = getdate(doc.disbursement_date)
	if not doc.delivery_order:
		doc.delivery_order = get_open_delivery_order(doc.against_loan, doc.payee, disbursement_date)
	if not doc.delivery_order:
		frappe.throw(
			_("Issue a Vehicle Delivery Order to {0} on Loan {1} before paying the dealer").format(
				frappe.bold(doc.payee), frappe.bold(doc.against_loan)
			),
			title=_("Delivery Order Needed"),
		)

	order = frappe.db.get_value(
		"Vehicle Delivery Order",
		doc.delivery_order,
		[
			"loan",
			"dealer",
			"docstatus",
			"posting_date",
			"valid_till",
			"total_finance_amount",
			"margin_collected_by",
			"total_margin_money",
			"subvention_source",
			"subvention_amount",
		],
		as_dict=True,
	)
	if order.docstatus != 1 or order.loan != doc.against_loan or order.dealer != doc.payee:
		frappe.throw(
			_("Vehicle Delivery Order {0} is not a submitted order to {1} on Loan {2}").format(
				frappe.bold(doc.delivery_order), frappe.bold(doc.payee), frappe.bold(doc.against_loan)
			)
		)
	if getdate(order.posting_date) > disbursement_date:
		frappe.throw(
			_("Vehicle Delivery Order {0} is dated {1}, after this disbursement").format(
				frappe.bold(doc.delivery_order), frappe.format_value(order.posting_date, {"fieldtype": "Date"})
			)
		)
	if getdate(order.valid_till) < disbursement_date:
		frappe.throw(
			_("Vehicle Delivery Order {0} expired on {1}. Issue a new one to pay the dealer.").format(
				frappe.bold(doc.delivery_order), frappe.format_value(order.valid_till, {"fieldtype": "Date"})
			)
		)

	paid = get_paid_against_order(doc.delivery_order, exclude=doc.name)
	if flt(paid + flt(doc.disbursed_amount), 2) > flt(order.total_finance_amount, 2):
		frappe.throw(
			_(
				"Vehicle Delivery Order {0} promises the dealer {1}. {2} is already paid against it, so {3} more would exceed it."
			).format(
				frappe.bold(doc.delivery_order),
				frappe.format_value(order.total_finance_amount, {"fieldtype": "Currency"}),
				frappe.format_value(paid, {"fieldtype": "Currency"}),
				frappe.format_value(doc.disbursed_amount, {"fieldtype": "Currency"}),
			),
			title=_("More Than the Delivery Order"),
		)

	doc.margin_money_amount = get_margin_to_pass_on(doc, order)
	if flt(doc.margin_money_amount) and doc.docstatus == 1:
		validate_margin_received(doc)

	doc.subvention_source, doc.subvention_amount = get_subvention_to_book(doc, order)
	if flt(doc.subvention_amount):
		validate_subvention(doc)


def get_subvention_to_book(doc, order):
	if not flt(order.subvention_amount):
		return None, 0
	# The order's subvention is booked once, with the first disbursement against it
	booked = frappe.db.exists(
		"Loan Disbursement",
		{
			"delivery_order": doc.delivery_order,
			"docstatus": 1,
			"subvention_amount": (">", 0),
			"name": ("!=", doc.name),
		},
	)
	return (None, 0) if booked else (order.subvention_source, flt(order.subvention_amount))


def validate_subvention(doc):
	if doc.subvention_source == "Dealer" and flt(doc.subvention_amount) > flt(doc.disbursed_amount):
		frappe.throw(
			_(
				"The dealer's subvention of {0} is kept from the first payment against the delivery order, which is only {1}. Pay the dealer at least the subvention."
			).format(
				frappe.format_value(doc.subvention_amount, {"fieldtype": "Currency"}),
				frappe.format_value(doc.disbursed_amount, {"fieldtype": "Currency"}),
			),
			title=_("Payment Smaller Than Subvention"),
		)

	if doc.subvention_source == "OEM":
		# Checked here, so a submit does not fail half way while making the invoice
		scheme = frappe.db.get_value("Vehicle Delivery Order", doc.delivery_order, "subvention_scheme")
		if not frappe.db.get_value("Subvention Scheme", scheme, "oem"):
			frappe.throw(_("Set the OEM on Subvention Scheme {0} to bill it").format(frappe.bold(scheme)))
		if not frappe.db.exists("Item", SUBVENTION_ITEM):
			frappe.throw(
				_("Item {0} is missing. It is made with the vehicle finance defaults; create it to bill the OEM.").format(
					frappe.bold(SUBVENTION_ITEM)
				)
			)

	if not loan_accounting_enabled(doc.company):
		return
	account = frappe.db.get_value("Loan Product", doc.loan_product, "subvention_account")
	if not account:
		frappe.throw(
			_("Set the Unearned Subvention Account on Loan Product {0} to book the subvention").format(
				frappe.bold(doc.loan_product)
			)
		)
	# The dealer's deduction is posted without a party, which a receivable or payable account needs
	if frappe.db.get_value("Account", account, "account_type") in ("Receivable", "Payable"):
		frappe.throw(
			_("Unearned Subvention Account {0} cannot be a receivable or payable account").format(
				frappe.bold(account)
			)
		)


def create_subvention_invoice(doc):
	if doc.subvention_source != "OEM" or not flt(doc.subvention_amount):
		return

	scheme = frappe.db.get_value("Vehicle Delivery Order", doc.delivery_order, "subvention_scheme")
	invoice = frappe.new_doc("Sales Invoice")
	invoice.update(
		{
			"customer": frappe.db.get_value("Subvention Scheme", scheme, "oem"),
			"company": doc.company,
			"set_posting_time": 1,
			"posting_date": doc.disbursement_date,
			"due_date": doc.disbursement_date,
			"remarks": _("Subvention under {0} on Loan {1}, Delivery Order {2}").format(
				scheme, doc.against_loan, doc.delivery_order
			),
		}
	)
	invoice.append(
		"items",
		{
			"item_code": SUBVENTION_ITEM,
			"qty": 1,
			"rate": flt(doc.subvention_amount),
			"income_account": frappe.db.get_value("Loan Product", doc.loan_product, "subvention_account"),
			"cost_center": doc.cost_center,
			"description": _("Subvention on Loan {0}").format(doc.against_loan),
		}
	)
	invoice.set_missing_values()
	# A draft for staff to check its taxes and submit; the user disbursing may not create invoices
	invoice.insert(ignore_permissions=True)
	doc.db_set("subvention_invoice", invoice.name)


def remove_subvention_invoice(doc):
	if not doc.subvention_invoice:
		return
	docstatus = frappe.db.get_value("Sales Invoice", doc.subvention_invoice, "docstatus")
	if docstatus == 1:
		frappe.throw(
			_("Cancel Subvention Invoice {0} before you cancel this disbursement").format(
				frappe.bold(doc.subvention_invoice)
			)
		)
	invoice = doc.subvention_invoice
	doc.db_set("subvention_invoice", None)
	if docstatus == 0:
		frappe.delete_doc("Sales Invoice", invoice, ignore_permissions=True)


def get_margin_to_pass_on(doc, order):
	if order.margin_collected_by != "Lender":
		return 0
	# The dealer gets the margin once, with the first disbursement against the order
	passed_on = frappe.db.exists(
		"Loan Disbursement",
		{
			"delivery_order": doc.delivery_order,
			"docstatus": 1,
			"margin_money_amount": (">", 0),
			"name": ("!=", doc.name),
		},
	)
	return 0 if passed_on else flt(order.total_margin_money)


def validate_margin_received(doc):
	if not loan_accounting_enabled(doc.company):
		return

	account = frappe.db.get_value("Loan Product", doc.loan_product, "margin_money_account")
	if not account:
		frappe.throw(
			_("Set the Margin Money Account on Loan Product {0} to pass the borrower's margin money to the dealer").format(
				frappe.bold(doc.loan_product)
			)
		)

	# Two loans of one borrower must not both spend the same margin. The Loan is already locked, so
	# locking the borrower next keeps the Loan-then-applicant order that a sale and a release use.
	frappe.db.get_value(doc.applicant_type, doc.applicant, "name", for_update=True)

	# The borrower's Payment Entry leaves a credit balance on the account. Every argument is passed,
	# because get_balance_on falls back to the request's form values for a missing one.
	received = -flt(
		get_balance_on(
			account=account,
			date=getdate(doc.disbursement_date),
			party_type=doc.applicant_type,
			party=doc.applicant,
			company=doc.company,
			ignore_account_permission=True,
		)
	)
	if flt(received, 2) < flt(doc.margin_money_amount, 2):
		frappe.throw(
			_(
				"{0} has paid {1} of the margin money {2} into {3}. Record the rest with a Payment Entry before paying the dealer."
			).format(
				frappe.bold(doc.applicant),
				frappe.format_value(max(received, 0), {"fieldtype": "Currency"}),
				frappe.format_value(doc.margin_money_amount, {"fieldtype": "Currency"}),
				frappe.bold(account),
			),
			title=_("Margin Money Not Received"),
		)


def create_post_disbursal_documents(doc):
	vehicles = get_loan_vehicles(doc.against_loan)
	if not vehicles:
		return

	loan_product = frappe.db.get_value("Loan", doc.against_loan, "loan_product")
	requirements = frappe.get_cached_doc("Loan Product", loan_product).get("pdd_requirements")
	if not requirements:
		return

	for vehicle in frappe.get_all(
		"Loan Vehicle",
		filters={"name": ("in", vehicles)},
		fields=["name", "asset_condition", "hypothecation_status", "invoice_copy"],
	):
		for requirement in requirements:
			if requirement.asset_condition and requirement.asset_condition != vehicle.asset_condition:
				continue

			# A used or refinanced vehicle comes with an RC from before this loan, without the lender on it
			if requirement.document_type == "RC" and vehicle.hypothecation_status == "Endorsed":
				continue

			if requirement.document_type == "Tax Invoice" and vehicle.invoice_copy:
				continue

			if frappe.db.exists(
				"Post Disbursal Document",
				{"loan": doc.against_loan, "vehicle": vehicle.name, "document_type": requirement.document_type},
			):
				continue

			frappe.get_doc(
				{
					"doctype": "Post Disbursal Document",
					"loan": doc.against_loan,
					"loan_disbursement": doc.name,
					"vehicle": vehicle.name,
					"document_type": requirement.document_type,
					"due_date": add_days(doc.disbursement_date, requirement.due_in_days),
					"blocks_next_disbursement": requirement.blocks_next_disbursement,
				}
			).insert(ignore_permissions=True)


def delete_post_disbursal_documents(doc):
	remaining = frappe.get_all(
		"Loan Disbursement",
		filters={"against_loan": doc.against_loan, "docstatus": 1, "name": ("!=", doc.name)},
		order_by="disbursement_date asc, creation asc",
		pluck="name",
		limit=1,
	)

	for document in frappe.get_all(
		"Post Disbursal Document",
		filters={"loan_disbursement": doc.name},
		fields=["name", "status"],
	):
		if remaining:
			frappe.db.set_value("Post Disbursal Document", document.name, "loan_disbursement", remaining[0])
		elif document.status in OPEN_PDD_STATUSES:
			frappe.delete_doc("Post Disbursal Document", document.name, ignore_permissions=True)


@frappe.whitelist()
def issue_noc(loan: str):
	from lending.loan_management.doctype.loan_security_release.loan_security_release import (
		get_pledged_security_qty,
	)

	loan_doc = frappe.get_doc("Loan", loan)
	loan_doc.check_permission("write")

	allowed_statuses = ["Closed", "Loan Closure Requested"]
	if frappe.db.get_single_value("Lending Settings", "issue_noc_on_settled_loans"):
		allowed_statuses.append("Settled")

	if loan_doc.status not in allowed_statuses:
		frappe.throw(_("NOC cannot be issued for a loan in {0} status").format(frappe.bold(loan_doc.status)))

	vehicles = frappe.get_all(
		"Loan Vehicle",
		filters={"current_loan": loan, "status": ("in", ("Financed", "Released")), "noc_issued_on": ("is", "not set")},
		fields=["name", "loan_security"],
	)
	if not vehicles:
		frappe.throw(_("No vehicle on Loan {0} is waiting for a NOC").format(frappe.bold(loan)))

	pledged_qty = get_pledged_security_qty(loan=loan)
	securities = [
		{"loan_security": v.loan_security, "qty": pledged_qty[v.loan_security]}
		for v in vehicles
		if flt(pledged_qty.get(v.loan_security)) > 0
	]

	release = None
	if securities:
		release = frappe.new_doc("Loan Security Release")
		release.applicant_type = loan_doc.applicant_type
		release.applicant = loan_doc.applicant
		release.loan = loan
		release.company = loan_doc.company
		release.description = _("Released on NOC issue")
		for security in securities:
			release.append("securities", security)
		release.insert()
		release.submit()
		release.status = "Approved"
		release.save()

	if not any(flt(qty) > 0 for qty in get_pledged_security_qty(loan=loan).values()):
		for assignment in frappe.get_all(
			"Loan Security Assignment",
			filters={"loan": loan, "status": "Pledged", "docstatus": 1},
			pluck="name",
		):
			frappe.db.set_value(
				"Loan Security Assignment",
				assignment,
				{"status": "Released", "released_by": release and release.name},
			)

	for vehicle in vehicles:
		frappe.db.set_value(
			"Loan Vehicle",
			vehicle.name,
			{"noc_issued_on": nowdate(), "noc_issued_by": frappe.session.user},
		)

	return [vehicle.name for vehicle in vehicles]

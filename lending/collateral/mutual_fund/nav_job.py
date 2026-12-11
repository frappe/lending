# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt, formatdate, getdate, nowdate

from lending.collateral.mutual_fund.registry import NAV_FIELD, SETTINGS, call, get_adapter_key


def update_navs():
	if not get_adapter_key(NAV_FIELD):
		return

	navs = fetch_navs()
	if not navs:
		return

	for security_type in frappe.get_all("Loan Security Type", {"is_mutual_fund": 1}, pluck="name"):
		# Liquid and overnight funds also publish a NAV for weekends and holidays, so a type that holds
		# them beside other funds needs one update for each date, or the other funds lose a day's price
		for price_date in get_nav_dates(navs, get_pledged_scheme_codes(security_type)):
			try:
				create_price_update(security_type, price_date, navs)
			except Exception:
				frappe.log_error(title=_("Mutual fund NAV update failed for {0}").format(security_type))


def fetch_navs():
	output = call(NAV_FIELD, "fetch_navs", {"date": nowdate()}, frappe.get_single(SETTINGS))
	return output and output.get("navs")


def create_price_update(security_type, price_date, navs):
	if frappe.db.exists(
		"Loan Security Price Update",
		{"loan_security_type": security_type, "price_date": price_date, "docstatus": ("<", 2)},
	):
		return None

	update = frappe.new_doc("Loan Security Price Update")
	update.loan_security_type = security_type
	update.price_date = price_date
	update.get_securities()
	if not update.items:
		return None

	fill_prices(update, navs)
	update.insert(ignore_permissions=True)
	update.submit()
	return update.name


@frappe.whitelist(methods=["POST"])
def fetch_latest_nav(doc: str | dict):
	doc = frappe.get_doc(frappe.parse_json(doc))
	doc.check_permission("write")
	validate_price_update(doc)

	navs = fetch_navs()
	if not navs:
		return None

	filled = fill_prices(doc, navs)
	doc.save()
	return {"name": doc.name, "filled": filled}


def fill_prices(doc, navs):
	prices = navs_on(navs, getdate(doc.price_date))

	rows = {row.loan_security: row for row in doc.items}
	filled = 0
	for security in get_securities_to_price(doc):
		nav = prices.get(security.scheme_code.strip())
		if not nav:
			continue
		row = rows.get(security.name) or doc.append("items", {"loan_security": security.name})
		row.price = nav
		filled += 1

	if not filled:
		frappe.throw(
			_("No NAV dated {0} came for any security of type {1}").format(
				frappe.bold(formatdate(doc.price_date)), frappe.bold(doc.loan_security_type)
			)
		)

	# A row left without a price would block the save. Dropped, it counts as missing instead
	doc.set("items", [row for row in doc.items if flt(row.price) > 0])
	return filled


def navs_on(navs, price_date):
	return {
		str(row["scheme_code"]).strip(): flt(row["nav"])
		for row in navs
		if flt(row["nav"]) > 0 and getdate(row["nav_date"]) == price_date
	}


def validate_price_update(doc):
	if doc.docstatus != 0:
		frappe.throw(_("Only a draft Loan Security Price Update can fetch NAVs"))
	if not doc.price_date:
		frappe.throw(_("Set the Price Date before you fetch NAVs"))
	if not (
		doc.loan_security_type
		and frappe.db.get_value("Loan Security Type", doc.loan_security_type, "is_mutual_fund")
	):
		frappe.throw(
			_("Loan Security Type {0} is not a mutual fund").format(frappe.bold(doc.loan_security_type or ""))
		)


def get_securities_to_price(doc):
	return frappe.get_all(
		"Loan Security",
		filters={
			"loan_security_type": doc.loan_security_type,
			"disabled": 0,
			"scheme_code": ("is", "set"),
		},
		fields=["name", "scheme_code"],
		order_by="name",
	)


def get_pledged_scheme_codes(security_type):
	# The same securities an update prices, so a date found here always fills at least one row
	update = frappe.new_doc("Loan Security Price Update")
	update.loan_security_type = security_type
	securities = update.get_pledged_securities()
	if not securities:
		return set()

	codes = frappe.get_all(
		"Loan Security",
		filters={"name": ("in", list(securities)), "scheme_code": ("is", "set")},
		pluck="scheme_code",
	)
	return {code.strip() for code in codes}


def get_nav_dates(navs, scheme_codes):
	latest = {}
	for row in navs:
		code = str(row["scheme_code"]).strip()
		if code not in scheme_codes or flt(row["nav"]) <= 0:
			continue
		nav_date = getdate(row["nav_date"])
		latest[code] = max(latest.get(code, nav_date), nav_date)

	# Oldest first, so each later update ends the price the one before it set
	return sorted(set(latest.values()))

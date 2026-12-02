# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class SourcingChannel(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		channel_name: DF.Data
		disabled: DF.Check
		sourced_by_partner: DF.Check
	# end: auto-generated types

	pass


def get_allowed_channels(loan_product):
	if not loan_product:
		return []

	return frappe.get_all(
		"Loan Product Sourcing Channel",
		filters={"parenttype": "Loan Product", "parent": loan_product},
		pluck="sourcing_channel",
	)


def validate_sourcing_channel(doc):
	channel = doc.sourcing_channel and frappe.db.get_value(
		"Sourcing Channel", doc.sourcing_channel, ["disabled", "sourced_by_partner"], as_dict=True
	)
	# Frappe skips fetches on submit and import, so the flag is read here rather than trusted
	doc.sourced_by_partner = channel.sourced_by_partner if channel else 0
	if not channel:
		doc.dsa = None
		return

	if channel.disabled and doc.has_value_changed("sourcing_channel"):
		frappe.throw(_("Sourcing Channel {0} is disabled.").format(frappe.bold(doc.sourcing_channel)))

	allowed = get_allowed_channels(doc.loan_product)
	if allowed and doc.sourcing_channel not in allowed:
		frappe.throw(
			_("Loan Product {0} does not allow the {1} sourcing channel.").format(
				frappe.bold(doc.loan_product), frappe.bold(doc.sourcing_channel)
			)
		)

	if not doc.sourced_by_partner:
		doc.dsa = None


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def sourcing_channel_query(
	doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict
):
	# A list here would be read as a filter operator and match every product
	loan_product = filters.get("loan_product")
	if not isinstance(loan_product or "", str):
		frappe.throw(_("Loan Product must be a plain value"), frappe.ValidationError)

	conditions = {"disabled": 0, "name": ("like", f"%{txt}%")}
	allowed = get_allowed_channels(loan_product)
	if allowed:
		conditions["name"] = ("in", [channel for channel in allowed if txt.lower() in channel.lower()])

	return frappe.get_list(
		"Sourcing Channel",
		filters=conditions,
		fields=["name"],
		limit_start=start,
		limit_page_length=page_len,
		order_by="name",
		as_list=True,
	)

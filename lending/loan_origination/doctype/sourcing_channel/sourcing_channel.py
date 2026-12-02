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

	if not doc.sourced_by_partner:
		doc.dsa = None

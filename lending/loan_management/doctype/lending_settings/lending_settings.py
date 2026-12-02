# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

# A field of a single doctype has no saved value until the form is saved, and the form shows
# and saves it as 0, not its default: no wait before presenting again, and no attempts left.
FIELDS_WITH_DEFAULTS = ("presentation_lead_days", "retry_wait_days", "max_presentation_attempts")


class LendingSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		auto_create_customer: DF.Check
		auto_present_debits: DF.Check
		bounce_charge_type: DF.Link | None
		collection_mode_of_payment: DF.Link | None
		collection_provider: DF.Data | None
		levy_bounce_charge_automatically: DF.Check
		max_presentation_attempts: DF.Int
		portal_logo: DF.AttachImage | None
		presentation_lead_days: DF.Int
		retry_wait_days: DF.Int
	# end: auto-generated types

	pass


def set_missing_collection_defaults():
	meta = frappe.get_meta("Lending Settings")

	for fieldname in FIELDS_WITH_DEFAULTS:
		saved = frappe.db.get_value(
			"Singles", {"doctype": "Lending Settings", "field": fieldname}, "value", order_by=None
		)
		if saved is None:
			frappe.db.set_single_value("Lending Settings", fieldname, meta.get_field(fieldname).default)

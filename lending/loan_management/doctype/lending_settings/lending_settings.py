# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

# import frappe
from frappe.model.document import Document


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

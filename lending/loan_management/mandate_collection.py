# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _


def get_collection_provider(required: bool = False) -> str | None:
	provider = frappe.db.get_single_value("Lending Settings", "collection_provider")

	if not provider and required:
		frappe.throw(_("Set a Collection Provider in Lending Settings first."))

	return provider or None

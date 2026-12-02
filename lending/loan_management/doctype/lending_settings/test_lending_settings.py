# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe

from lending.loan_management.doctype.lending_settings.lending_settings import (
	FIELDS_WITH_DEFAULTS,
	set_missing_collection_defaults,
)
from lending.tests.utils import LendingTestSuite


class TestLendingSettings(LendingTestSuite):
	def test_fields_never_saved_get_their_defaults(self):
		frappe.db.delete("Singles", {"doctype": "Lending Settings", "field": ("in", FIELDS_WITH_DEFAULTS)})

		set_missing_collection_defaults()

		self.assertEqual(frappe.db.get_single_value("Lending Settings", "presentation_lead_days"), 2)
		self.assertEqual(frappe.db.get_single_value("Lending Settings", "retry_wait_days"), 3)
		self.assertEqual(frappe.db.get_single_value("Lending Settings", "max_presentation_attempts"), 3)

	def test_values_already_saved_are_kept(self):
		frappe.db.set_single_value("Lending Settings", {"retry_wait_days": 0, "max_presentation_attempts": 5})

		set_missing_collection_defaults()

		self.assertEqual(frappe.db.get_single_value("Lending Settings", "retry_wait_days"), 0)
		self.assertEqual(frappe.db.get_single_value("Lending Settings", "max_presentation_attempts"), 5)

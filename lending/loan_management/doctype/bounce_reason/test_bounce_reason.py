# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase

from lending.loan_management.doctype.bounce_reason.bounce_reason import get_bounce_reason


class TestBounceReason(IntegrationTestCase):
	def test_name_is_channel_and_code(self):
		doc = frappe.get_doc(
			{
				"doctype": "Bounce Reason",
				"rail": "TestRail",
				"reason_code": "04",
				"reason_name": "Balance Insufficient",
				"can_represent": 1,
				"monthly_limit": 2,
			}
		).insert()

		self.assertEqual(doc.name, "TestRail-04")
		self.assertEqual(get_bounce_reason("TestRail", "04"), "TestRail-04")
		self.assertIsNone(get_bounce_reason("TestRail", "99"))
		self.assertIsNone(get_bounce_reason("TestRail", None))

	def test_no_limit_kept_when_it_cannot_be_presented_again(self):
		doc = frappe.get_doc(
			{
				"doctype": "Bounce Reason",
				"rail": "TestRail",
				"reason_code": "T1",
				"reason_name": "Test",
				"can_represent": 0,
				"monthly_limit": 3,
			}
		).insert()
		self.assertEqual(doc.monthly_limit, 0)

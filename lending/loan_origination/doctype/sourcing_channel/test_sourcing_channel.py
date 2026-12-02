# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe

from lending.install import add_sourcing_channels
from lending.loan_origination.doctype.sourcing_channel.sourcing_channel import (
	sourcing_channel_query,
	validate_sourcing_channel,
)
from lending.tests.test_utils import master_init
from lending.tests.utils import LendingTestSuite

PRODUCT = "Term Loan Product 4"


def make_application(sourcing_channel, dsa=None):
	return frappe.get_doc(
		{
			"doctype": "Loan Application",
			"loan_product": PRODUCT,
			"sourcing_channel": sourcing_channel,
			"dsa": dsa,
		}
	)


class TestSourcingChannel(LendingTestSuite):
	def setUp(self):
		master_init()
		add_sourcing_channels()

	def test_product_rejects_a_channel_it_does_not_allow(self):
		product = frappe.get_doc("Loan Product", PRODUCT)
		product.append("allowed_sourcing_channels", {"sourcing_channel": "Direct"})
		product.save()

		self.assertRaises(frappe.ValidationError, validate_sourcing_channel, make_application("DSA"))
		validate_sourcing_channel(make_application("Direct"))

		channels = sourcing_channel_query("Sourcing Channel", "", "name", 0, 20, {"loan_product": PRODUCT})
		self.assertEqual([row[0] for row in channels], ["Direct"])

	def test_product_without_a_list_allows_every_channel(self):
		doc = make_application("DSA", dsa="_Test Supplier")
		validate_sourcing_channel(doc)
		self.assertEqual(doc.sourced_by_partner, 1)
		self.assertEqual(doc.dsa, "_Test Supplier")

	def test_direct_channel_drops_a_stale_partner(self):
		doc = make_application("Direct", dsa="_Test Supplier")
		validate_sourcing_channel(doc)
		self.assertIsNone(doc.dsa)

	def test_disabled_channel_cannot_be_picked(self):
		frappe.db.set_value("Sourcing Channel", "DSA", "disabled", 1)
		self.assertRaises(frappe.ValidationError, validate_sourcing_channel, make_application("DSA"))

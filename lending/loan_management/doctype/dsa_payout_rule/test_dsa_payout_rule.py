# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe

from lending.loan_management.doctype.dsa_payout_rule.dsa_payout_rule import get_commission
from lending.tests.utils import LendingTestSuite


def make_rule(**values):
	rule = frappe.new_doc("DSA Payout Rule")
	rule.update({"valid_from": "2026-01-01", **values})
	rule.validate()
	return rule


class TestDSAPayoutRule(LendingTestSuite):
	def test_title_names_the_commission_and_who_it_covers(self):
		self.assertEqual(make_rule(rate=0.75).title, "0.75% · All DSAs · All products")

		rule = make_rule(basis="Fixed Amount", amount_per_loan=2000, loan_product="Term Loan Product 4")
		self.assertIn("2,000 per loan", rule.title)
		self.assertTrue(rule.title.endswith("· All DSAs · Term Loan Product 4"))

	def test_fixed_amount_drops_the_minimum_and_maximum(self):
		rule = make_rule(basis="Fixed Amount", amount_per_loan=2000, minimum_payout=5000, maximum_payout=1000)
		self.assertEqual((rule.minimum_payout, rule.maximum_payout), (0, 0))
		self.assertEqual(get_commission(rule, 1000000), 2000)

	def test_percentage_keeps_its_limits(self):
		rule = make_rule(rate=1, minimum_payout=1000, maximum_payout=5000)
		self.assertEqual(get_commission(rule, 50000), 1000)
		self.assertEqual(get_commission(rule, 300000), 3000)
		self.assertEqual(get_commission(rule, 800000), 5000)

# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe

from lending.tests.utils import LendingTestSuite


class TestLoanProduct(LendingTestSuite):
	def test_collateral_subtype_follows_collateral_type(self):
		product = frappe.get_doc("Loan Product", "Personal Loan")
		product.is_secured_loan = 1
		product.collateral_type = "Mutual Fund"
		product.fund_type = "Debt"
		product.metal = "Gold"
		product.save()
		self.assertEqual(product.fund_type, "Debt")
		self.assertIsNone(product.metal)

		product.collateral_type = "Precious Metal"
		product.metal = "Silver"
		product.save()
		self.assertIsNone(product.fund_type)
		self.assertEqual(product.metal, "Silver")

	def test_unsecured_product_has_no_collateral(self):
		product = frappe.get_doc("Loan Product", "Personal Loan")
		product.is_secured_loan = 1
		product.collateral_type = "Mutual Fund"
		product.fund_type = "Equity"
		product.save()

		product.is_secured_loan = 0
		product.save()
		self.assertIsNone(product.collateral_type)
		self.assertIsNone(product.fund_type)

	def test_secured_product_needs_collateral_type(self):
		product = frappe.get_doc("Loan Product", "Personal Loan")
		product.is_secured_loan = 1
		product.collateral_type = None
		self.assertRaises(frappe.MandatoryError, product.save)

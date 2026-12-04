# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import flt

from lending.tests.test_utils import make_customer, make_loan_disbursement_entry, master_init
from lending.tests.utils import LendingTestSuite
from lending.vehicle_finance.doctype.loan_vehicle.test_loan_vehicle import (
	APPLICANT,
	assign_vehicles,
	create_dealer,
	create_vehicle,
	issue_delivery_order,
	make_direct_loan,
	make_loan,
	setup_cv_loan_product,
	setup_vehicle_masters,
)
from lending.vehicle_finance.doctype.vehicle_delivery_order.vehicle_delivery_order import (
	get_item_amounts,
	get_order_dealers,
	make_delivery_order,
	subvention_scheme_query,
)
from lending.vehicle_finance.loan_hooks import get_dealer_payout


def create_margin_money_account():
	account = "Margin Money Received - _TC"
	if not frappe.db.exists("Account", account):
		frappe.get_doc(
			{
				"doctype": "Account",
				"account_name": "Margin Money Received",
				"company": "_Test Company",
				"parent_account": "Accounts Receivable - _TC",
				"account_type": "Receivable",
				"root_type": "Asset",
				"report_type": "Balance Sheet",
			}
		).insert()
	frappe.db.set_value("Loan Product", "CV Loan", "margin_money_account", account)
	return account


def receive_margin(account, amount):
	payment = frappe.get_doc(
		{
			"doctype": "Payment Entry",
			"payment_type": "Receive",
			"company": "_Test Company",
			"posting_date": "2026-03-31",
			"party_type": "Customer",
			"party": APPLICANT,
			"paid_from": account,
			"paid_to": "Cash - _TC",
			"paid_amount": amount,
			"received_amount": amount,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
		}
	)
	payment.insert()
	payment.submit()
	return payment


def create_subvention_account():
	account = "Unearned Subvention Income - _TC"
	if not frappe.db.exists("Account", account):
		frappe.get_doc(
			{
				"doctype": "Account",
				"account_name": "Unearned Subvention Income",
				"company": "_Test Company",
				"parent_account": "Current Liabilities - _TC",
				"root_type": "Liability",
				"report_type": "Balance Sheet",
			}
		).insert()
	frappe.db.set_value("Loan Product", "CV Loan", "subvention_account", account)
	return account


def create_scheme(name, **values):
	scheme = frappe.get_doc(
		{"doctype": "Subvention Scheme", "scheme_name": name, "valid_from": "2026-01-01", **values}
	)
	scheme.insert()
	return scheme


def credits_of(voucher):
	return {
		row.account: row
		for row in frappe.get_all(
			"GL Entry",
			filters={"voucher_no": voucher, "is_cancelled": 0, "credit": (">", 0)},
			fields=["account", "party", "credit"],
		)
	}


class TestVehicleDeliveryOrder(LendingTestSuite):
	def setUp(self):
		master_init()
		make_customer(APPLICANT)
		setup_vehicle_masters()
		setup_cv_loan_product()
		frappe.db.set_single_value("Lending Settings", "block_on_rc_owner_name_mismatch", 0)
		self.dealer = create_dealer()

	def test_order_from_the_loan_states_finance_and_margin(self):
		# A new Dost invoiced at ₹10,00,000 lends 85%, so the borrower pays the dealer ₹1,50,000
		loan = make_loan([create_vehicle(dealer=self.dealer)])
		order = issue_delivery_order(loan.name)

		self.assertEqual(order.dealer, self.dealer)
		self.assertEqual(len(order.items), 1)
		row = order.items[0]
		self.assertEqual(
			(flt(row.invoice_value), flt(row.finance_amount), flt(row.margin_money)),
			(1000000, 850000, 150000),
		)
		self.assertEqual(flt(order.total_finance_amount), 850000)

		letter = frappe.get_print("Vehicle Delivery Order", order.name, print_format="Vehicle Delivery Order")
		self.assertIn("Collect the margin money of", letter)

	def test_order_spreads_a_smaller_loan_over_the_vehicles_exactly(self):
		# Two Dosts lend ₹17,00,000 but the loan is ₹9,99,999.99, so each gets ₹4,99,999.995 before rounding
		first, second = create_vehicle(dealer=self.dealer), create_vehicle(dealer=self.dealer)
		loan = make_direct_loan(999999.99)
		assign_vehicles(loan.name, [first, second])

		order = issue_delivery_order(loan.name)
		self.assertEqual(flt(order.total_finance_amount, 2), 999999.99)

	def test_dealer_is_paid_only_against_a_valid_order_and_within_it(self):
		loan = make_loan([create_vehicle(dealer=self.dealer)])
		with self.assertRaisesRegex(frappe.ValidationError, "Issue a Vehicle Delivery Order"):
			make_loan_disbursement_entry(
				loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
			)

		# The order promises ₹6,00,000, less than the ₹8,50,000 the loan allows
		order = make_delivery_order(loan.name)
		order.posting_date = "2026-03-31"
		order.items[0].finance_amount = 600000
		order.insert()
		order.submit()

		make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		with self.assertRaisesRegex(frappe.ValidationError, "would exceed it"):
			make_loan_disbursement_entry(
				loan.name, 300000, disbursement_date="2026-04-02", repayment_start_date="2026-05-05"
			)

		# A disbursement on the order cannot be left without it
		with self.assertRaises(frappe.LinkExistsError):
			frappe.get_doc("Vehicle Delivery Order", order.name).cancel()

	def test_margin_collected_by_the_lender_reaches_the_dealer_once(self):
		margin_account = create_margin_money_account()
		loan = make_loan([create_vehicle(dealer=self.dealer)])
		order = issue_delivery_order(loan.name, margin_collected_by="Lender")
		self.assertIn(
			"Do not collect it again",
			frappe.get_print("Vehicle Delivery Order", order.name, print_format="Vehicle Delivery Order"),
		)

		# The dealer cannot get the borrower's ₹1,50,000 before the borrower pays it
		with self.assertRaisesRegex(frappe.ValidationError, "has paid"):
			make_loan_disbursement_entry(
				loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
			)

		receive_margin(margin_account, 150000)
		first = make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		self.assertEqual(flt(first.margin_money_amount), 150000)
		margin_debit = frappe.db.get_value(
			"GL Entry",
			{"voucher_no": first.name, "account": margin_account, "is_cancelled": 0},
			["debit", "party"],
			as_dict=True,
		)
		self.assertEqual((flt(margin_debit.debit), margin_debit.party), (150000, APPLICANT))
		self.assertEqual(
			frappe.db.get_value(
				"GL Entry",
				{"voucher_no": first.name, "account": "Creditors - _TC", "is_cancelled": 0},
				"party",
			),
			self.dealer,
		)

		second = make_loan_disbursement_entry(
			loan.name, 200000, disbursement_date="2026-04-02", repayment_start_date="2026-05-05"
		)
		self.assertEqual(flt(second.margin_money_amount), 0)

	def test_dealer_subvention_is_kept_from_the_first_payment(self):
		account = create_subvention_account()
		create_scheme("_Test Dealer 1%", subvention_source="Dealer", dealer=self.dealer, rate=1)
		loan = make_loan([create_vehicle(dealer=self.dealer)])

		# The only scheme that fits is picked: 1% of the ₹8,50,000 finance amount
		order = issue_delivery_order(loan.name)
		self.assertEqual((order.subvention_scheme, flt(order.subvention_amount)), ("_Test Dealer 1%", 8500))

		first = make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		credits = credits_of(first.name)
		self.assertEqual(flt(credits[account].credit), 8500)
		bpi = flt(credits["Broken Period Interest - _TC"].credit)
		self.assertEqual(flt(credits["Creditors - _TC"].credit, 2), flt(400000 - bpi - 8500, 2))

		second = make_loan_disbursement_entry(
			loan.name, 200000, disbursement_date="2026-04-02", repayment_start_date="2026-05-05"
		)
		self.assertEqual(flt(second.subvention_amount), 0)

	def test_cleared_scheme_stays_cleared_and_a_small_payment_cannot_carry_the_subvention(self):
		create_subvention_account()
		create_scheme("_Test Dealer 1%", subvention_source="Dealer", dealer=self.dealer, rate=1)

		# The Loan button fills in the scheme; cleared before saving, it is not put back
		loan = make_loan([create_vehicle(dealer=self.dealer)])
		order = make_delivery_order(loan.name)
		self.assertEqual(order.subvention_scheme, "_Test Dealer 1%")
		order.subvention_scheme = None
		order.posting_date = "2026-03-31"
		order.insert()
		self.assertEqual((order.subvention_scheme, flt(order.subvention_amount)), (None, 0))

		# ₹8,500 cannot be kept from a ₹5,000 first payment
		loan = make_loan([create_vehicle(dealer=self.dealer)])
		issue_delivery_order(loan.name)
		with self.assertRaisesRegex(frappe.ValidationError, "Pay the dealer at least the subvention"):
			make_loan_disbursement_entry(
				loan.name, 5000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
			)

	def test_oem_subvention_is_billed_to_the_manufacturer(self):
		account = create_subvention_account()
		oem = "_Test Ashok Leyland Ltd"
		make_customer(oem)
		create_scheme(
			"_Test OEM Dost",
			subvention_source="OEM",
			oem=oem,
			vehicle_make="_Test Ashok Leyland",
			basis="Fixed per Vehicle",
			amount_per_vehicle=10000,
		)
		loan = make_loan([create_vehicle(dealer=self.dealer)])
		order = issue_delivery_order(loan.name)
		self.assertEqual((order.subvention_source, flt(order.subvention_amount)), ("OEM", 10000))

		disbursement = make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		# The dealer is paid in full; the manufacturer gets a draft invoice into unearned income
		self.assertNotIn(account, credits_of(disbursement.name))
		invoice = frappe.get_doc("Sales Invoice", disbursement.subvention_invoice)
		self.assertEqual((invoice.docstatus, invoice.customer), (0, oem))
		self.assertEqual((invoice.items[0].income_account, flt(invoice.items[0].amount)), (account, 10000))

		# Undoing the disbursement takes the unsent invoice with it
		frappe.get_doc("Loan Disbursement", disbursement.name).cancel()
		self.assertFalse(frappe.db.exists("Sales Invoice", invoice.name))

	def test_scheme_of_another_dealer_cannot_apply(self):
		other_dealer = create_dealer("_Test Other Motors")
		create_scheme("_Test Other 1%", subvention_source="Dealer", dealer=other_dealer, rate=1)
		loan = make_loan([create_vehicle(dealer=self.dealer)])

		order = make_delivery_order(loan.name)
		order.posting_date = "2026-03-31"
		order.subvention_scheme = "_Test Other 1%"
		with self.assertRaisesRegex(frappe.ValidationError, "cannot apply to this order"):
			order.insert()

	def test_expired_order_cannot_pay_the_dealer(self):
		loan = make_loan([create_vehicle(dealer=self.dealer)])
		order = issue_delivery_order(loan.name, posting_date="2026-03-01", valid_till="2026-03-15")

		disbursement = frappe.new_doc("Loan Disbursement")
		disbursement.update(
			{
				"against_loan": loan.name,
				"company": "_Test Company",
				"disbursement_date": "2026-04-01",
				"repayment_start_date": "2026-05-05",
				"disbursed_amount": 400000,
				"cost_center": "Main - _TC",
				"delivery_order": order.name,
			}
		)
		with self.assertRaisesRegex(frappe.ValidationError, "expired on"):
			disbursement.insert()

	def test_order_takes_only_this_dealers_vehicles_once(self):
		other_dealer = create_dealer("_Test Other Motors")
		vehicle = create_vehicle(dealer=self.dealer)
		loan = make_loan([vehicle])

		order = frappe.new_doc("Vehicle Delivery Order")
		order.update({"loan": loan.name, "dealer": other_dealer, "posting_date": "2026-03-31"})
		order.append("items", {"vehicle": vehicle.name})
		with self.assertRaisesRegex(frappe.ValidationError, "was sold by"):
			order.insert()

		issue_delivery_order(loan.name)
		order = frappe.new_doc("Vehicle Delivery Order")
		order.update({"loan": loan.name, "dealer": self.dealer, "posting_date": "2026-03-31"})
		order.append("items", {"vehicle": vehicle.name})
		with self.assertRaisesRegex(frappe.ValidationError, "already on Vehicle Delivery Order"):
			order.insert()

	def test_order_form_offers_the_dealers_and_amounts_still_open(self):
		other_dealer = create_dealer("_Test Other Motors")
		own, other = create_vehicle(dealer=self.dealer), create_vehicle(dealer=other_dealer)
		loan = make_loan([own, other])

		self.assertEqual(get_order_dealers(loan.name), sorted([self.dealer, other_dealer]))
		self.assertEqual(
			get_item_amounts(loan.name, own.name), {"invoice_value": 1000000, "finance_amount": 850000}
		)

		order = make_delivery_order(loan.name, dealer=self.dealer)
		order.posting_date = "2026-03-31"
		order.insert()
		order.submit()
		self.assertEqual(get_order_dealers(loan.name), [other_dealer])

	def test_disbursement_form_gets_the_dealer_order_and_amount_left(self):
		loan = make_loan([create_vehicle(dealer=self.dealer)])
		self.assertEqual(
			get_dealer_payout(loan.name, disbursement_date="2026-04-01"),
			{
				"dealers": [self.dealer],
				"sold_by_one_dealer": True,
				"payee": self.dealer,
				"delivery_order": None,
				"remaining": None,
			},
		)

		order = issue_delivery_order(loan.name)
		make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		payout = get_dealer_payout(loan.name, disbursement_date="2026-04-02")
		self.assertEqual(payout["delivery_order"], order.name)
		self.assertEqual(payout["remaining"], flt(order.total_finance_amount) - 400000)

		# An expired order is not offered
		self.assertIsNone(get_dealer_payout(loan.name, disbursement_date="2026-06-01")["delivery_order"])

	def test_scheme_search_offers_only_schemes_that_fit(self):
		other_dealer = create_dealer("_Test Other Motors")
		create_scheme("_Test Own 1%", subvention_source="Dealer", dealer=self.dealer, rate=1)
		create_scheme("_Test Other 1%", subvention_source="Dealer", dealer=other_dealer, rate=1)
		create_scheme(
			"_Test Own Expired", subvention_source="Dealer", dealer=self.dealer, rate=1, valid_upto="2026-02-01"
		)
		create_scheme("_Test Own Disabled", subvention_source="Dealer", dealer=self.dealer, rate=1, disabled=1)
		loan = make_loan([create_vehicle(dealer=self.dealer)])

		filters = {"loan": loan.name, "dealer": self.dealer, "posting_date": "2026-03-31"}
		found = [row[0] for row in subvention_scheme_query("Subvention Scheme", "_Test", "name", 0, 20, filters)]
		self.assertEqual(found, ["_Test Own 1%"])

		filters["dealer"] = ["is", "set"]
		self.assertRaises(
			frappe.ValidationError, subvention_scheme_query, "Subvention Scheme", "", "name", 0, 20, filters
		)

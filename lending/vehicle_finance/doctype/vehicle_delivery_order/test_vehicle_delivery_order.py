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
	make_delivery_order,
)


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

# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import add_days, add_months, flt, get_datetime, getdate, nowdate

from lending.loan_management.doctype.loan_repayment.loan_repayment import calculate_amounts
from lending.loan_management.doctype.loan_write_off.loan_write_off import (
	get_write_off_recovery_details,
	get_write_off_waivers,
)
from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
	process_daily_loan_demands,
)
from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
	process_loan_interest_accrual_for_loans,
)
from lending.tests.test_utils import (
	add_or_update_loan_charges,
	create_account,
	create_demand_offset_order,
	create_loan,
	create_loan_partner,
	create_loan_write_off,
	create_repayment_entry,
	make_loan_disbursement_entry,
	set_loan_accrual_frequency,
)
from lending.tests.utils import LendingTestSuite


class TestLoanRepaymentClosureAndWaivers(LendingTestSuite):
	applicant2 = "_Test Loan Customer"

	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

	def test_write_off_recovery_cancel(self):
		set_loan_accrual_frequency("Monthly")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			2500000,
			"Repay Over Number of Periods",
			24,
			"Customer",
			repayment_start_date="2024-12-01",
			posting_date="2024-12-01",
			rate_of_interest=25,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-12-01", repayment_start_date="2024-12-01"
		)

		create_loan_write_off(loan.name, "2024-12-31", write_off_amount=250000)

		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-12-31", company="_Test Company"
		)

		repayment_entry = create_repayment_entry(
			loan.name, "2024-12-31", 2597256.40, repayment_type="Write Off Recovery"
		).submit()

		loan.load_from_db()

		self.assertEqual(loan.total_principal_paid, 2500000)

		repayment_entry.cancel()
		loan.load_from_db()

		self.assertEqual(loan.total_principal_paid, 0)
		self.assertEqual(loan.status, "Written Off")

	def _run_partner_charge_gl_booked(self, payable_account):
		from lending.loan_management.doctype.loan_disbursement.loan_disbursement import (
			make_sales_invoice_for_charge,
		)

		company = "_Test Company"
		charge_type = "Processing Fee"
		add_or_update_loan_charges("Term Loan Product 4")
		frappe.db.set_value("Company", company, "enable_loan_accounting", 1)

		loan_partner = "Test Loan Partner 1"
		if not frappe.db.exists("Loan Partner", loan_partner):
			create_loan_partner(
				loan_partner,
				loan_partner,
				partner_loan_share_percentage=50,
				effective_date="2024-01-01",
				fldg_fixed_deposit_percentage=10,
				enable_partner_accounting=1,
			)
		partner = frappe.get_doc("Loan Partner", loan_partner)
		partner.enable_partner_accounting = 1
		partner.payable_account = payable_account
		if not any(row.shareable_type == charge_type for row in partner.get("shareables", [])):
			partner.append(
				"shareables",
				{
					"shareable_type": charge_type,
					"sharing_parameter": "Collection Percentage",
					"partner_collection_percentage": 50,
					"company_collection_percentage": 50,
				},
			)
		partner.save()

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			24,
			"Customer",
			loan_partner=loan_partner,
			repayment_start_date="2026-06-05",
			posting_date="2026-05-06",
		)
		loan.submit()
		make_loan_disbursement_entry(loan.name, loan.loan_amount, disbursement_date="2026-05-06")

		si = make_sales_invoice_for_charge(
			loan.name,
			"loan",
			loan.name,
			loan.applicant,
			"2026-05-06",
			company,
			[frappe._dict(charge=charge_type, amount=1000)],
		)

		# On develop make_partner_charge_gl_entries reads loan_partner off the Sales Invoice,
		# which make_sales_invoice_for_charge never sets, so the partner's GL is never booked.
		partner_gl = frappe.db.exists(
			"GL Entry",
			{"voucher_no": si.name, "account": payable_account, "is_cancelled": 0},
		)
		self.assertTrue(
			partner_gl, "the loan partner's payable GL entry must be booked for the charge"
		)

	def test_partner_charge_gl_booked_plain_payable_account(self):
		# A plain (no-type) liability account takes no party.
		create_account(
			"Loan Partner Payable",
			"Loans (Liabilities) - _TC",
			"Liability",
			"",
			"Balance Sheet",
		)
		self._run_partner_charge_gl_booked("Loan Partner Payable - _TC")

	def test_partner_charge_gl_booked_typed_payable_account(self):
		# A Payable-type account needs a party; the fix books it against the loan applicant.
		create_account(
			"Loan Partner Payable Party",
			"Loans (Liabilities) - _TC",
			"Liability",
			"Payable",
			"Balance Sheet",
		)
		self._run_partner_charge_gl_booked("Loan Partner Payable Party - _TC")

	def test_partner_charge_gl_booked_on_taxed_charge(self):
		# The tax loop reads item_wise_tax_details; a taxed charge must book the partner's share
		# of the tax to the payable account, against the loan's applicant for a Payable account.
		company = "_Test Company"
		charge_type = "Processing Fee"
		add_or_update_loan_charges("Term Loan Product 4")
		frappe.db.set_value("Company", company, "enable_loan_accounting", 1)

		create_account(
			"Loan Partner Payable Taxed",
			"Loans (Liabilities) - _TC",
			"Liability",
			"Payable",
			"Balance Sheet",
		)
		payable_account = "Loan Partner Payable Taxed - _TC"
		create_account(
			"Loan Partner Charge Tax",
			"Loans (Liabilities) - _TC",
			"Liability",
			"Tax",
			"Balance Sheet",
		)
		tax_account = "Loan Partner Charge Tax - _TC"

		loan_partner = "Test Loan Partner 1"
		if not frappe.db.exists("Loan Partner", loan_partner):
			create_loan_partner(
				loan_partner,
				loan_partner,
				partner_loan_share_percentage=50,
				effective_date="2024-01-01",
				fldg_fixed_deposit_percentage=10,
				enable_partner_accounting=1,
			)
		partner = frappe.get_doc("Loan Partner", loan_partner)
		partner.enable_partner_accounting = 1
		partner.payable_account = payable_account
		if not any(row.shareable_type == charge_type for row in partner.get("shareables", [])):
			partner.append(
				"shareables",
				{
					"shareable_type": charge_type,
					"sharing_parameter": "Collection Percentage",
					"partner_collection_percentage": 50,
					"company_collection_percentage": 50,
				},
			)
		partner.save()

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			24,
			"Customer",
			loan_partner=loan_partner,
			repayment_start_date="2026-06-05",
			posting_date="2026-05-06",
		)
		loan.submit()
		make_loan_disbursement_entry(loan.name, loan.loan_amount, disbursement_date="2026-05-06")

		income_account = frappe.db.get_value(
			"Loan Charges",
			{"parent": loan.loan_product, "charge_type": charge_type},
			"income_account",
		)

		# make_sales_invoice_for_charge adds no taxes, so build the charge invoice directly with one.
		si = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": loan.applicant,
				"loan": loan.name,
				"against_voucher_type": "Loan",
				"against_voucher": loan.name,
				"posting_date": "2026-05-06",
				"value_date": "2026-05-06",
				"due_date": "2026-05-06",
				"company": company,
				"conversion_rate": 1,
				"ignore_default_payment_terms_template": 1,
				"items": [
					{"item_code": charge_type, "rate": 1000, "qty": 1, "income_account": income_account}
				],
				"taxes": [
					{
						"charge_type": "On Net Total",
						"account_head": tax_account,
						"description": "Charge Tax",
						"rate": 10,
					}
				],
			}
		)
		si.save()
		si.submit()

		# The invoice carries a tax, so item_wise_tax_details is populated and the tax loop runs.
		self.assertTrue(
			si.get("item_wise_tax_details"), "the invoice should carry item-wise tax details"
		)

		# Partner share 50%: income 500 + tax (10% of 1000 = 100) * 50% = 50, both booked to the
		# payable account against the loan's applicant.
		party = frappe.db.get_value("Loan", loan.name, "applicant")
		entries = frappe.get_all(
			"GL Entry",
			{"voucher_no": si.name, "account": payable_account, "is_cancelled": 0},
			["credit", "party"],
		)
		self.assertTrue(entries, "the loan partner's payable GL entry must be booked for the charge")
		self.assertEqual(flt(sum(e.credit for e in entries)), 550.0)
		self.assertTrue(all(e.party == party for e in entries))

	def test_partner_charge_reversed_on_credit_note(self):
		# A credit note (is_return) against a partner charge must reverse the partner's booked share.
		# The `> 0` guards skipped the credit note's negative amounts, so the payable kept the partner's
		# share of a returned charge; the fix books any non-zero share and the payable nets back to zero.
		try:
			from erpnext.accounts.doctype.sales_invoice.mapper import make_sales_return
		except ImportError:  # make_sales_return moved out of sales_invoice.py in the v17 mapper refactor
			from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		company = "_Test Company"
		charge_type = "Processing Fee"
		add_or_update_loan_charges("Term Loan Product 4")
		frappe.db.set_value("Company", company, "enable_loan_accounting", 1)

		create_account(
			"Loan Partner Payable CN", "Loans (Liabilities) - _TC", "Liability", "Payable", "Balance Sheet"
		)
		payable_account = "Loan Partner Payable CN - _TC"
		create_account(
			"Loan Partner Charge Tax CN", "Loans (Liabilities) - _TC", "Liability", "Tax", "Balance Sheet"
		)
		tax_account = "Loan Partner Charge Tax CN - _TC"

		loan_partner = "Test Loan Partner 1"
		if not frappe.db.exists("Loan Partner", loan_partner):
			create_loan_partner(
				loan_partner,
				loan_partner,
				partner_loan_share_percentage=50,
				effective_date="2024-01-01",
				fldg_fixed_deposit_percentage=10,
				enable_partner_accounting=1,
			)
		partner = frappe.get_doc("Loan Partner", loan_partner)
		partner.enable_partner_accounting = 1
		partner.payable_account = payable_account
		if not any(row.shareable_type == charge_type for row in partner.get("shareables", [])):
			partner.append(
				"shareables",
				{
					"shareable_type": charge_type,
					"sharing_parameter": "Collection Percentage",
					"partner_collection_percentage": 50,
					"company_collection_percentage": 50,
				},
			)
		partner.save()

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			24,
			"Customer",
			loan_partner=loan_partner,
			repayment_start_date="2026-06-05",
			posting_date="2026-05-06",
		)
		loan.submit()
		make_loan_disbursement_entry(loan.name, loan.loan_amount, disbursement_date="2026-05-06")

		income_account = frappe.db.get_value(
			"Loan Charges",
			{"parent": loan.loan_product, "charge_type": charge_type},
			"income_account",
		)

		si = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": loan.applicant,
				"loan": loan.name,
				"against_voucher_type": "Loan",
				"against_voucher": loan.name,
				"posting_date": "2026-05-06",
				"value_date": "2026-05-06",
				"due_date": "2026-05-06",
				"company": company,
				"conversion_rate": 1,
				"ignore_default_payment_terms_template": 1,
				"items": [
					{"item_code": charge_type, "rate": 1000, "qty": 1, "income_account": income_account}
				],
				"taxes": [
					{
						"charge_type": "On Net Total",
						"account_head": tax_account,
						"description": "Charge Tax",
						"rate": 10,
					}
				],
			}
		)
		si.save()
		si.submit()

		def partner_payable_net(voucher_nos):
			rows = frappe.get_all(
				"GL Entry",
				filters={"account": payable_account, "voucher_no": ["in", voucher_nos], "is_cancelled": 0},
				fields=["credit", "debit"],
			)
			return flt(sum(r.credit - r.debit for r in rows))

		# the charge booked the partner's share (income 500 + tax 50 = 550 credit to the payable)
		self.assertEqual(partner_payable_net([si.name]), 550.0)

		# the credit note must reverse that share, so across both vouchers the payable nets to zero.
		# make_sales_return carries the loan link (the field is not no_copy), so an ordinary return
		# reaches the partner GL path without the test setting it.
		cn = make_sales_return(si.name)
		cn.insert()
		cn.submit()

		self.assertEqual(
			partner_payable_net([si.name, cn.name]),
			0.0,
			"partner payable did not net to zero after the credit note",
		)

	def test_pre_payment_with_partial_unbooked_interest(self):
		set_loan_accrual_frequency("Daily")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			24,
			"Customer",
			repayment_start_date="2026-06-05",
			posting_date="2026-05-06",
			rate_of_interest=28,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2026-05-06", repayment_start_date="2026-06-05"
		)

		emi_dates = ["2026-06-05", "2026-07-05", "2026-08-05", "2026-09-05"]
		for emi_date in emi_dates:
			accrual_date = add_days(emi_date, -1)
			process_loan_interest_accrual_for_loans(
				loan=loan.name, posting_date=accrual_date, company="_Test Company"
			)
			process_daily_loan_demands(loan=loan.name, posting_date=emi_date)
			create_repayment_entry(loan.name, emi_date, 54889).submit()

		pre_payment_date = "2026-09-21"
		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2026-09-20", company="_Test Company"
		)

		amounts = calculate_amounts(loan.name, pre_payment_date)
		unbooked_interest = amounts.get("unbooked_interest", 0)

		# Test 1: Partial pre-payment (half of unbooked interest)
		partial_amount = flt(unbooked_interest / 2, 2)
		create_repayment_entry(loan.name, pre_payment_date, partial_amount, repayment_type="Pre Payment").submit()

		demand_amount = frappe.db.get_value(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 1, "demand_subtype": "Interest", "demand_date": pre_payment_date},
			"paid_amount",
		)
		self.assertEqual(demand_amount, partial_amount)

		remaining_unbooked = calculate_amounts(loan.name, pre_payment_date)["unbooked_interest"]
		self.assertEqual(flt(remaining_unbooked, 2), flt(unbooked_interest - partial_amount, 2))

		# Test 2: Additional partial pre-payment
		create_repayment_entry(loan.name, pre_payment_date, 1000, repayment_type="Pre Payment").submit()
		remaining_unbooked = calculate_amounts(loan.name, pre_payment_date)["unbooked_interest"]
		self.assertEqual(flt(remaining_unbooked, 2), flt(unbooked_interest - partial_amount - 1000, 2))

		# Test 3: Full pre-payment clearing remaining interest + principal
		amounts_before_full = calculate_amounts(loan.name, pre_payment_date)
		full_pending = flt(
			amounts_before_full.get("unbooked_interest", 0) + amounts_before_full.get("unaccrued_interest", 0),
			2
		)
		second_payment_amount = flt(full_pending + 10000, 2)

		create_repayment_entry(loan.name, pre_payment_date, second_payment_amount, repayment_type="Pre Payment").submit()

		final_unbooked = calculate_amounts(loan.name, pre_payment_date)["unbooked_interest"]
		self.assertGreaterEqual(final_unbooked, 0, "Unbooked interest should not be negative after full pre-payment")

	def test_loan_auto_closure_with_charge_under_limit(self):
		frappe.db.set_value("Loan Product", "Term Loan Product 4", "write_off_amount", 1000)

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			5000,
			"Repay Over Number of Periods",
			1,
			"Customer",
			"2024-07-15",
			"2024-06-25",
			10,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-06-25", repayment_start_date="2024-07-15"
		)
		process_daily_loan_demands(posting_date="2025-01-05", loan=loan.name)

		sales_invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": "_Test Customer 1",
				"company": "_Test Company",
				"loan": loan.name,
				"posting_date": "2024-07-01",
				"value_date": "2024-07-01",
				"posting_time": "00:06:10",
				"set_posting_time": 1,
				"items": [{"item_code": "Processing Fee", "qty": 1, "rate": 50}],
			}
		)
		sales_invoice.submit()

		# Advance Payment skips the charge, so the loan stays open when the charge is over the limit
		frappe.db.set_value(
			"Loan Product",
			"Term Loan Product 4",
			{"write_off_amount": 10, "excess_amount_acceptance_limit": 100},
		)
		advance_payment = create_repayment_entry(
			loan.name, "2024-07-14", 5105, repayment_type="Advance Payment"
		)
		advance_payment.submit()
		self.assertEqual(frappe.db.get_value("Loan", loan.name, "status"), "Disbursed")

		# principal is already paid, so cancelling the charge payment keeps the schedule closed
		charge_payment = create_repayment_entry(loan.name, "2024-07-16", 50)
		charge_payment.submit()
		charge_payment.cancel()
		self.assertEqual(
			frappe.db.get_value("Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1}, "status"),
			"Closed",
		)
		advance_payment.cancel()
		frappe.db.set_value("Loan Product", "Term Loan Product 4", "write_off_amount", 1000)

		repayment_entry = create_repayment_entry(loan.name, "2024-07-15", 5068)
		repayment_entry.submit()

		loan.load_from_db()
		self.assertEqual(loan.status, "Closed")

	def test_closure_payment_demand_cancel(self):
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			22,
			repayment_start_date="2024-04-05",
			posting_date="2024-02-20",
			rate_of_interest=8.5,
			applicant_type="Customer",
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-02-20", repayment_start_date="2024-04-05"
		)

		process_loan_interest_accrual_for_loans(
			posting_date="2024-04-01", loan=loan.name, company="_Test Company"
		)

		repayment_entry = create_repayment_entry(
			loan.name,
			"2024-04-01",
			101945.80,
		)
		repayment_entry.submit()
		repayment_entry.cancel()

		demands = frappe.db.get_all(
			"Loan Demand", {"loan_repayment": repayment_entry.name, "docstatus": 2}, pluck="name"
		)
		self.assertEqual(len(demands), 2)

	def test_closure_pre_payment(self):
		frappe.db.set_value("Loan Product", "Term Loan Product 4", "excess_amount_acceptance_limit", 100)

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			22,
			repayment_start_date="2024-04-05",
			posting_date="2024-02-20",
			rate_of_interest=8.5,
			applicant_type="Customer",
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-02-20", repayment_start_date="2024-04-05"
		)

		process_daily_loan_demands(posting_date="2024-04-05", loan=loan.name)

		create_repayment_entry(
			loan.name,
			"2024-04-05",
			101945.80,
			repayment_type="Pre Payment",
		).submit()

		demand_count = frappe.db.count("Loan Demand", {"loan": loan.name, "docstatus": 1, "demand_type": "EMI"})
		self.assertEqual(demand_count, 3)

	def test_no_unbooked_interest_for_penalty_waivers(self):
		set_loan_accrual_frequency("Daily")

		posting_date = "2024-01-05"
		repayment_start_date = "2024-01-05"

		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
			penalty_charges_rate=45,
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date=posting_date,
			repayment_start_date=repayment_start_date,
		)

		posting_date = "2024-01-10"
		process_daily_loan_demands(posting_date=posting_date, loan=loan.name)
		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-01-20", company="_Test Company"
		)

		amounts = calculate_amounts(against_loan=loan.name, posting_date=posting_date)
		penalty_amount = amounts["penalty_amount"]
		penalty_waiver = create_repayment_entry(
			loan=loan.name,
			value_date=posting_date,
			paid_amount=penalty_amount,
			repayment_type="Penalty Waiver",
		)
		penalty_waiver.submit()
		self.assertEqual(penalty_waiver.unbooked_interest_paid, 0)

	def test_no_unbooked_interest_for_charges_waivers(self):
		posting_date = "2024-01-05"
		repayment_start_date = "2024-01-05"

		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date=posting_date,
			repayment_start_date=repayment_start_date,
		)

		posting_date = "2024-01-10"
		process_daily_loan_demands(posting_date=posting_date, loan=loan.name)
		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-01-20", company="_Test Company"
		)

		sales_invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": self.applicant2,
				"company": "_Test Company",
				"loan": loan.name,
				"posting_date": "2024-01-10",
				"value_date": "2024-01-10",
				"posting_time": "00:06:10",
				"set_posting_time": 1,
				"items": [{"item_code": "Processing Fee", "qty": 1, "rate": 5000}],
			}
		)
		sales_invoice.submit()

		amounts = calculate_amounts(against_loan=loan.name, posting_date=posting_date)

		charges_amount = amounts["total_charges_payable"]
		charges_waiver = create_repayment_entry(
			loan=loan.name,
			value_date=posting_date,
			paid_amount=charges_amount,
			repayment_type="Charges Waiver",
		)

		charges_waiver.submit()
		self.assertEqual(charges_waiver.unbooked_interest_paid, 0)

	def test_multi_draft_payment_closure(self):
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			2500000,
			"Repay Over Number of Periods",
			1,
			repayment_start_date="2025-06-05",
			posting_date="2025-01-26",
			rate_of_interest=19,
			applicant_type="Customer",
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2025-01-27", repayment_start_date="2025-06-05"
		)

		process_loan_interest_accrual_for_loans(
			posting_date="2025-06-04", loan=loan.name, company="_Test Company"
		)

		process_daily_loan_demands(loan=loan.name, posting_date="2025-06-05")

		repayment1 = create_repayment_entry(
			loan.name,
			"2025-06-05",
			paid_amount=1540342.47,
		)

		repayment2 = create_repayment_entry(
			loan.name,
			"2025-06-05",
			paid_amount=1000000,
		)

		repayment1.submit()
		repayment2.submit()

		loan.load_from_db()
		self.assertEqual(loan.status, "Closed")

	def test_prepayment_charge_payment(self):
		set_loan_accrual_frequency("Daily")
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			2000000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2024-08-05",
			posting_date="2024-07-05",
			rate_of_interest=22,
			applicant_type="Customer",
			penalty_charges_rate=12,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-07-05", repayment_start_date="2024-08-05"
		)

		repayment_entry = create_repayment_entry(
			loan.name, "2024-09-05", 500, prepayment_charges=[{"charge": "Processing Fee", "amount": 500}]
		)
		repayment_entry.submit()

		repayment_entry.load_from_db()
		self.assertEqual(repayment_entry.total_charges_paid, 500)
		self.assertEqual(repayment_entry.repayment_details[0].demand_subtype, "Processing Fee")

	def test_due_details_api_closure_with_future_penalty(self):
		frappe.db.set_value("Loan Product", "Term Loan Product 4", "write_off_amount", 0)
		frappe.db.set_value("Loan Product", "Term Loan Product 4", "excess_amount_acceptance_limit", 2)
		set_loan_accrual_frequency("Daily")

		posting_date = "2024-01-05"
		repayment_start_date = "2024-01-05"

		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			10000,
			"Repay Over Number of Periods",
			3,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=12,
			penalty_charges_rate=25,
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date=posting_date,
			repayment_start_date=repayment_start_date,
		)

		process_daily_loan_demands(posting_date="2024-02-05", loan=loan.name)
		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-02-17", company="_Test Company"
		)

		closure_date = "2024-02-20"
		amounts = calculate_amounts(against_loan=loan.name, posting_date=closure_date, payment_type="Loan Closure")
		payable_amount = amounts["payable_amount"]

		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-02-19", company="_Test Company"
		)

		create_repayment_entry(
			loan.name,
			closure_date,
			payable_amount,
		).submit()

		loan.load_from_db()
		self.assertEqual(loan.status, "Closed")

	def test_add_charges_api(self):
		from lending.api import apply_charge

		frappe.db.set_value("Company", "_Test Company", "enable_loan_accounting", 0)

		posting_date = "2024-01-05"
		repayment_start_date = "2024-01-05"

		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			10000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=12,
			penalty_charges_rate=25,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date=posting_date,
			repayment_start_date=repayment_start_date,
		)

		apply_charge(
			loan=loan.name,
			charge_type="Processing Fee",
			based_on="On Outstanding Principal",
			percentage=2,
			charge_applicable_date=posting_date
		)

		payable_charge = calculate_amounts(against_loan=loan.name, posting_date=posting_date)["total_charges_payable"]
		self.assertEqual(payable_charge, 200)

		for based_on, value in (("Invalid", {"amount": 200}), ("Flat", {}), ("On Outstanding Principal", {})):
			with self.assertRaises(frappe.ValidationError):
				apply_charge(loan=loan.name, charge_type="Processing Fee", based_on=based_on, **value)

		frappe.db.set_value("Company", "_Test Company", "enable_loan_accounting", 1)
		apply_charge(loan=loan.name, charge_type="Processing Fee", based_on="Flat", amount=300)

		invoice = frappe.db.get_value("Sales Invoice", {"loan": loan.name, "docstatus": 1})
		self.assertEqual(frappe.db.get_value("Loan Demand", {"sales_invoice": invoice}, "demand_amount"), 300)

		frappe.db.set_value("Company", "_Test Company", "enable_loan_accounting", 0)

	def test_get_bulk_due_details(self):
		# get_bulk_due_details should return the same amounts as the per-loan
		# calculate_amounts. This test mixes every branch of the function in one
		# call: a term loan with demands, a term loan with penalty, a loan with a
		# security deposit, a loan with no demands yet (last_demand_date is None),
		# and a Line of Credit loan.
		from lending.loan_management.doctype.loan_repayment.loan_repayment import get_bulk_due_details

		posting_date = "2024-01-05"
		repayment_start_date = "2024-01-05"
		due_date = "2024-05-05"

		# Term loan with demands and interest accrued.
		term = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			4,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		term.submit()
		make_loan_disbursement_entry(
			term.name, term.loan_amount, disbursement_date=posting_date, repayment_start_date=repayment_start_date
		)
		process_loan_interest_accrual_for_loans(loan=term.name, posting_date=due_date, company="_Test Company")
		process_daily_loan_demands(loan=term.name, posting_date=due_date)

		# Term loan that runs past due so penalty builds up.
		penalty_loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			10000,
			"Repay Over Number of Periods",
			3,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=12,
			penalty_charges_rate=25,
		)
		penalty_loan.submit()
		make_loan_disbursement_entry(
			penalty_loan.name, penalty_loan.loan_amount, disbursement_date=posting_date, repayment_start_date=repayment_start_date
		)
		process_daily_loan_demands(loan=penalty_loan.name, posting_date="2024-03-05")
		process_loan_interest_accrual_for_loans(loan=penalty_loan.name, posting_date="2024-03-10", company="_Test Company")

		# Loan with an available security deposit.
		deposit_loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			5000,
			"Repay Over Number of Periods",
			12,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=12,
		)
		deposit_loan.submit()
		deposit_disbursement = make_loan_disbursement_entry(
			deposit_loan.name, deposit_loan.loan_amount, disbursement_date=posting_date, repayment_start_date=repayment_start_date
		)
		frappe.get_doc(
			{
				"doctype": "Loan Security Deposit",
				"loan": deposit_loan.name,
				"loan_disbursement": deposit_disbursement.name,
				"deposit_amount": 5200,
				"available_amount": 5200,
			}
		).submit()
		process_daily_loan_demands(loan=deposit_loan.name, posting_date=due_date)

		# Loan with no demands raised at all (last_demand_date is None).
		no_demand = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			4,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		no_demand.submit()
		make_loan_disbursement_entry(
			no_demand.name, no_demand.loan_amount, disbursement_date=posting_date, repayment_start_date=repayment_start_date
		)

		# Line of Credit loan with two disbursements.
		loc = create_loan(
			self.applicant2,
			"Term Loan Product 5",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=25,
			limit_applicable_start="2024-01-05",
			limit_applicable_end="2024-12-05",
		)
		loc.submit()
		disb_a = make_loan_disbursement_entry(
			loc.name, 500000, disbursement_date=posting_date, repayment_start_date=repayment_start_date
		)
		disb_b = make_loan_disbursement_entry(
			loc.name, 500000, disbursement_date=posting_date, repayment_start_date=repayment_start_date
		)
		process_loan_interest_accrual_for_loans(loan=loc.name, posting_date=due_date, company="_Test Company")
		process_daily_loan_demands(loan=loc.name, posting_date=due_date)

		loans = [term.name, penalty_loan.name, deposit_loan.name, no_demand.name, loc.name]

		# For every loan, the bulk amounts must equal the per-loan calculate_amounts.
		# due_date is not compared: a loan with no demands reports None in bulk but a
		# date in the single path, so they legitimately differ.
		compare_keys = [
			"pending_principal_amount",
			"payable_principal_amount",
			"interest_amount",
			"penalty_amount",
			"total_charges_payable",
			"unbooked_interest",
			"available_security_deposit",
		]
		bulk = {row["loan"]: row for row in get_bulk_due_details(loans, due_date, consolidated="True")}
		self.assertEqual(set(bulk.keys()), set(loans))
		for loan in loans:
			single = calculate_amounts(against_loan=loan, posting_date=due_date)
			for key in compare_keys:
				self.assertEqual(flt(bulk[loan][key]), flt(single[key]), msg=f"{key} mismatch for {loan}")

		# The penalty and security deposit branches actually produced values.
		self.assertGreater(flt(bulk[penalty_loan.name]["penalty_amount"]), 0)
		self.assertEqual(flt(bulk[deposit_loan.name]["available_security_deposit"]), 5200)

		# Non-consolidated Line of Credit returns one row per disbursement.
		loc_rows = get_bulk_due_details([loc.name], due_date, consolidated=False)
		self.assertEqual({row.get("loan_disbursement") for row in loc_rows}, {disb_a.name, disb_b.name})

	def test_get_last_demand_date_map(self):
		# The bulk last_demand_date map (used by get_bulk_due_details) must return
		# the same value as the per-loan get_last_demand_date for each loan, and be
		# safe on empty input.
		from lending.loan_management.doctype.loan_repayment.utils import (
			get_last_demand_date,
			get_last_demand_date_map,
		)

		posting_date = "2024-01-05"
		repayment_start_date = "2024-01-05"
		due_date = "2024-03-05"

		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			4,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date=posting_date, repayment_start_date=repayment_start_date
		)
		process_daily_loan_demands(loan=loan.name, posting_date=due_date)

		date_map = get_last_demand_date_map([loan.name], due_date)
		self.assertEqual(date_map.get(loan.name), get_last_demand_date(due_date, loan=loan.name))

	def test_normal_repayment_with_validate_normal_repayment(self):
		posting_date = get_datetime("2024-04-18")
		repayment_start_date = get_datetime("2024-05-05")

		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			4,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=10,
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date=posting_date,
			repayment_start_date=repayment_start_date,
		)
		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date=add_months(posting_date, 1), company="_Test Company"
		)
		process_daily_loan_demands(loan=loan.name, posting_date=repayment_start_date)

		frappe.db.set_value("Loan Product", "Term Loan Product 4", "validate_normal_repayment", 1)
		self.addCleanup(
			lambda: frappe.db.set_value("Loan Product", "Term Loan Product 4", "validate_normal_repayment", 0)
		)

		payable_amount = calculate_amounts(loan.name, repayment_start_date)["payable_amount"]

		repayment = create_repayment_entry(
			loan=loan.name, value_date=repayment_start_date, paid_amount=payable_amount
		)
		repayment.submit()

		self.assertEqual(repayment.docstatus, 1)

	def test_partial_settlement_allocates_to_emi_interest(self):
		"""Partial Settlement must allocate to real Interest demand, not leave it unaccounted for."""
		set_loan_accrual_frequency(loan_accrual_frequency="Daily")
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			200000,
			"Repay Over Number of Periods",
			6,
			"Customer",
			"2025-02-15",
			"2025-01-25",
			rate_of_interest=22,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2025-01-25", repayment_start_date="2025-02-15"
		)
		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2025-02-15", company="_Test Company"
		)
		process_daily_loan_demands(posting_date="2025-02-15", loan=loan.name)

		amounts = calculate_amounts(
			against_loan=loan.name, posting_date="2025-02-15", payment_type="Partial Settlement"
		)
		self.assertGreater(amounts["interest_amount"], 0, "test setup must leave EMI Interest demand due")

		repayment = create_repayment_entry(
			loan.name, "2025-02-15", amounts["payable_amount"], repayment_type="Partial Settlement"
		)
		repayment.submit()

		self.assertEqual(flt(repayment.principal_amount_paid, 2), flt(amounts["payable_principal_amount"], 2))
		self.assertEqual(flt(repayment.total_interest_paid, 2), flt(amounts["interest_amount"], 2))

		allocated = sum(d.paid_amount for d in repayment.get("repayment_details"))
		self.assertEqual(flt(allocated, 2), flt(repayment.amount_paid, 2))

	def test_partial_settlement_interest_first_order_does_not_double_pay(self):
		"""With an Interest-before-Principal offset order, the Interest step must not
		also get claimed again by the Principal step's unscoped demand match."""
		set_loan_accrual_frequency(loan_accrual_frequency="Daily")
		create_demand_offset_order(
			"Test Interest First Settlement Order", ["Penalty", "Interest", "Principal", "Charges"]
		)
		frappe.db.set_value(
			"Company",
			"_Test Company",
			"collection_offset_sequence_for_settlement_collection",
			"Test Interest First Settlement Order",
		)

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			200000,
			"Repay Over Number of Periods",
			6,
			"Customer",
			"2025-02-15",
			"2025-01-25",
			rate_of_interest=22,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2025-01-25", repayment_start_date="2025-02-15"
		)
		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2025-02-15", company="_Test Company"
		)
		process_daily_loan_demands(posting_date="2025-02-15", loan=loan.name)

		amounts = calculate_amounts(
			against_loan=loan.name, posting_date="2025-02-15", payment_type="Partial Settlement"
		)
		self.assertGreater(amounts["interest_amount"], 0, "test setup must leave EMI Interest demand due")

		repayment = create_repayment_entry(
			loan.name, "2025-02-15", amounts["payable_amount"], repayment_type="Partial Settlement"
		)
		repayment.submit()

		self.assertEqual(flt(repayment.total_interest_paid, 2), flt(amounts["interest_amount"], 2))
		self.assertEqual(flt(repayment.principal_amount_paid, 2), flt(amounts["payable_principal_amount"], 2))

		allocated = sum(d.paid_amount for d in repayment.get("repayment_details"))
		self.assertEqual(flt(allocated, 2), flt(repayment.amount_paid, 2))



def make_bank_account(gl_account):
	frappe.get_doc({"doctype": "Bank", "bank_name": "_Test Loan Bank"}).insert(ignore_if_duplicate=True)
	bank_account = frappe.get_doc(
		{
			"doctype": "Bank Account",
			"account_name": "_Test Loan Repayment Account",
			"bank": "_Test Loan Bank",
			"account": gl_account,
			"company": "_Test Company",
			"is_company_account": 1,
		}
	).insert(ignore_if_duplicate=True)

	return bank_account.name


def make_bank_transaction(bank_account, deposit=0, withdrawal=0, date=None, party_type=None, party=None):
	return frappe.get_doc(
		{
			"doctype": "Bank Transaction",
			"bank_account": bank_account,
			"company": "_Test Company",
			"date": date or nowdate(),
			"deposit": deposit,
			"withdrawal": withdrawal,
			"currency": "INR",
			"party_type": party_type,
			"party": party,
		}
	).submit()


class TestDisbursedLoanFullSettlement(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			2000000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2024-08-05",
			posting_date="2024-07-05",
			rate_of_interest=22,
			applicant_type="Customer",
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-07-05", repayment_start_date="2024-08-05"
		)
		cls.loan = loan.name

	def test_full_settlement(self):
		loan = frappe.get_doc("Loan", self.loan)

		process_daily_loan_demands(posting_date="2024-09-05", loan=loan.name)
		repayment_entry = create_repayment_entry(
			loan.name, "2024-08-05", 1000000, repayment_type="Full Settlement"
		)
		repayment_entry.submit()

		loan.load_from_db()
		self.assertEqual(loan.status, "Settled")

		repayment_entry.cancel()

		loan.load_from_db()
		self.assertEqual(loan.status, "Disbursed")

		create_repayment_entry(
			loan.name, "2024-08-05", 200000, repayment_type="Partial Settlement"
		).submit()

		create_repayment_entry(
			loan.name, "2024-08-05", 1000000, repayment_type="Full Settlement"
		).submit()

		loan.load_from_db()
		self.assertEqual(loan.status, "Settled")

	def test_full_settlement_creates_waiver_and_write_off(self):
		loan = frappe.get_doc("Loan", self.loan)

		process_daily_loan_demands(posting_date="2024-09-05", loan=loan.name)

		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-09-05", company="_Test Company"
		)

		repayment_entry_1 = create_repayment_entry(
			loan.name, "2024-09-05 17:24:18", 374378.00, repayment_type="Normal Repayment"
		)
		repayment_entry_1.submit()
		repayment_entry_1.cancel()

		repayment_entry_2 = create_repayment_entry(
			loan.name, "2024-09-05 17:24:18", 1000000, repayment_type="Full Settlement"
		)
		repayment_entry_2.submit()

		loan.load_from_db()
		self.assertEqual(loan.status, "Settled")

		loan_repayment = frappe.db.get_value(
			"Loan Repayment",
			{"repayment_type": "Interest Waiver", "against_loan": loan.name, "docstatus": 1},
			"name",
		)
		self.assertTrue(loan_repayment, "Interest waiver entry not created")

		loan_writer_off = frappe.db.get_value(
			"Loan Write Off",
			{"loan": loan.name, "docstatus": 1},
			"name",
		)
		self.assertTrue(loan_writer_off, "Loan write off entry not created")

		# Backdated payment reposts the settlement; the new write-off GL must be dated today
		frappe.db.set_value("Loan Write Off", loan_writer_off, "posting_date", "2024-09-05")
		original_gl_entries = frappe.get_all(
			"GL Entry", {"voucher_type": "Loan Write Off", "voucher_no": loan_writer_off}, pluck="name"
		)

		create_repayment_entry(loan.name, "2024-09-01", 100000).submit()

		reposted_gl_dates = frappe.get_all(
			"GL Entry",
			{
				"voucher_type": "Loan Write Off",
				"voucher_no": loan_writer_off,
				"is_cancelled": 0,
				"name": ("not in", original_gl_entries),
			},
			pluck="posting_date",
		)
		self.assertTrue(reposted_gl_dates, "Repost should book the write-off GL again")
		self.assertEqual(set(reposted_gl_dates), {getdate()})

	def test_full_settlement_waivers_and_write_off(self):
		loan = frappe.get_doc("Loan", self.loan)

		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-08-04", company="_Test Company"
		)

		process_daily_loan_demands(posting_date="2024-08-05", loan=loan.name)

		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-09-04", company="_Test Company"
		)

		process_daily_loan_demands(posting_date="2024-09-05", loan=loan.name)

		repayment_entry = create_repayment_entry(
			loan.name, "2024-09-05", 1000000, repayment_type="Full Settlement"
		)
		repayment_entry.submit()

		loan.load_from_db()
		self.assertEqual(loan.status, "Settled")

		demands = frappe.db.get_all(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 1},
			["outstanding_amount"],
		)
		for demand in demands:
			self.assertEqual(demand.outstanding_amount, 0)


class TestWriteOffRecoveryWithCharges(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

		set_loan_accrual_frequency("Monthly")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			2,
			"Customer",
			repayment_start_date="2024-12-01",
			posting_date="2024-12-01",
			rate_of_interest=25,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-12-01", repayment_start_date="2024-12-01"
		)

		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-12-31", company="_Test Company"
		)
		cls.loan = loan.name

	def test_write_off_recovery_with_charges(self):
		"""Charge raised after write-off stays as an ordinary outstanding invoice, paid off along with principal and interest."""
		loan = frappe.get_doc("Loan", self.loan)

		create_loan_write_off(loan.name, "2024-12-31", write_off_amount=10000)

		# Charge raised after write-off is never part of the write-off
		# waiver, so it stays as an ordinary outstanding sales invoice.
		sales_invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": "_Test Customer 1",
				"company": "_Test Company",
				"loan": loan.name,
				"posting_date": "2024-12-31",
				"value_date": "2024-12-31",
				"items": [{"item_code": "Processing Fee", "qty": 1, "rate": 750}],
			}
		)
		sales_invoice.submit()

		charge_amount = 750
		waivers = get_write_off_waivers(loan.name, "2024-12-31")
		recovery = get_write_off_recovery_details(loan.name, "2024-12-31")
		amounts = calculate_amounts(against_loan=loan.name, posting_date="2024-12-31", payment_type="Write Off Recovery")
		pay_amount = (
			flt(amounts.get("pending_principal_amount"))
			+ flt(waivers.get("Interest Waiver")) - flt(recovery.get("total_interest"))
			+ flt(waivers.get("Penalty Waiver")) - flt(recovery.get("total_penalty"))
			+ flt(waivers.get("Charges Waiver")) - flt(recovery.get("total_charges"))
			+ flt(amounts.get("total_charges_payable"))
		)

		repayment_entry = create_repayment_entry(loan.name, "2024-12-31", pay_amount, repayment_type="Write Off Recovery")
		repayment_entry.submit()

		self.assertEqual(repayment_entry.total_charges_paid, charge_amount)

		payment_account_debit = frappe.get_all(
			"GL Entry",
			filters={
				"voucher_type": "Loan Repayment",
				"voucher_no": repayment_entry.name,
				"account": repayment_entry.payment_account,
				"is_cancelled": 0,
			},
			pluck="debit",
		)
		self.assertEqual(flt(sum(payment_account_debit), 2), flt(repayment_entry.amount_paid, 2))

	def test_write_off_recovery_with_waived_charges(self):
		"""Charge raised before write-off is waived automatically, paid back with no invoice or repayment_details row."""
		loan = frappe.get_doc("Loan", self.loan)

		sales_invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"customer": "_Test Customer 1",
				"company": "_Test Company",
				"loan": loan.name,
				"posting_date": "2024-12-31",
				"value_date": "2024-12-31",
				"items": [{"item_code": "Processing Fee", "qty": 1, "rate": 750}],
			}
		)
		sales_invoice.submit()

		create_loan_write_off(loan.name, "2024-12-31", write_off_amount=10000)

		charge_amount = 750
		waivers = get_write_off_waivers(loan.name, "2024-12-31")
		recovery = get_write_off_recovery_details(loan.name, "2024-12-31")
		amounts = calculate_amounts(against_loan=loan.name, posting_date="2024-12-31", payment_type="Write Off Recovery")
		pay_amount = (
			flt(amounts.get("pending_principal_amount"))
			+ flt(waivers.get("Interest Waiver")) - flt(recovery.get("total_interest"))
			+ flt(waivers.get("Penalty Waiver")) - flt(recovery.get("total_penalty"))
			+ flt(waivers.get("Charges Waiver")) - flt(recovery.get("total_charges"))
		)

		repayment_entry = create_repayment_entry(loan.name, "2024-12-31", pay_amount, repayment_type="Write Off Recovery")
		repayment_entry.submit()

		self.assertEqual(repayment_entry.total_charges_paid, charge_amount)
		self.assertFalse(
			any(d.demand_type == "Charges" for d in repayment_entry.repayment_details)
		)

		payment_account_debit = frappe.get_all(
			"GL Entry",
			filters={
				"voucher_type": "Loan Repayment",
				"voucher_no": repayment_entry.name,
				"account": repayment_entry.payment_account,
				"is_cancelled": 0,
			},
			pluck="debit",
		)
		self.assertEqual(flt(sum(payment_account_debit), 2), flt(repayment_entry.amount_paid, 2))


class TestFullSettlementBackdating(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			6,
			repayment_start_date="2025-08-05",
			posting_date="2025-07-05",
			rate_of_interest=10,
			applicant_type="Customer",
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2025-07-05", repayment_start_date="2025-08-05"
		)

		process_daily_loan_demands(posting_date="2025-09-05", loan=loan.name)
		cls.loan = loan.name

	def test_full_settlement_cannot_be_backdated(self):
		loan = frappe.get_doc("Loan", self.loan)

		create_repayment_entry(
			loan.name, "2025-09-10", 34314.00, repayment_type="Normal Repayment"
		).submit()

		with self.assertRaises(frappe.ValidationError):
			create_repayment_entry(
				loan.name, "2025-09-06", 100000, repayment_type="Full Settlement"
			)

	def test_no_repayment_after_full_settlement_except_waivers(self):
		loan = frappe.get_doc("Loan", self.loan)

		create_repayment_entry(
			loan.name, "2025-09-05", 100000, repayment_type="Full Settlement"
		).submit()

		with self.assertRaises(frappe.ValidationError):
			create_repayment_entry(
				loan.name, "2025-09-06", 5000, repayment_type="Normal Repayment"
			)

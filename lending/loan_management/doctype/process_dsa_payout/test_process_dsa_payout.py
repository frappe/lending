# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import flt

from lending.install import add_dsa_defaults, add_sourcing_channels
from lending.loan_management.doctype.process_dsa_payout.process_dsa_payout import (
	get_commission_rows,
)
from lending.tests.test_utils import (
	create_loan,
	make_customer,
	make_loan_disbursement_entry,
	master_init,
)
from lending.tests.utils import LendingTestSuite

DSA = "_Test Sharma Loan Agency"
PRODUCT = "Term Loan Product 4"


def make_dsa_loan(applicant, amount, disbursement_date="2026-04-01"):
	make_customer(applicant)
	loan = create_loan(
		applicant,
		PRODUCT,
		amount,
		"Repay Over Number of Periods",
		12,
		repayment_start_date="2026-05-05",
		posting_date=disbursement_date,
		applicant_type="Customer",
	)
	loan.sourcing_channel = "DSA"
	loan.dsa = DSA
	loan.submit()
	make_loan_disbursement_entry(
		loan.name, amount, disbursement_date=disbursement_date, repayment_start_date="2026-05-05"
	)
	return loan.name


def run_payout(from_date="2026-04-01", to_date="2026-04-30"):
	payout = frappe.new_doc("Process DSA Payout")
	payout.update({"company": "_Test Company", "from_date": from_date, "to_date": to_date})
	payout.get_loans()
	return payout


class TestProcessDSAPayout(LendingTestSuite):
	def setUp(self):
		master_init()
		add_dsa_defaults()
		add_sourcing_channels()
		if not frappe.db.exists("Supplier", DSA):
			frappe.get_doc({"doctype": "Supplier", "supplier_name": DSA, "supplier_group": "DSA"}).insert()
		frappe.get_doc(
			{
				"doctype": "DSA Payout Rule",
				"dsa": DSA,
				"valid_from": "2026-01-01",
				"rate": 1,
				"minimum_payout": 1000,
				"maximum_payout": 5000,
				"clawback_months": 6,
			}
		).insert()

	def test_commission_is_billed_once_per_loan(self):
		# 1% of ₹6,00,000 is ₹6,000, capped at ₹5,000; 1% of ₹50,000 is ₹500, raised to ₹1,000
		large = make_dsa_loan("_Test DSA Borrower 1", 600000)
		small = make_dsa_loan("_Test DSA Borrower 2", 50000)

		payout = run_payout()
		commission = {row.loan: flt(row.commission) for row in payout.items}
		self.assertEqual(commission, {large: 5000, small: 1000})
		payout.insert()
		payout.submit()

		invoice = frappe.get_doc("Purchase Invoice", payout.items[0].purchase_invoice)
		self.assertEqual((invoice.docstatus, invoice.supplier, flt(invoice.total)), (0, DSA, 6000))

		# The next run finds nothing more to pay on those loans
		self.assertEqual(run_payout().items, [])

	def test_loan_without_a_rule_is_named_not_silently_skipped(self):
		other_dsa = "_Test Unruled Agency"
		frappe.get_doc({"doctype": "Supplier", "supplier_name": other_dsa, "supplier_group": "DSA"}).insert()
		loan = make_dsa_loan("_Test DSA Borrower 5", 200000)
		frappe.db.set_value("Loan", loan, "dsa", other_dsa)

		rows, without_rule = get_commission_rows("_Test Company", "2026-04-01", "2026-04-30")
		self.assertNotIn(loan, [row["loan"] for row in rows])
		self.assertEqual(without_rule, [loan])

	def test_loan_closed_early_is_clawed_back_with_a_debit_note(self):
		loan = make_dsa_loan("_Test DSA Borrower 3", 600000)
		payout = run_payout()
		payout.insert()
		payout.submit()

		# Closed two months after it was disbursed, inside the six-month clawback window
		frappe.db.set_value("Loan", loan, {"status": "Closed", "closure_date": "2026-06-01"})
		clawback = run_payout("2026-06-01", "2026-06-30")
		self.assertEqual(
			[(row.loan, flt(row.commission), row.is_clawback) for row in clawback.items], [(loan, -5000, 1)]
		)
		clawback.insert()
		clawback.submit()
		debit_note = frappe.get_doc("Purchase Invoice", clawback.items[0].purchase_invoice)
		self.assertEqual((debit_note.is_return, flt(debit_note.total)), (1, -5000))

		# Cancelling the clawback run removes its unsent debit note
		clawback.cancel()
		self.assertFalse(frappe.db.exists("Purchase Invoice", debit_note.name))

	def test_loan_closed_after_the_window_keeps_its_commission(self):
		loan = make_dsa_loan("_Test DSA Borrower 4", 600000)
		payout = run_payout()
		payout.insert()
		payout.submit()

		frappe.db.set_value("Loan", loan, {"status": "Closed", "closure_date": "2026-12-15"})
		self.assertEqual(run_payout("2026-12-01", "2026-12-31").items, [])

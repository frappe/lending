# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.utils import add_days, nowdate

from lending.tests.collection_utils import (
	create_disbursed_loan,
	queued_emails,
	turn_on_notification,
)
from lending.tests.utils import LendingTestSuite


class TestLoanCheque(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		cls.loan, _disbursement = create_disbursed_loan()

	def make_cheque(self, **overrides):
		values = {
			"doctype": "Loan Cheque",
			"loan": self.loan.name,
			"cheque_type": "Post-Dated",
			"cheque_no": "000123",
			"cheque_date": add_days(nowdate(), -1),
			"amount": 5000,
			"drawn_on_bank": "Test Bank",
			"account_number": "1234567890",
		}
		values.update(overrides)
		return frappe.get_doc(values).insert()

	def test_post_dated_cheque_needs_date_and_amount(self):
		with self.assertRaises(frappe.ValidationError):
			self.make_cheque(cheque_date=None)

		security = self.make_cheque(cheque_type="Security", cheque_date=None, amount=0)
		self.assertEqual(security.status, "Held")

	def test_same_cheque_cannot_be_recorded_twice(self):
		self.make_cheque()
		with self.assertRaises(frappe.ValidationError):
			self.make_cheque()

	def test_cleared_cheque_posts_a_repayment(self):
		cheque = self.make_cheque()
		cheque.deposit()
		cheque.mark_cleared()

		self.assertEqual(cheque.status, "Cleared")
		self.assertEqual(frappe.db.get_value("Loan Repayment", cheque.loan_repayment, ["amount_paid", "docstatus", "reference_number"]), (5000, 1, "000123"))

	def test_cheque_cannot_be_deposited_before_its_date(self):
		cheque = self.make_cheque(cheque_date=add_days(nowdate(), 5))
		with self.assertRaises(frappe.ValidationError):
			cheque.deposit()

	def test_security_cheque_gets_amount_on_deposit_and_can_bounce(self):
		cheque = self.make_cheque(cheque_type="Security", cheque_date=None, amount=0)
		cheque.deposit(amount=7000, cheque_date=nowdate())
		self.assertEqual(cheque.amount, 7000)

		cheque.mark_bounced()
		self.assertEqual(cheque.status, "Bounced")

		# a bounced cheque can be deposited again, but a cleared one can not move
		cheque.deposit()
		cheque.mark_cleared()
		with self.assertRaises(frappe.ValidationError):
			cheque.return_to_customer()

	def test_bounced_cheque_takes_only_a_cheque_bounce_reason(self):
		cheque_reason = make_bounce_reason("Cheque", "TC01")
		debit_reason = make_bounce_reason("TestRail", "TC01")

		cheque = self.make_cheque(cheque_no="000124")
		cheque.deposit()
		with self.assertRaises(frappe.ValidationError):
			cheque.mark_bounced(bounce_reason=debit_reason)

		cheque.reload()
		cheque.mark_bounced(bounce_reason=cheque_reason)
		self.assertEqual((cheque.status, cheque.bounce_reason), ("Bounced", cheque_reason))

	def test_bounced_cheque_is_emailed_to_the_borrower(self):
		turn_on_notification(self, "Loan Cheque Bounced", self.loan.applicant)
		reason = make_bounce_reason("Cheque", "TC02")

		cheque = self.make_cheque(cheque_no="000125")
		cheque.deposit()
		cheque.mark_bounced(bounce_reason=reason)

		self.assertEqual(cheque.applicant_email, "borrower@example.com")
		[message] = queued_emails("Loan Cheque", cheque.name)
		self.assertIn("000125", message)
		self.assertIn("has bounced", message)
		self.assertIn("Reason given by the bank: Funds Insufficient", message)


def make_bounce_reason(rail: str, code: str) -> str:
	name = f"{rail}-{code}"
	if not frappe.db.exists("Bounce Reason", name):
		frappe.get_doc(
			{"doctype": "Bounce Reason", "rail": rail, "reason_code": code, "reason_name": "Funds Insufficient"}
		).insert()

	return name

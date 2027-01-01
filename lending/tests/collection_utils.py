from unittest.mock import patch

import requests

import frappe
from frappe.utils import add_days, nowdate

from lending.loan_integrations.adapters import register
from lending.loan_integrations.collection import CollectionAdapter
from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
	process_daily_loan_demands,
)
from lending.tests.test_utils import create_loan, make_loan_disbursement_entry

TEST_RAIL = "TestRail"


def patch_side_effects(test):
	"""The jobs commit, which would keep test data, and an Error Log is written outside the test
	transaction. No test may reach a real provider."""
	for patcher in (
		patch.object(frappe.db, "commit"),
		patch.object(frappe, "log_error"),
		patch.object(requests.Session, "send", side_effect=AssertionError("A test called a real provider")),
	):
		patcher.start()
		test.addCleanup(patcher.stop)


class FakeCollectAdapter(CollectionAdapter):
	"""Stands in for a provider. Tests set `responses` to what each call should answer."""

	key = "fake_collect"
	settings_doctype = "Lending Settings"

	responses: dict = {}
	calls: list = []

	def record(self, name, context):
		FakeCollectAdapter.calls.append((name, context))
		answer = FakeCollectAdapter.responses.get(name)

		if isinstance(answer, Exception):
			raise answer

		return answer

	def create_mandate(self, context):
		return self.record("create_mandate", context)

	def cancel_mandate(self, context):
		return self.record("cancel_mandate", context)

	def create_debit(self, context):
		return self.record("create_debit", context)

	def cancel_debit(self, context):
		return self.record("cancel_debit", context)

	def get_mandate(self, provider_mandate_id):
		return self.record("get_mandate", {"id": provider_mandate_id})

	def get_debit(self, provider_txn_id):
		return self.record("get_debit", {"id": provider_txn_id})

	def get_settlement(self, provider_settlement_id):
		return self.record("get_settlement", {"id": provider_settlement_id})


def install_fake_adapter(responses=None):
	FakeCollectAdapter.responses = responses or {}
	FakeCollectAdapter.calls = []
	# The daily job takes every active mandate on the site. Leave only those a test makes.
	frappe.db.set_value("Loan Mandate", {"status": "Active"}, "status", "Expired", update_modified=False)
	allow_test_rail()
	register(FakeCollectAdapter)
	frappe.db.set_single_value("Lending Settings", "collection_provider", FakeCollectAdapter.key)


def allow_test_rail():
	"""A country app may turn Mandate Type into a list of its own rails."""
	field = frappe.get_meta("Loan Mandate").get_field("mandate_type")

	if field.options and TEST_RAIL not in field.options:
		field.options += f"\n{TEST_RAIL}"


def create_disbursed_loan(days_back=70, first_emi_days_back=40):
	"""A disbursed term loan whose first EMI is already a demand."""
	posting_date = add_days(nowdate(), -days_back)
	repayment_start_date = add_days(nowdate(), -first_emi_days_back)

	loan = create_loan(
		"_Test Customer 1",
		"Term Loan Product 1",
		500000,
		"Repay Over Number of Periods",
		12,
		repayment_start_date=repayment_start_date,
		posting_date=posting_date,
		rate_of_interest=12,
		applicant_type="Customer",
	)
	loan.submit()

	disbursement = make_loan_disbursement_entry(
		loan.name, loan.loan_amount, disbursement_date=posting_date, repayment_start_date=repayment_start_date
	)
	process_daily_loan_demands(posting_date=repayment_start_date, loan=loan.name)

	return loan, disbursement


def make_mandate(loan, **overrides):
	values = {
		"doctype": "Loan Mandate",
		"loan": loan,
		"mandate_type": "NACH",
		"frequency": "Adhoc",
		"maximum_amount": 100000,
		"first_collection_date": nowdate(),
		"final_collection_date": add_days(nowdate(), 365),
		"account_holder_name": "Test Customer",
		"customer_email": "test.customer@example.com",
		"customer_mobile": "9999999999",
		"bank_name": "HDFC Bank",
		"bank_code": "HDFC0000001",
		"account_number": "1234567890",
	}
	values.update(overrides)

	return frappe.get_doc(values).insert(ignore_permissions=True)


def turn_on_notification(test, name, applicant):
	"""Standard notifications ship off. Turned on without a save, which would export the file."""
	from frappe.email.doctype.notification.notification import clear_notification_cache

	frappe.db.set_value("Notification", name, "enabled", 1)
	frappe.db.set_value("Customer", applicant, "email_id", "borrower@example.com")
	clear_notification_cache()
	test.addCleanup(clear_notification_cache)


def queued_emails(doctype, name):
	"""The text of each queued mail. The stored mail is MIME, with its parts encoded."""
	from email import message_from_string

	messages = frappe.get_all(
		"Email Queue", filters={"reference_doctype": doctype, "reference_name": name}, pluck="message"
	)
	return [
		"\n".join(
			part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8")
			for part in message_from_string(message).walk()
			if part.get_content_maintype() == "text"
		)
		for message in messages
	]

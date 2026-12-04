# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Stand-ins for the tax ID, KYC, bank and eSign providers, registered only in developer mode.

They check OTPs the way a provider would and answer from the borrower's own records, so a demo
runs the whole portal journey without credentials. Formats of a country's IDs are the real
adapters' to check.
"""

import re

import frappe
from frappe.utils import add_years, getdate

from lending.loan_integrations.base import IntegrationError
from lending.loan_integrations.verification import (
	BankVerificationAdapter,
	ESignAdapter,
	KycAdapter,
	TaxIdAdapter,
)

OTP = "123456"
# The page the sample KYC sends the borrower to, standing in for the KYC provider's.
CONSENT_ROUTE = "/borrower-portal/kyc-consent"
CONSENT_KEY = "portal-apply-sample-kyc"
# The page the sample eSign sends the borrower to, standing in for the eSign provider's.
SIGN_ROUTE = "/borrower-portal/esign-consent"
SIGN_KEY = "portal-apply-sample-esign"


def reference(prefix: str) -> str:
	return f"{prefix}-{frappe.generate_hash(length=10).upper()}"


def check_otp(context):
	if context.get("otp") != OTP:
		raise IntegrationError("The OTP is wrong or has expired")


class SampleTaxIdAdapter(TaxIdAdapter):
	key = "Sample Tax ID Verification"

	def verify_tax_id(self, context):
		tax_id = (context.get("tax_id") or "").upper()
		if not re.fullmatch(r"[A-Z0-9]{4,20}", tax_id):
			raise IntegrationError("This is not a valid tax ID")

		return {"verified": True, "name_on_record": (context.get("name") or "").upper(), "reference": reference("TAXID")}


class SampleKycAdapter(KycAdapter):
	key = "Sample KYC"

	def start(self, context):
		request_id = reference("KYC")
		frappe.cache.set_value(
			f"{CONSENT_KEY}:{request_id}",
			{"name": context.get("name"), "tax_id": context.get("tax_id")},
			expires_in_sec=3600,
		)

		return {"request_id": request_id, "redirect_url": f"{CONSENT_ROUTE}?request={request_id}"}

	def fetch(self, context):
		request = frappe.cache.get_value(f"{CONSENT_KEY}:{context.get('request_id')}")
		if not request:
			raise IntegrationError("This KYC request has expired. Please start again")
		if not request.get("consented"):
			return {"status": "Pending"}

		return {
			"status": "Verified",
			"reference": context.get("request_id"),
			"name": request.get("name"),
			"date_of_birth": str(add_years(getdate(), -35)),
			"address": "12 Sample Street, Sample City 10001",
			"tax_id": request.get("tax_id"),
		}


def give_consent(request_id: str):
	key = f"{CONSENT_KEY}:{request_id}"
	request = frappe.cache.get_value(key)
	if not request:
		raise IntegrationError("This KYC request has expired. Please start again")

	frappe.cache.set_value(key, {**request, "consented": True}, expires_in_sec=3600)


class SampleBankVerificationAdapter(BankVerificationAdapter):
	key = "Sample Bank Account Verification"

	def verify(self, context):
		if not re.fullmatch(r"[A-Z0-9]{3,15}", (context.get("branch_code") or "").upper()):
			raise IntegrationError("This is not a valid branch code")
		if not re.fullmatch(r"[0-9]{4,34}", context.get("account_number") or ""):
			raise IntegrationError("An account number has 4 to 34 digits")

		return {
			"verified": True,
			"name_at_bank": context.get("name"),
			"bank_name": "Sample Bank",
			"reference": reference("PENNY"),
		}


class SampleESignAdapter(ESignAdapter):
	key = "Sample eSign"

	def start(self, context):
		request_id = reference("ESIGN")
		frappe.cache.set_value(f"{SIGN_KEY}:{request_id}", {"signed": False}, expires_in_sec=3600)

		return {"request_id": request_id, "redirect_url": f"{SIGN_ROUTE}?request={request_id}"}

	def fetch(self, context):
		request = frappe.cache.get_value(f"{SIGN_KEY}:{context.get('request_id')}")
		if not request:
			return {"status": "Rejected"}
		if not request.get("signed"):
			return {"status": "Pending"}

		return {"status": "Signed", "reference": context.get("request_id")}


def sign(request_id: str, otp: str):
	key = f"{SIGN_KEY}:{request_id}"
	if not frappe.cache.get_value(key):
		raise IntegrationError("This signing request has expired. Please start again")
	check_otp({"otp": otp})

	frappe.cache.set_value(key, {"signed": True}, expires_in_sec=3600)

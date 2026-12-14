# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from lending.loan_integrations import log
from lending.loan_integrations.adapters import adapter_keys, get_adapter, get_adapter_class
from lending.loan_integrations.base import BaseAdapter, IntegrationError, Refused

SETTINGS = "Loan Origination Settings"

TAX_ID = "Tax ID Verification"
KYC = "KYC"
BANK = "Bank Account Verification"
ESIGN = "eSign"

ADAPTER_FIELDS = {
	TAX_ID: "tax_id_verification_adapter",
	KYC: "kyc_adapter",
	BANK: "bank_verification_adapter",
	ESIGN: "esign_adapter",
}

# What the portal calls the borrower's ID, the KYC and the bank's branch code. An adapter for one
# country overrides these with its own names through `labels`.
DEFAULT_LABELS = {
	"tax_id": "Tax ID",
	"tax_id_placeholder": "",
	"tax_id_source": "the tax records",
	"kyc_provider": "our KYC partner",
	"kyc_documents": "your identity documents",
	"branch_code": "Branch Code",
	"branch_code_placeholder": "",
}


class TaxIdAdapter(BaseAdapter):
	provider_type = TAX_ID
	labels: dict = {}

	def verify_tax_id(self, context: dict) -> dict:
		"""`tax_id` and `name`. Returns `verified`, `name_on_record` and `reference`."""
		raise NotImplementedError


class KycAdapter(BaseAdapter):
	"""A KYC the borrower completes on the provider's own page."""

	provider_type = KYC
	labels: dict = {}

	def start(self, context: dict) -> dict:
		"""`name`, `mobile`, the verified `tax_id` and `return_url`. Returns `request_id` and the
		`redirect_url` to send the borrower to."""
		raise NotImplementedError

	def fetch(self, context: dict) -> dict:
		"""`request_id`. Returns `status` (Pending, Verified or Rejected), `reference`, `name`,
		`date_of_birth`, `address` and the `tax_id` the KYC found, which must match the verified one."""
		raise NotImplementedError


class BankVerificationAdapter(BaseAdapter):
	provider_type = BANK
	labels: dict = {}

	def verify(self, context: dict) -> dict:
		"""`account_number`, `branch_code` and `name`. Returns `verified`, `name_at_bank`, `bank_name` and `reference`."""
		raise NotImplementedError


class ESignAdapter(BaseAdapter):
	"""An eSign on the provider's own page: the borrower proves who they are there, never on ours."""

	provider_type = ESIGN
	labels: dict = {}

	def start(self, context: dict) -> dict:
		"""`file_url` of the PDF, `reference`, the `signer`'s name, mobile and email, and `return_url`.
		Returns `request_id` and the `redirect_url` to send the borrower to."""
		raise NotImplementedError

	def fetch(self, context: dict) -> dict:
		"""`request_id`. Returns `status` (Pending, Signed or Rejected) and `reference`."""
		raise NotImplementedError

	def download(self, context: dict) -> bytes | None:
		"""`request_id`. Returns the signed PDF, or None to keep the letter as it was."""
		return None


def adapter_key(provider_type: str) -> str | None:
	return frappe.db.get_single_value(SETTINGS, ADAPTER_FIELDS[provider_type])


def adapter(provider_type: str):
	key = adapter_key(provider_type)
	if not key:
		frappe.throw(_("{0} is not set up yet. Please contact us.").format(_(provider_type)))

	return get_adapter(key)


def portal_labels() -> dict:
	labels = dict(DEFAULT_LABELS)
	registered = set(adapter_keys())
	for provider_type in ADAPTER_FIELDS:
		key = adapter_key(provider_type)
		if key in registered:
			labels.update(get_adapter_class(key).labels)

	return {name: _(value) if value else "" for name, value in labels.items()}


def call(provider_type: str, operation: str, context: dict, doc) -> dict:
	provider = adapter(provider_type)
	request = log.start(
		service=provider.key,
		operation=operation,
		context=context,
		reference_doctype=doc.doctype,
		reference_docname=doc.name,
		url=provider.target_url(),
	)

	try:
		output = getattr(provider, operation)(context)
	except IntegrationError as e:
		log.fail(request, e)
		raise Refused(str(e)) from e

	log.succeed(request, output)
	return output

# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate, now_datetime

from lending.loan_integrations import collection
from lending.loan_integrations.api import run_integration
from lending.loan_management.mandate_collection import (
	get_collection_provider,
	validate_loan_can_be_debited,
	validate_not_changed,
)

# A mandate in one of these will not come back to life. A late or repeated message from the
# provider must not undo a cancel or a rejection that was already recorded.
TERMINAL_STATUSES = ("Rejected", "Failed", "Cancelled", "Revoked", "Expired")
FORWARD_ORDER = {"Draft": 0, "Pending Authorisation": 1, "Pending Registration": 2, "Active": 3}

PROVIDER_FIELDS = (
	"provider_mandate_id",
	"umrn",
	"authentication_url",
	"reject_code",
	"reject_reason",
	"first_collection_date",
)

# What the customer approved and the bank registered.
REQUEST_FIELDS = (
	"loan",
	"mandate_type",
	"frequency",
	"maximum_amount",
	"collection_amount",
	"first_collection_date",
	"final_collection_date",
	"account_holder_name",
	"bank_code",
	"account_number",
	"account_type",
	"vpa",
)
RESULT_FIELDS = ("status", "provider", "crn", "provider_mandate_id", "umrn")

CRN_PATTERN = re.compile(r"^[A-Za-z0-9]{1,20}$")


class LoanMandate(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		account_holder_name: DF.Data
		account_number: DF.Data
		account_type: DF.Literal["savings", "current"]
		applicant: DF.DynamicLink | None
		applicant_type: DF.Data | None
		authentication_url: DF.SmallText | None
		bank_code: DF.Data
		bank_name: DF.Data | None
		collection_amount: DF.Currency
		company: DF.Link | None
		crn: DF.Data | None
		customer_email: DF.Data
		customer_mobile: DF.Data | None
		final_collection_date: DF.Date
		first_collection_date: DF.Date
		frequency: DF.Literal["Adhoc", "Monthly"]
		last_synced_on: DF.Datetime | None
		loan: DF.Link
		mandate_type: DF.Data
		maximum_amount: DF.Currency
		provider: DF.Data | None
		provider_mandate_id: DF.Data | None
		registered_on: DF.Datetime | None
		reject_code: DF.Data | None
		reject_reason: DF.SmallText | None
		status: DF.Literal[
			"Draft",
			"Pending Authorisation",
			"Pending Registration",
			"Active",
			"Rejected",
			"Failed",
			"Cancelled",
			"Revoked",
			"Expired",
		]
		umrn: DF.Data | None
		vpa: DF.Data | None
	# end: auto-generated types

	def before_insert(self):
		self.crn = f"LM{frappe.generate_hash(length=12).upper()}"

	def validate(self):
		if self.flags.from_provider:
			return

		if not self.is_new():
			validate_not_changed(self, RESULT_FIELDS)

		if self.status != "Draft":
			if self.is_new():
				frappe.throw(_("A new mandate must be a Draft."))

			validate_not_changed(self, REQUEST_FIELDS)
			return

		self.validate_loan()
		self.validate_terms()
		self.validate_bank_details()

	def validate_loan(self):
		validate_loan_can_be_debited(self.loan)
		loan = frappe.db.get_value("Loan", self.loan, ["company", "applicant_type", "applicant"], as_dict=True)

		self.company = loan.company
		self.applicant_type = loan.applicant_type
		self.applicant = loan.applicant

	def validate_terms(self):
		if flt(self.maximum_amount) <= 0:
			frappe.throw(_("Maximum Amount must be more than zero."))

		if self.frequency == "Monthly" and flt(self.collection_amount) <= 0:
			frappe.throw(_("Collection Amount is needed for a Monthly mandate."))

		if self.frequency == "Monthly" and flt(self.collection_amount) > flt(self.maximum_amount):
			frappe.throw(_("Collection Amount cannot be more than Maximum Amount."))

		if getdate(self.final_collection_date) <= getdate(self.first_collection_date):
			frappe.throw(_("Final Collection Date must be after First Collection Date."))

		if self.crn and not CRN_PATTERN.match(self.crn):
			frappe.throw(_("Our Reference must be 1 to 20 letters or digits."))

	def validate_bank_details(self):
		# Bank code and account number formats differ by country. The app that supplies the
		# provider checks them in its own validate hook.
		self.bank_code = (self.bank_code or "").strip().upper()
		self.account_number = (self.account_number or "").strip()

	def can_move_to(self, status: str) -> bool:
		if status == self.status:
			return True

		if self.status in TERMINAL_STATUSES:
			return False

		if status in TERMINAL_STATUSES:
			return True

		return FORWARD_ORDER.get(status, -1) > FORWARD_ORDER.get(self.status, -1)

	def apply_provider_update(self, update: dict):
		"""Take over what the provider said. Safe to call again with the same or an older message."""
		frappe.db.get_value(self.doctype, self.name, "modified", for_update=True)
		self.reload()

		status = update.get("status")

		if status and self.can_move_to(status):
			self.status = status
		elif status == "Active" and self.status == "Cancelled":
			# Cancelled here before the bank knew it, and the customer still approved it.
			frappe.log_error(
				title=f"Mandate {self.name} went live at the bank after it was cancelled",
				reference_doctype=self.doctype,
				reference_name=self.name,
			)

		for fieldname in PROVIDER_FIELDS:
			if update.get(fieldname):
				self.set(fieldname, update[fieldname])

		if self.status == "Active" and not self.registered_on:
			self.registered_on = now_datetime()

		self.last_synced_on = now_datetime()
		self.flags.from_provider = True
		self.save(ignore_permissions=True)

	@frappe.whitelist()
	def send_to_provider(self):
		frappe.has_permission(self.doctype, "write", self, throw=True)

		self.reload()

		if self.status != "Draft":
			frappe.throw(_("Only a Draft mandate can be sent. This one is {0}.").format(self.status))

		provider = get_collection_provider(required=True)
		self.db_set("provider", provider)

		result = run_integration(provider, self.provider_context(collection.CREATE_MANDATE), self, collection.CREATE_MANDATE)

		if result["status"] != "Completed":
			collection.throw_keeping_log(_("The provider did not take the mandate: {0}").format(result.get("error")))

		self.reload()
		return self.as_dict()

	@frappe.whitelist()
	def cancel_with_provider(self):
		frappe.has_permission(self.doctype, "write", self, throw=True)

		if self.status in TERMINAL_STATUSES:
			frappe.throw(_("This mandate is already {0}.").format(self.status))

		if not self.provider_mandate_id:
			self.apply_provider_update({"status": "Cancelled"})
			return self.as_dict()

		if frappe.db.exists(
			"Mandate Presentation",
			{"loan_mandate": self.name, "status": ["in", ["Draft", "Sent"]]},
		):
			frappe.throw(_("A debit is still open on this mandate. Wait for its result or cancel it first."))

		result = run_integration(self.provider, self.provider_context(collection.CANCEL_MANDATE), self, collection.CANCEL_MANDATE)

		if result["status"] != "Completed":
			collection.throw_keeping_log(_("The provider did not cancel the mandate: {0}").format(result.get("error")))

		self.reload()
		return self.as_dict()

	@frappe.whitelist()
	def refresh_from_provider(self):
		frappe.has_permission(self.doctype, "write", self, throw=True)

		if not (self.provider and self.provider_mandate_id):
			frappe.throw(_("This mandate has not been sent to a provider yet."))

		result = collection.read_from_provider(
			self.provider, self, collection.GET_MANDATE, self.provider_mandate_id
		)
		self.apply_provider_update(result["update"])
		return self.as_dict()

	def provider_context(self, operation: str) -> dict:
		return {
			"operation": operation,
			"reference_doctype": self.doctype,
			"reference_name": self.name,
			"crn": self.crn,
			"mandate_type": self.mandate_type,
			"frequency": self.frequency,
			"maximum_amount": flt(self.maximum_amount),
			"collection_amount": flt(self.collection_amount),
			"first_collection_date": str(getdate(self.first_collection_date)),
			"final_collection_date": str(getdate(self.final_collection_date)),
			"account_holder_name": self.account_holder_name,
			"customer_email": self.customer_email,
			"customer_mobile": self.customer_mobile,
			"bank_name": self.bank_name,
			"bank_code": self.bank_code,
			"account_number": self.account_number,
			"account_type": self.account_type,
			"vpa": self.vpa,
			"provider_mandate_id": self.provider_mandate_id,
			"umrn": self.umrn,
		}

# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.model.document import Document

from lending.loan_origination.doctype.loan_lead.loan_lead import (
	OTP_MEDIUM_FIELD_MAP,
	TELEPHONY_APP,
)

fields_that_can_have_unique_constraints = ["mobile_no", "email_id"]


class LoanOriginationSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		bank_verification_adapter: DF.Literal[None]
		bureau_consent_text: DF.SmallText | None
		bureau_consent_version: DF.Data | None
		credit_bureau_adapter: DF.Literal[None]
		employee_loans: DF.Check
		esign_adapter: DF.Literal[None]
		kyc_adapter: DF.Literal[None]
		otp_for_email: DF.Check
		otp_for_sms: DF.Check
		otp_verification_mandatory: DF.Check
		tax_id_verification_adapter: DF.Literal[None]
		unique_customer: DF.Check
	# end: auto-generated types

	def validate(self):
		self.validate_otp_mediums()
		self.validate_credit_bureau_adapter()

	def validate_credit_bureau_adapter(self):
		# Only when changed: an uninstalled app's adapter must not block saving the other fields.
		if not self.credit_bureau_adapter or not self.has_value_changed("credit_bureau_adapter"):
			return

		# Imported here: a module level import closes a loop through the registry.
		from lending.loan_integrations.adapters import adapter_keys
		from lending.loan_integrations.bureau import PROVIDER_TYPE

		choices = adapter_keys(PROVIDER_TYPE)

		if self.credit_bureau_adapter not in choices:
			frappe.throw(
				_("{0} is not a registered credit bureau adapter. Registered adapters: {1}.").format(
					self.credit_bureau_adapter, ", ".join(choices) or _("none")
				)
			)

	def validate_otp_mediums(self):
		# Only mediums switched on by this save, so the document stays saveable later.
		enabled = [
			fields
			for fields in OTP_MEDIUM_FIELD_MAP.values()
			if self.get(fields["enable_field"]) and self.has_value_changed(fields["enable_field"])
		]
		if not enabled:
			return

		if TELEPHONY_APP not in frappe.get_installed_apps():
			frappe.throw(
				_("Please install the Telephony app to send OTPs, or turn OTP via Email and OTP via SMS off.")
			)

		otp_settings = frappe.get_cached_doc("TP OTP Settings")
		for fields in enabled:
			if not otp_settings.get(fields["telephony_field"]):
				frappe.throw(
					_("Please enable {0} in TP OTP Settings to use {1}.").format(
						_(fields["telephony_label"]),
						_(self.meta.get_label(fields["enable_field"])),
					)
				)

	def before_save(self):
		if self.unique_customer:
			add_unique_constraints()
		else:
			remove_unique_constraints()


def add_unique_constraints():
	fields_with_unique_constraints = get_fields_with_unique_constraints()

	# for field in fields_with_unique_constraints
	for field in set(fields_that_can_have_unique_constraints).difference(
		set(fields_with_unique_constraints)
	):
		try:
			frappe.db.add_unique("Customer", field)

		except Exception:
			# remove any added constraints
			remove_unique_constraints()


def remove_unique_constraints():
	fields_with_unique_constraints = get_fields_with_unique_constraints()
	for field in fields_with_unique_constraints:
		frappe.db.sql_ddl(f"""alter table tabCustomer drop index unique_{field}""")


def get_fields_with_unique_constraints():
	statistics = frappe.qb.Table("statistics", schema="information_schema")
	fields_with_unique_constraints = (
		frappe.qb.from_(statistics)
		.select(statistics.column_name)
		.where(statistics.table_name == "tabCustomer")
		.where(statistics.column_name.isin(fields_that_can_have_unique_constraints))
		.where(statistics.non_unique == 0)
		.run()
	)
	fields_with_unique_constraints = [i[0] for i in fields_with_unique_constraints]

	return fields_with_unique_constraints

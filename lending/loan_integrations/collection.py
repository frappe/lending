# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from lending.loan_integrations.base import BaseAdapter

PROVIDER_TYPE = "Mandate Collection"

CREATE_MANDATE = "Create Mandate"
CANCEL_MANDATE = "Cancel Mandate"
CREATE_DEBIT = "Create Debit"
CANCEL_DEBIT = "Cancel Debit"

OPERATIONS = (CREATE_MANDATE, CANCEL_MANDATE, CREATE_DEBIT, CANCEL_DEBIT)


def throw_keeping_log(message: str):
	"""A throw rolls back the Integration Request of the failed call. That row is the only record
	of the failure, and when the provider did answer it is also what stops a second debit."""
	frappe.db.commit()  # nosemgrep
	frappe.throw(message)


class CollectionAdapter(BaseAdapter):
	"""Base for a provider that registers bank mandates (NACH, UPI Autopay) and debits them.

	A provider only talks to its API. Each handler returns a plain dict:
	{"external_id": ..., "update": {...}} where update holds the fields to apply on the document,
	in the vocabulary of Loan Mandate or Mandate Presentation. This base then applies it, so the
	rules about states live in lending and not in every provider.
	"""

	provider_type = PROVIDER_TYPE

	def pull(self, context: dict) -> dict:
		operation = context.get("operation")
		handlers = {
			CREATE_MANDATE: self.create_mandate,
			CANCEL_MANDATE: self.cancel_mandate,
			CREATE_DEBIT: self.create_debit,
			CANCEL_DEBIT: self.cancel_debit,
		}

		if operation not in handlers:
			frappe.throw(_("{0} cannot do {1}.").format(self.key, operation))

		return {"operation": operation, "result": handlers[operation](context)}

	def parse(self, response: dict) -> dict:
		result = response["result"]

		return {
			"operation": response["operation"],
			"external_id": result.get("external_id"),
			"update": result.get("update") or {},
		}

	def persist(self, request, parsed: dict, context: dict) -> dict:
		doc = frappe.get_doc(context["reference_doctype"], context["reference_name"])
		doc.apply_provider_update(parsed["update"])

		return {"status": doc.status}

	def create_mandate(self, context: dict) -> dict:
		raise NotImplementedError

	def cancel_mandate(self, context: dict) -> dict:
		raise NotImplementedError

	def create_debit(self, context: dict) -> dict:
		raise NotImplementedError

	def cancel_debit(self, context: dict) -> dict:
		raise NotImplementedError

	def get_mandate(self, provider_mandate_id: str) -> dict:
		"""Read the current state. Returns {"update": {...}} like the handlers above."""
		raise NotImplementedError

	def get_debit(self, provider_txn_id: str) -> dict:
		raise NotImplementedError

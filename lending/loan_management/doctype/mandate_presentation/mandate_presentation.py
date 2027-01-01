# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, get_datetime, getdate, now_datetime, today

from lending.loan_integrations import collection, log
from lending.loan_integrations.api import run_integration
from lending.loan_management.bounce import raise_bounce_charge
from lending.loan_management.collections import get_applicant_email
from lending.loan_management.doctype.bounce_reason.bounce_reason import get_bounce_reason
from lending.loan_management.mandate_collection import (
	get_collectible_amount,
	get_collection_provider,
	get_debit_date,
	get_last_result,
	get_monthly_debit,
	get_unfinished_debit,
	get_unraised_instalments,
	validate_loan_can_be_debited,
	validate_not_changed,
)

FINAL_STATUSES = ("Collected", "Failed", "Not Sent", "Cancelled")

PROVIDER_FIELDS = (
	"provider_plan_id",
	"provider_txn_id",
	"utr",
	"failure_code",
	"failure_reason",
	"due_date",
	"customer_notified_on",
	"notice_error",
)

REQUEST_FIELDS = ("loan_mandate", "amount", "due_date")
RESULT_FIELDS = (
	"status",
	"crn",
	"provider_plan_id",
	"provider_txn_id",
	"utr",
	"collected_on",
	"loan_repayment",
	"bounce_charge_invoice",
)

# With a demand not raised yet, a collected amount waits this long for the demand job before it is
# posted as it is.
DEMAND_GRACE_DAYS = 3


class MandatePresentation(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		amount: DF.Currency
		applicant_email: DF.Data | None
		attempt_no: DF.Int
		bounce_charge_invoice: DF.Link | None
		bounce_reason: DF.Link | None
		collected_on: DF.Datetime | None
		collection_settlement: DF.Link | None
		company: DF.Link | None
		crn: DF.Data | None
		customer_notified_on: DF.Datetime | None
		due_date: DF.Date
		failure_code: DF.Data | None
		failure_reason: DF.SmallText | None
		last_synced_on: DF.Datetime | None
		loan: DF.Link | None
		loan_mandate: DF.Link
		loan_repayment: DF.Link | None
		mandate_type: DF.Data | None
		notice_error: DF.SmallText | None
		posting_error: DF.SmallText | None
		provider_plan_id: DF.Data | None
		provider_txn_id: DF.Data | None
		representation_of: DF.Link | None
		status: DF.Literal["Draft", "Sent", "Collected", "Failed", "Not Sent", "Cancelled"]
		utr: DF.Data | None
	# end: auto-generated types

	def onload(self):
		self.set_onload("open_request", self.get_open_request())

	def before_insert(self):
		self.crn = f"MP{frappe.generate_hash(length=12).upper()}"

	def validate(self):
		if self.flags.from_provider:
			return

		if not self.is_new():
			validate_not_changed(self, RESULT_FIELDS)

		if self.status != "Draft" or self.get_open_request():
			if self.is_new():
				frappe.throw(_("A new debit must be a Draft."))

			validate_not_changed(self, REQUEST_FIELDS)
			return

		self.validate_request()

	def on_trash(self):
		if self.status != "Draft" or self.get_open_request():
			frappe.throw(_("Only a debit that was never sent to the provider can be deleted."))

	def get_open_request(self) -> str | None:
		"""The request of a Draft that the provider took, or may have taken without us knowing."""
		if self.status != "Draft" or self.is_new():
			return None

		return frappe.db.exists(
			"Integration Request",
			{
				"reference_doctype": self.doctype,
				"reference_docname": self.name,
				"request_description": collection.CREATE_DEBIT,
				"status": ["!=", log.FAILED],
			},
		)

	def validate_request(self):
		validate_loan_can_be_debited(self.loan)
		mandate = frappe.db.get_value(
			"Loan Mandate",
			self.loan_mandate,
			["status", "maximum_amount", "frequency", "collection_amount", "first_collection_date", "final_collection_date"],
			as_dict=True,
		)

		if mandate.status != "Active":
			frappe.throw(_("Loan Mandate {0} is {1}. Only an Active mandate can be debited.").format(self.loan_mandate, mandate.status))

		limit = mandate.collection_amount if mandate.frequency == "Monthly" else mandate.maximum_amount

		if flt(self.amount) <= 0 or flt(self.amount) > flt(limit):
			frappe.throw(_("Amount must be more than zero and not more than {0}.").format(flt(limit)))

		if getdate(self.due_date) < getdate(mandate.first_collection_date):
			frappe.throw(_("Debit Date cannot be before the First Collection Date of the mandate."))

		if getdate(self.due_date) > getdate(mandate.final_collection_date):
			frappe.throw(_("Debit Date is after the Final Collection Date of the mandate."))

		if mandate.frequency == "Monthly" and (taken := get_monthly_debit(self.loan_mandate, self.due_date)):
			frappe.throw(_("A Monthly mandate can be debited once a month, and {0} is collected.").format(taken))

		if self.is_new():
			self.validate_no_unfinished_debit()

	def validate_no_unfinished_debit(self):
		# A second debit, even on another mandate, would collect the same dues twice. The loan is
		# locked so two requests made at once cannot both pass.
		frappe.db.get_value("Loan", self.loan, "name", for_update=True)

		if unfinished := get_unfinished_debit(self.loan, for_update=True):
			frappe.throw(unfinished)

	def apply_provider_update(self, update: dict):
		"""Take over what the provider said. Safe to call again with the same or an older message."""
		# Row lock: a webhook and the daily job may both report the same result at once.
		frappe.db.get_value(self.doctype, self.name, "modified", for_update=True)
		self.reload()

		status = update.get("status")

		if not status and self.status == "Draft" and update.get("provider_txn_id"):
			# Our call got no clear answer, but the provider's own event shows it took the debit.
			status = "Sent"

		if status == "Collected" and self.status in FINAL_STATUSES and not self.collected_on:
			# The bank took the money on a debit already closed here. A person posts it, and until
			# then no other debit is made on the loan.
			self.collected_on = update.get("collected_on") or now_datetime()
			frappe.log_error(
				title=f"Debit {self.name} was collected after it was marked {self.status}",
				message=frappe.as_json(update),
				reference_doctype=self.doctype,
				reference_name=self.name,
			)

		if status == "Failed" and self.status == "Collected":
			frappe.log_error(
				title=f"Debit {self.name} was returned after it was collected",
				message=frappe.as_json(update),
				reference_doctype=self.doctype,
				reference_name=self.name,
			)

		if status and self.status not in FINAL_STATUSES:
			if status != self.status:
				# The debit result notifications send to this.
				applicant = frappe.db.get_value("Loan", self.loan, ["applicant_type", "applicant"]) or (None, None)
				self.applicant_email = get_applicant_email(*applicant)
			self.status = status

		for fieldname in PROVIDER_FIELDS:
			if update.get(fieldname):
				self.set(fieldname, update[fieldname])

		if self.status == "Collected" and not self.collected_on:
			self.collected_on = update.get("collected_on") or now_datetime()

		if self.failure_code and not self.bounce_reason:
			self.bounce_reason = get_bounce_reason(self.mandate_type, self.failure_code)

		self.last_synced_on = now_datetime()
		self.flags.from_provider = True
		self.save(ignore_permissions=True)

		if self.status == "Collected":
			self.post_repayment()

		if self.status == "Failed" and not self.collected_on:
			self.handle_bounce()

	def post_repayment(self):
		"""Book the collected money through the normal repayment path, once.

		A failure here must not undo the fact that the bank paid us, so the reason is kept on the
		row and the daily job tries again.
		"""
		# A locking read sees the latest row, so the daily job and a webhook cannot both post it.
		if frappe.db.get_value(self.doctype, self.name, "loan_repayment", for_update=True):
			return

		reference = self.utr or self.provider_txn_id or self.name

		if existing := self.find_repayment():
			if existing.docstatus == 0:
				self.db_set("posting_error", _("Submit or delete the draft repayment {0}.").format(existing.name))
			else:
				self.db_set({"loan_repayment": existing.name, "posting_error": None})
			return

		if self.status != "Collected":
			return

		value_date = getdate(self.collected_on)

		# Posted before every instalment it covers is raised, the rest would go to principal and the
		# instalment would be asked for again.
		demands_missing = not self.demand_exists(value_date) or get_unraised_instalments(self.loan, value_date)
		if demands_missing and getdate(today()) < add_days(value_date, DEMAND_GRACE_DAYS):
			self.db_set("posting_error", _("Waiting for the loan demand to be raised."))
			return

		savepoint = "mandate_presentation_repayment"
		frappe.db.savepoint(savepoint)

		try:
			repayment = frappe.get_doc(
				{
					"doctype": "Loan Repayment",
					"against_loan": self.loan,
					"company": self.company,
					"posting_date": get_datetime(self.collected_on),
					"value_date": get_datetime(self.collected_on),
					"amount_paid": self.amount,
					"repayment_type": "Normal Repayment",
					"reference_number": reference,
					"reference_date": value_date,
					"mode_of_payment": frappe.db.get_single_value("Lending Settings", "collection_mode_of_payment"),
				}
			)
			repayment.insert(ignore_permissions=True)
			repayment.submit()
		except Exception as e:
			frappe.db.rollback(save_point=savepoint)
			self.db_set("posting_error", str(e)[:500])
			frappe.log_error(
				title=f"Could not post the collected repayment for {self.name}",
				message=frappe.get_traceback(),
				reference_doctype=self.doctype,
				reference_name=self.name,
			)
			return

		frappe.db.release_savepoint(savepoint)
		self.db_set({"loan_repayment": repayment.name, "posting_error": None})

	def find_repayment(self) -> dict | None:
		"""The repayment of this debit, which no other debit of the loan has."""
		references = [reference for reference in (self.utr, self.provider_txn_id, self.name) if reference]
		repayment = frappe.qb.DocType("Loan Repayment")
		other = frappe.qb.DocType("Mandate Presentation")

		rows = (
			frappe.qb.from_(repayment)
			.left_join(other)
			.on(
				(other.loan == repayment.against_loan)
				& (other.loan_repayment == repayment.name)
				& (other.name != self.name)
			)
			.select(repayment.name, repayment.docstatus)
			.where(
				(repayment.against_loan == self.loan)
				& repayment.reference_number.isin(references)
				& (repayment.docstatus < 2)
				& other.name.isnull()
			)
			.orderby(repayment.docstatus, order=frappe.qb.desc)
			.limit(1)
		).run(as_dict=True)

		return rows[0] if rows else None

	def demand_exists(self, value_date) -> bool:
		return bool(
			frappe.db.exists(
				"Loan Demand",
				{
					"loan": self.loan,
					"docstatus": 1,
					"outstanding_amount": [">", 0],
					"demand_date": ["<", add_days(value_date, 1)],
				},
			)
		)

	def handle_bounce(self):
		"""A failed debit may carry a charge. Presenting again is left to the daily job or a person."""
		from lending.loan_management.mandate_collection import get_setting

		if not cint(get_setting("levy_bounce_charge_automatically", 0)) or self.bounce_charge_invoice:
			return

		if not (self.bounce_reason and frappe.db.get_value("Bounce Reason", self.bounce_reason, "levy_charge")):
			return

		savepoint = "mandate_presentation_bounce_charge"
		frappe.db.savepoint(savepoint)

		try:
			self.levy_bounce_charge()
		except Exception:
			frappe.db.rollback(save_point=savepoint)
			frappe.log_error(
				title=f"Could not levy the bounce charge for {self.name}",
				message=frappe.get_traceback(),
				reference_doctype=self.doctype,
				reference_name=self.name,
			)
			return

		frappe.db.release_savepoint(savepoint)

	@frappe.whitelist()
	def levy_bounce_charge(self):
		"""Raise the bounce charge as a Sales Invoice on the loan, which raises a Charges demand."""
		frappe.has_permission(self.doctype, "write", self, throw=True)

		if self.status != "Failed":
			frappe.throw(_("A bounce charge applies only to a failed debit."))

		if self.bounce_reason and not frappe.db.get_value("Bounce Reason", self.bounce_reason, "levy_charge"):
			frappe.throw(_("Bounce Reason {0} does not allow a charge.").format(self.bounce_reason))

		# A locking read sees the latest row, so a second click cannot raise a second invoice.
		raised = frappe.db.get_value(self.doctype, self.name, "bounce_charge_invoice", for_update=True)
		if raised:
			frappe.throw(_("Bounce charge is already raised in {0}.").format(raised))

		invoice = raise_bounce_charge(self.loan, self.amount, _("Bounce charge for failed debit {0}").format(self.name))

		self.db_set("bounce_charge_invoice", invoice)
		return invoice

	@frappe.whitelist()
	def present_again(self):
		"""Present a failed debit again, if the bank's return code and our limits allow it."""
		from lending.loan_management.mandate_collection import next_attempt

		frappe.has_permission(self.doctype, "write", self, throw=True)
		self.reload()

		if self.status != "Failed":
			frappe.throw(_("Only a failed debit can be presented again."))

		if newer := frappe.db.exists(
			"Mandate Presentation",
			{"loan_mandate": self.loan_mandate, "status": ["in", ["Collected", "Failed"]], "creation": [">", self.creation]},
		):
			frappe.throw(_("{0} is a newer debit on this mandate. Only the last one can be presented again.").format(newer))

		attempt = next_attempt(self.loan_mandate, today(), manual=True)
		if attempt.get("blocked"):
			frappe.throw(attempt["blocked"])

		debit_date = get_debit_date(today())
		amount = min(flt(self.amount), get_collectible_amount(self.loan, debit_date))
		if amount <= 0:
			frappe.throw(_("Nothing is due on loan {0} now.").format(self.loan))

		again = frappe.get_doc(
			{
				"doctype": "Mandate Presentation",
				"loan_mandate": self.loan_mandate,
				"amount": amount,
				"due_date": debit_date,
				"representation_of": attempt["representation_of"],
				"attempt_no": attempt["attempt_no"],
			}
		).insert(ignore_permissions=True)
		again.send_to_provider()
		return again.name

	@frappe.whitelist()
	def send_to_provider(self):
		frappe.has_permission(self.doctype, "write", self, throw=True)

		# A second click waits for the lock, then finds the request of the first. The commit ends this
		# transaction's snapshot, which would otherwise keep showing the old rows after the lock.
		frappe.db.commit()  # nosemgrep
		status = frappe.db.get_value(self.doctype, self.name, "status", for_update=True)
		if status != "Draft":
			frappe.throw(_("Only a Draft debit can be sent. This one is {0}.").format(status))

		# The loan may have closed, or the mandate ended, since this was saved.
		self.reload()
		self.validate_request()

		provider = self.get_provider()
		context = self.provider_context(collection.CREATE_DEBIT)
		result = run_integration(provider, context, self, collection.CREATE_DEBIT, commit_request=True)

		if result["status"] != "Completed":
			collection.throw_keeping_log(_("The provider did not take the debit: {0}").format(result.get("error")))

		self.reload()
		return self.as_dict()

	def close_unsent(self, status: str):
		"""Close a Draft, unless the provider may have taken it. That one stays open, so no other
		debit replaces it, until the provider's event comes or a person marks it as not taken."""
		if self.get_open_request():
			frappe.throw(
				_(
					"The provider may have taken debit {0}. Check with the provider, and use Not Taken by Provider if it did not."
				).format(self.name)
			)

		self.apply_provider_update({"status": status})

	@frappe.whitelist()
	def mark_not_taken(self):
		"""A person found that the provider does not have this debit, so it can be sent or closed."""
		frappe.has_permission(self.doctype, "write", self, throw=True)

		# Waits for a call still running, which may end in Sent.
		self.status = frappe.db.get_value(self.doctype, self.name, "status", for_update=True)
		request = self.get_open_request()
		if not request:
			frappe.throw(_("No answer of the provider is missing for this debit."))

		frappe.db.set_value("Integration Request", request, "status", log.FAILED, update_modified=False)
		self.add_comment("Info", _("marked this debit as not taken by the provider"))

	@frappe.whitelist()
	def cancel_with_provider(self):
		frappe.has_permission(self.doctype, "write", self, throw=True)

		if self.status == "Draft":
			self.close_unsent("Cancelled")
			return self.as_dict()

		if self.status != "Sent":
			frappe.throw(_("A {0} debit cannot be cancelled.").format(self.status))

		if getdate(self.due_date) <= getdate(today()):
			frappe.throw(_("The bank may already be taking this debit. It can be cancelled only before the Debit Date."))

		if not self.provider_txn_id:
			frappe.throw(_("The provider has not given a transaction id for this debit yet. Refresh it first."))

		provider = self.get_provider()
		result = run_integration(provider, self.provider_context(collection.CANCEL_DEBIT), self, collection.CANCEL_DEBIT)

		if result["status"] != "Completed":
			collection.throw_keeping_log(_("The provider did not cancel the debit: {0}").format(result.get("error")))

		self.reload()
		return self.as_dict()

	@frappe.whitelist()
	def refresh_from_provider(self):
		frappe.has_permission(self.doctype, "write", self, throw=True)

		if not self.provider_txn_id:
			frappe.throw(_("This debit has not been sent to the provider yet."))

		provider = self.get_provider()
		result = collection.read_from_provider(provider, self, collection.GET_DEBIT, self.provider_txn_id)
		self.apply_provider_update(result["update"])
		return self.as_dict()

	def get_provider(self) -> str:
		"""The one that holds the mandate, which may not be the one in Lending Settings now."""
		return frappe.db.get_value("Loan Mandate", self.loan_mandate, "provider") or get_collection_provider(
			required=True
		)

	def provider_context(self, operation: str) -> dict:
		mandate = frappe.get_doc("Loan Mandate", self.loan_mandate)
		# Representation Of may be a debit for an older instalment, kept for the monthly limit of the bank.
		first_attempt = get_last_result(self.loan_mandate, attempt_no=1) if cint(self.attempt_no) > 1 else None

		return {
			"operation": operation,
			"reference_doctype": self.doctype,
			"reference_name": self.name,
			"crn": self.crn,
			"amount": flt(self.amount),
			"due_date": str(getdate(self.due_date)),
			"mandate_type": mandate.mandate_type,
			"provider_mandate_id": mandate.provider_mandate_id,
			"umrn": mandate.umrn,
			"mandate_crn": mandate.crn,
			"provider_plan_id": self.provider_plan_id,
			"provider_txn_id": self.provider_txn_id,
			"attempt_no": self.attempt_no,
			# A provider may present a failed debit again through its own action, which the bank
			# counts as a re-presentation, rather than as a new debit.
			"represent_txn_id": first_attempt and first_attempt.provider_txn_id,
		}

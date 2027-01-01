# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, getdate, today

from lending.loan_management.bounce import raise_bounce_charge
from lending.loan_management.collections import get_applicant_email
from lending.loan_management.mandate_collection import (
	validate_not_changed,
	validate_not_line_of_credit,
)

# Bounce Reasons of this channel are for cheques. Mandate debits use the mandate type, such as NACH.
CHEQUE_RAIL = "Cheque"

CHEQUE_FIELDS = ("loan", "cheque_type", "cheque_no", "cheque_date", "amount", "drawn_on_bank", "account_number")
RESULT_FIELDS = ("status", "deposit_date", "clearance_date", "loan_repayment", "bounce_charge_invoice")

# The way a cheque can move. Anything else is refused.
NEXT_STATUSES = {
	"Held": ("Deposited", "Returned", "Cancelled"),
	"Deposited": ("Cleared", "Bounced"),
	"Bounced": ("Deposited", "Returned"),
	"Cleared": (),
	"Returned": (),
	"Cancelled": (),
}


class LoanCheque(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		account_number: DF.Data | None
		amount: DF.Currency
		applicant: DF.DynamicLink | None
		applicant_email: DF.Data | None
		applicant_type: DF.Data | None
		bank_branch_code: DF.Data | None
		bounce_charge_invoice: DF.Link | None
		bounce_reason: DF.Link | None
		cheque_date: DF.Date | None
		cheque_no: DF.Data
		cheque_type: DF.Literal["Post-Dated", "Security"]
		clearance_date: DF.Date | None
		company: DF.Link | None
		deposit_date: DF.Date | None
		drawn_on_bank: DF.Data
		loan: DF.Link
		loan_repayment: DF.Link | None
		remarks: DF.SmallText | None
		status: DF.Literal["Held", "Deposited", "Cleared", "Bounced", "Returned", "Cancelled"]
	# end: auto-generated types

	def validate(self):
		self.cheque_no = (self.cheque_no or "").strip()

		if not (self.is_new() or self.flags.moved):
			validate_not_changed(self, RESULT_FIELDS)
			if self.status != "Held":
				validate_not_changed(self, CHEQUE_FIELDS)

		if self.cheque_type == "Post-Dated" and not (self.cheque_date and flt(self.amount) > 0):
			frappe.throw(_("A post-dated cheque needs a Cheque Date and an Amount."))

		duplicate = frappe.db.exists(
			"Loan Cheque",
			{
				"name": ["!=", self.name],
				"cheque_no": self.cheque_no,
				"drawn_on_bank": self.drawn_on_bank,
				"account_number": self.account_number,
				"status": ["!=", "Cancelled"],
			},
		)
		if duplicate:
			frappe.throw(_("Cheque {0} of this account is already recorded in {1}.").format(self.cheque_no, duplicate))

		loan = frappe.db.get_value("Loan", self.loan, ["company", "applicant_type", "applicant"], as_dict=True)
		self.update(loan)

		self.validate_bounce_reason()

	def validate_bounce_reason(self):
		if not self.bounce_reason:
			return

		rail = frappe.db.get_value("Bounce Reason", self.bounce_reason, "rail")
		if rail != CHEQUE_RAIL:
			frappe.throw(
				_("Bounce Reason {0} is for {1}, not cheques. Pick one with Channel {2}.").format(
					frappe.bold(self.bounce_reason), rail, CHEQUE_RAIL
				),
				title=_("Not a Cheque Bounce Reason"),
			)

	def move_to(self, status: str):
		if status not in NEXT_STATUSES[self.status]:
			frappe.throw(_("A {0} cheque cannot be marked {1}.").format(self.status, status))

		self.status = status
		self.flags.moved = True

	def start_move(self):
		"""The button sends the open form. Only what is saved may go to the bank."""
		frappe.has_permission(self.doctype, "write", self, throw=True)
		self.reload()

	@frappe.whitelist()
	def deposit(self, deposit_date: str | None = None, amount: float | None = None, cheque_date: str | None = None):
		"""Record that the cheque went to the bank. A security cheque gets its amount and date now."""
		self.start_move()
		validate_not_line_of_credit(
			self.loan, frappe.db.get_value("Loan", self.loan, "repayment_schedule_type")
		)

		if amount:
			self.amount = flt(amount)
		if cheque_date:
			self.cheque_date = getdate(cheque_date)

		if flt(self.amount) <= 0 or not self.cheque_date:
			frappe.throw(_("Fill the Amount and Cheque Date before depositing the cheque."))

		self.deposit_date = getdate(deposit_date or today())
		# Each bounce has its own reason and charge. The last ones stay in the version history.
		self.bounce_reason = self.bounce_charge_invoice = None

		if self.deposit_date < getdate(self.cheque_date):
			frappe.throw(_("A cheque cannot be deposited before its Cheque Date."))

		self.move_to("Deposited")
		self.save()

	@frappe.whitelist()
	def mark_cleared(self, clearance_date: str | None = None):
		"""The bank paid the cheque. Book it through the normal repayment path."""
		self.start_move()

		self.clearance_date = getdate(clearance_date or today())
		self.move_to("Cleared")

		repayment = frappe.get_doc(
			{
				"doctype": "Loan Repayment",
				"against_loan": self.loan,
				"company": self.company,
				"posting_date": self.clearance_date,
				"value_date": self.clearance_date,
				"amount_paid": self.amount,
				"repayment_type": "Normal Repayment",
				"reference_number": self.cheque_no,
				"reference_date": self.cheque_date,
				"mode_of_payment": frappe.db.get_single_value("Lending Settings", "collection_mode_of_payment"),
			}
		)
		repayment.insert(ignore_permissions=True)
		repayment.submit()

		self.loan_repayment = repayment.name
		self.save()

	@frappe.whitelist()
	def mark_bounced(self, bounce_reason: str | None = None, levy_charge: int | None = None):
		self.start_move()

		self.move_to("Bounced")
		self.bounce_reason = bounce_reason
		# The Loan Cheque Bounced notification sends to this.
		self.applicant_email = get_applicant_email(self.applicant_type, self.applicant)
		self.save()

		reason_allows_charge = not bounce_reason or frappe.db.get_value("Bounce Reason", bounce_reason, "levy_charge")

		if cint(levy_charge) and reason_allows_charge and not self.bounce_charge_invoice:
			invoice = raise_bounce_charge(self.loan, self.amount, _("Bounce charge for cheque {0}").format(self.cheque_no))
			self.db_set("bounce_charge_invoice", invoice)

	@frappe.whitelist()
	def return_to_customer(self):
		self.start_move()

		self.move_to("Returned")
		self.save()

	@frappe.whitelist()
	def cancel_cheque(self):
		self.start_move()

		self.move_to("Cancelled")
		self.save()

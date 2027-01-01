# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Money a collection provider pays out to the lender, and the mandate debits it holds.

The provider reports a settlement in steps, through its own events, and lists the debits in it
only when asked. Its events and the daily collection job keep it up to date, so no one has to
open a settlement for it to finish.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, fmt_money, now_datetime

from lending.loan_integrations import collection

# The events of one settlement can arrive out of order, so its status never moves back.
STATUS_RANK = {"Created": 0, "Initiated": 1, "Settled": 2}

PROVIDER_FIELDS = (
	"gross_amount",
	"fees",
	"taxes",
	"net_amount",
	"bank_utr",
	"paid_to_account",
	"paid_to_ifsc",
	"settled_on",
)


class CollectionSettlement(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from lending.loan_management.doctype.collection_settlement_debit.collection_settlement_debit import (
			CollectionSettlementDebit,
		)

		bank_utr: DF.Data | None
		company: DF.Link | None
		debits: DF.Table[CollectionSettlementDebit]
		debits_amount: DF.Currency
		difference: DF.Currency
		fees: DF.Currency
		gross_amount: DF.Currency
		last_synced_on: DF.Datetime | None
		match_note: DF.SmallText | None
		match_status: DF.Literal["Pending", "Matched", "Needs Review"]
		net_amount: DF.Currency
		paid_to_account: DF.Data | None
		paid_to_ifsc: DF.Data | None
		provider: DF.Data | None
		provider_settlement_id: DF.Data
		settled_on: DF.Datetime | None
		status: DF.Literal["Created", "Initiated", "Settled"]
		taxes: DF.Currency
	# end: auto-generated types

	def apply_provider_update(self, update: dict):
		status = update.get("status")

		if status in STATUS_RANK and STATUS_RANK[status] >= STATUS_RANK.get(self.status, 0):
			self.status = status

		gross_amount = update.get("gross_amount")
		if gross_amount not in (None, "") and flt(gross_amount, 2) != flt(self.gross_amount, 2):
			self.match_status = "Pending"

		for fieldname in PROVIDER_FIELDS:
			if update.get(fieldname) not in (None, ""):
				self.set(fieldname, update[fieldname])

		self.last_synced_on = now_datetime()
		self.save(ignore_permissions=True)

	@frappe.whitelist()
	def refresh_from_provider(self):
		frappe.has_permission(self.doctype, "write", self, throw=True)
		self.read_from_provider()
		return self.as_dict()

	def sync_debits(self):
		"""Read the settlement and link its debits. Never raises: the provider's event and the daily
		job call this, and the daily job tries again while the debits stay unknown.

		A failure rolls back the whole transaction, so call it with nothing left to commit."""
		try:
			self.read_from_provider()
		except Exception:
			frappe.db.rollback()
			frappe.db.set_value(
				self.doctype,
				self.name,
				"match_note",
				_("The debits could not be read from the provider yet. The daily job tries again."),
				update_modified=False,
			)
			frappe.log_error(
				title=f"Could not read the debits of settlement {self.name}",
				reference_doctype=self.doctype,
				reference_name=self.name,
			)

	def read_from_provider(self):
		result = collection.read_from_provider(
			self.provider, self, collection.GET_SETTLEMENT, self.provider_settlement_id
		)
		self.apply_provider_update(result.get("update") or {})

		# A provider may list the debits only once the money is paid out.
		if result.get("debits") or self.status == "Settled":
			self.link_debits(result.get("debits") or [])

	def link_debits(self, debits: list[dict]):
		"""Tie each debit paid out here to the Mandate Presentation that asked for it, and note
		whatever does not add up, for a person to check."""
		txn_ids = [debit["provider_txn_id"] for debit in debits]
		presentations = self.get_locked_presentations(txn_ids)

		problems = [] if debits else [_("The provider listed no debits in this settlement.")]
		if len(set(txn_ids)) < len(txn_ids):
			problems.append(_("The provider listed a debit more than once."))
		self.set("debits", [])

		for debit in debits:
			presentation = presentations.get(debit["provider_txn_id"])
			amount = debit.get("amount")
			if amount is None and presentation:
				# The provider gave only the id. The total below still shows a short payout.
				amount = presentation.amount

			self.append(
				"debits",
				{
					"mandate_presentation": presentation.name if presentation else None,
					"provider_txn_id": debit["provider_txn_id"],
					"amount": amount,
				},
			)

			if not presentation:
				problems.append(_("Debit {0} was not sent from here.").format(debit["provider_txn_id"]))
			elif presentation.status != "Collected":
				problems.append(
					_("{0} is {1} here, but the provider paid it out.").format(
						presentation.name, presentation.status
					)
				)
			elif presentation.collection_settlement and presentation.collection_settlement != self.name:
				problems.append(
					_("{0} is already in {1}.").format(presentation.name, presentation.collection_settlement)
				)

			if presentation and flt(amount, 2) != flt(presentation.amount, 2):
				problems.append(
					_("{0} is {1} here, but the provider paid out {2} for it.").format(
						presentation.name, fmt_money(presentation.amount), fmt_money(amount)
					)
				)

		self.debits_amount = sum(flt(row.amount) for row in self.debits)
		self.difference = flt(flt(self.gross_amount) - flt(self.debits_amount), 2)

		if self.difference:
			problems.append(
				_("The debits add up to {0}, but the provider collected {1}.").format(
					fmt_money(self.debits_amount), fmt_money(self.gross_amount)
				)
			)

		self.match_status = "Needs Review" if problems else "Matched"
		self.match_note = "\n".join(problems) or None
		self.company = self.company or next((row.company for row in presentations.values()), None)
		self.save(ignore_permissions=True)

		# A corrected list may drop a debit. It must be free for the settlement that really holds it.
		names = [row.name for row in presentations.values()]
		frappe.db.set_value(
			"Mandate Presentation",
			{"collection_settlement": self.name, "name": ["not in", names or [""]]},
			"collection_settlement",
			None,
			update_modified=False,
		)
		new = [row.name for row in presentations.values() if not row.collection_settlement]
		if new:
			frappe.db.set_value(
				"Mandate Presentation",
				{"name": ["in", new]},
				"collection_settlement",
				self.name,
				update_modified=False,
			)

	def get_locked_presentations(self, txn_ids: list[str]) -> dict:
		"""This provider's debits by transaction id, locked so two settlements cannot claim the same one."""
		if not txn_ids:
			return {}

		presentation = frappe.qb.DocType("Mandate Presentation")
		mandate = frappe.qb.DocType("Loan Mandate")
		rows = (
			frappe.qb.from_(presentation)
			.join(mandate)
			.on(mandate.name == presentation.loan_mandate)
			.select(
				presentation.name,
				presentation.provider_txn_id,
				presentation.status,
				presentation.amount,
				presentation.company,
				presentation.collection_settlement,
			)
			.where(presentation.provider_txn_id.isin(txn_ids) & (mandate.provider == self.provider))
			.orderby(presentation.name)
			.for_update()
		).run(as_dict=True)

		return {row.provider_txn_id: row for row in rows}


def record_settlement(provider: str, update: dict) -> CollectionSettlement:
	"""Create or update the settlement a provider reported in one of its events. Once it is paid
	out, the provider is asked which debits it holds."""
	settlement = get_locked_settlement(provider, update["provider_settlement_id"])
	settlement.apply_provider_update(update)

	if settlement.status == "Settled" and settlement.match_status == "Pending":
		# Keep what the provider said, even if the read below fails.
		frappe.db.commit()  # nosemgrep
		settlement.sync_debits()

	return settlement


def get_locked_settlement(provider: str, provider_settlement_id: str) -> CollectionSettlement:
	"""A provider sends the events of one settlement moments apart, and each may run in its own
	worker. The first one makes the record, and each then waits for the row lock and reads the row
	as the one before it left it."""
	filters = {"provider": provider, "provider_settlement_id": provider_settlement_id}

	if not frappe.db.exists("Collection Settlement", filters):
		try:
			frappe.get_doc({"doctype": "Collection Settlement", **filters}).insert(
				ignore_permissions=True
			)
		except frappe.UniqueValidationError:
			# Another event of this settlement made it a moment ago.
			frappe.db.rollback()

	# The commit ends this transaction's snapshot, which would otherwise keep showing the old row
	# after the lock.
	frappe.db.commit()  # nosemgrep
	name = frappe.db.get_value("Collection Settlement", filters, for_update=True)
	return frappe.get_doc("Collection Settlement", name)


def on_doctype_update():
	frappe.db.add_unique("Collection Settlement", ["provider", "provider_settlement_id"])

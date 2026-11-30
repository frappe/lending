# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

# A borrower must get at least this much notice before the vehicle is taken (Supreme Court, 2026)
MIN_REPOSSESSION_NOTICE_DAYS = 7
DEFAULT_FINAL_NOTICE_DAYS = 7


def get_repossession_notice_days():
	# A site that never saved the field reads 0, so the floor also applies when reading
	days = cint(frappe.db.get_single_value("Lending Settings", "repossession_notice_days"))
	return max(days, MIN_REPOSSESSION_NOTICE_DAYS)


def get_final_notice_days():
	# A site that never saved the field reads 0, which is unset, not a sale without a final chance
	return cint(frappe.db.get_single_value("Lending Settings", "final_notice_days")) or DEFAULT_FINAL_NOTICE_DAYS


class LendingSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		auto_create_customer: DF.Check
		enable_margin_call: DF.Check
		final_notice_days: DF.Int
		margin_cure_days: DF.Int
		portal_logo: DF.AttachImage | None
		repossession_notice_days: DF.Int
		sale_charge: DF.Link | None
	# end: auto-generated types

	def validate(self):
		# A site from before this field reads 0; that is unset, not a request to skip the notice
		if not cint(self.repossession_notice_days):
			self.repossession_notice_days = MIN_REPOSSESSION_NOTICE_DAYS
		elif cint(self.repossession_notice_days) < MIN_REPOSSESSION_NOTICE_DAYS:
			frappe.throw(
				_("Repossession Notice Days cannot be fewer than {0}").format(MIN_REPOSSESSION_NOTICE_DAYS),
				title=_("Notice Too Short"),
			)
		if not cint(self.final_notice_days):
			self.final_notice_days = DEFAULT_FINAL_NOTICE_DAYS

		# Sites from before this field read it as 0, which would escalate a margin call on the day after its notice
		if self.enable_margin_call and cint(self.margin_cure_days) < 1:
			frappe.throw(
				_("Set Margin Cure Days to at least 1 before you enable margin calls"),
				title=_("Margin Cure Days Missing"),
			)

# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class BounceReason(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		can_represent: DF.Check
		description: DF.SmallText | None
		levy_charge: DF.Check
		monthly_limit: DF.Int
		rail: DF.Data
		reason_code: DF.Data
		reason_name: DF.Data
		reason_type: DF.Literal["Return", "Reject", "Other"]
	# end: auto-generated types

	def validate(self):
		self.reason_code = (self.reason_code or "").strip()

		if not self.can_represent:
			self.monthly_limit = 0
		elif self.monthly_limit < 0:
			frappe.throw(_("Presentations Allowed Per Month cannot be negative."))


def get_bounce_reason(rail: str, code: str | None) -> str | None:
	"""Name of the master row for a bank return code, or None when the code is not listed."""
	if not code:
		return None

	name = f"{rail}-{str(code).strip()}"

	return name if frappe.db.exists("Bounce Reason", name) else None

# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, getdate, nowdate

from lending.loan_management.doctype.lending_settings.lending_settings import (
	get_repossession_notice_days,
)
from lending.vehicle_finance.doctype.loan_vehicle.loan_vehicle import mark_repossessed

# Once the vehicle is taken, the notice and repossession record is evidence and cannot change
LOCKED_AFTER_REPOSSESSION = (
	"notice_date",
	"police_pre_intimation_date",
	"repossession_date",
	"repo_agency",
	"inventory_memo",
	"police_post_intimation_date",
)
CLOSED_STATUSES = ("Withdrawn", "Sold", "Released")


class VehicleRepossession(Document):
	def validate(self):
		before = self.get_doc_before_save()
		self.repossessed_before = bool(before and before.repossession_date)

		if self.repossessed_before:
			self.validate_record_unchanged(before)
		elif before and before.withdrawn_on:
			frappe.throw(_("This repossession was withdrawn. Start a new one if the borrower defaults again."))
		elif self.withdrawn_on:
			self.validate_notice()
			self.validate_withdrawal()
		else:
			self.validate_vehicle()
			self.validate_notice()
			if self.repossession_date:
				self.validate_repossession()

		if self.repossession_date:
			self.status = "Repossessed"
		elif self.withdrawn_on:
			self.status = "Withdrawn"
		else:
			self.status = "Notice Sent"

	def validate_withdrawal(self):
		if self.repossession_date:
			frappe.throw(_("A repossession that took place cannot be withdrawn"))
		if getdate(self.withdrawn_on) < getdate(self.notice_date):
			frappe.throw(_("Withdrawn On cannot be before the Notice Date"))

	def on_update(self):
		if self.repossession_date and not self.repossessed_before:
			mark_repossessed(self.vehicle)

	def on_trash(self):
		if self.repossession_date:
			frappe.throw(_("A repossession that took place cannot be deleted"))

	def validate_vehicle(self):
		status, loan = frappe.db.get_value("Loan Vehicle", self.vehicle, ["status", "current_loan"])
		if status != "Financed" or not loan:
			frappe.throw(
				_("Vehicle {0} is {1}. Only a financed vehicle can be repossessed.").format(
					frappe.bold(self.vehicle), status
				)
			)

		open_case = frappe.db.get_value(
			"Vehicle Repossession",
			{"vehicle": self.vehicle, "name": ("!=", self.name), "status": ("not in", CLOSED_STATUSES)},
			"name",
		)
		if open_case:
			frappe.throw(
				_("Vehicle {0} already has an open repossession, {1}").format(
					frappe.bold(self.vehicle), frappe.bold(open_case)
				)
			)

	def validate_notice(self):
		if getdate(self.notice_date) > getdate(nowdate()):
			frappe.throw(_("Notice Date cannot be in the future"))
		self.earliest_repossession_date = add_days(self.notice_date, get_repossession_notice_days())

	def validate_repossession(self):
		repossession_date = getdate(self.repossession_date)
		if repossession_date > getdate(nowdate()):
			frappe.throw(_("Repossession Date cannot be in the future"))
		if repossession_date < getdate(self.earliest_repossession_date):
			frappe.throw(
				_(
					"The borrower was served notice on {0}. The vehicle cannot be taken before {1}, and the notice cannot be waived."
				).format(format_date(self.notice_date), format_date(self.earliest_repossession_date)),
				title=_("Notice Period Not Over"),
			)

		missing = [
			label
			for fieldname, label in (
				("police_pre_intimation_date", _("Police Told Before On")),
				("repo_agency", _("Repo Agency")),
				("inventory_memo", _("Inventory Memorandum")),
				("police_post_intimation_date", _("Police Told After On")),
			)
			if not self.get(fieldname)
		]
		if missing:
			frappe.throw(
				_("Record these before the repossession: {0}").format(", ".join(missing)),
				title=_("Repossession Record Incomplete"),
			)

		if getdate(self.police_pre_intimation_date) >= repossession_date:
			frappe.throw(
				_("The police must be told before the day of the repossession, not on {0}").format(
					format_date(self.police_pre_intimation_date)
				)
			)
		if getdate(self.police_post_intimation_date) < repossession_date:
			frappe.throw(_("Police Told After On cannot be before the Repossession Date"))

	def validate_record_unchanged(self, before):
		changed = [
			self.meta.get_label(fieldname)
			for fieldname in LOCKED_AFTER_REPOSSESSION
			if str(self.get(fieldname) or "") != str(before.get(fieldname) or "")
		]
		if changed:
			frappe.throw(
				_("The vehicle is repossessed, so these cannot change: {0}").format(", ".join(changed)),
				title=_("Repossession Record Locked"),
			)


def format_date(value):
	return frappe.format_value(value, {"fieldtype": "Date"})

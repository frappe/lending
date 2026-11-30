# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate, nowdate


class VehicleValuation(Document):
	def validate(self):
		status = frappe.db.get_value("Loan Vehicle", self.vehicle, "status")
		if status == "Repossessed":
			self.set_repossession()
		else:
			self.vehicle_repossession = None
			validate_proposed(self.vehicle, status)

	def on_submit(self):
		if self.vehicle_repossession:
			self.update_repossessed_value()
		else:
			self.update_vehicle()

	def on_cancel(self):
		if self.vehicle_repossession:
			self.validate_repossession_open()
			self.update_repossessed_value()
		else:
			validate_proposed(self.vehicle, frappe.db.get_value("Loan Vehicle", self.vehicle, "status"))
			self.update_vehicle()

	def set_repossession(self):
		case = frappe.db.get_value(
			"Vehicle Repossession",
			{"vehicle": self.vehicle, "status": "Repossessed"},
			["name", "repossession_date"],
			as_dict=True,
		)
		if not case:
			frappe.throw(
				_("Vehicle {0} is Repossessed but has no open Vehicle Repossession").format(
					frappe.bold(self.vehicle)
				)
			)

		# The value of a repossessed vehicle drives its sale, so only those who run the case may set it
		frappe.has_permission("Vehicle Repossession", "write", case.name, throw=True)

		valuation_date = getdate(self.valuation_date)
		if valuation_date > getdate(nowdate()):
			frappe.throw(_("Valuation Date cannot be in the future"))
		if valuation_date < getdate(case.repossession_date):
			frappe.throw(
				_("Value the vehicle on or after its repossession on {0}").format(
					frappe.format_value(case.repossession_date, {"fieldtype": "Date"})
				)
			)

		self.vehicle_repossession = case.name

	def validate_repossession_open(self):
		case_status = frappe.db.get_value("Vehicle Repossession", self.vehicle_repossession, "status")
		if case_status != "Repossessed":
			frappe.throw(
				_("Vehicle Repossession {0} is {1}. Its valuations can no longer change.").format(
					frappe.bold(self.vehicle_repossession), case_status
				)
			)
		frappe.has_permission("Vehicle Repossession", "write", self.vehicle_repossession, throw=True)

	def update_vehicle(self):
		latest = frappe.get_all(
			"Vehicle Valuation",
			filters={"vehicle": self.vehicle, "docstatus": 1, "vehicle_repossession": ("is", "not set")},
			order_by="valuation_date desc, creation desc",
			pluck="name",
			limit=1,
		)
		vehicle = frappe.get_doc("Loan Vehicle", self.vehicle)
		vehicle.valuation = latest[0] if latest else None
		vehicle.save(ignore_permissions=True)

	def update_repossessed_value(self):
		# The vehicle keeps its value at sanction; the case's latest valuation replaces the value on
		# its Loan Security, which the sale, the reports and the shortfall check read
		latest = frappe.get_all(
			"Vehicle Valuation",
			filters={"vehicle_repossession": self.vehicle_repossession, "docstatus": 1},
			fields=["name", "market_value"],
			order_by="valuation_date desc, creation desc",
			limit=1,
		)
		loan_security, value_at_sanction = frappe.db.get_value(
			"Loan Vehicle", self.vehicle, ["loan_security", "asset_value"]
		)
		value = flt(latest[0].market_value) if latest else flt(value_at_sanction)

		security = frappe.get_doc("Loan Security", loan_security)
		security.original_security_value = value
		security.save(ignore_permissions=True)

		frappe.db.set_value(
			"Vehicle Repossession",
			self.vehicle_repossession,
			{"latest_valuation": latest[0].name if latest else None, "current_value": value},
		)


def validate_proposed(vehicle, status):
	if status != "Proposed":
		frappe.throw(
			_("Vehicle {0} is {1}. Its value is frozen once it is financed.").format(
				frappe.bold(vehicle), status
			)
		)

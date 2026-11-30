# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, date_diff, flt, getdate, nowdate

from lending.loan_management.doctype.lending_settings.lending_settings import (
	get_final_notice_days,
	get_repossession_notice_days,
)
from lending.vehicle_finance.doctype.loan_vehicle.loan_vehicle import (
	mark_assignments_repossessed,
	mark_repossessed,
)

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

		# The sale took the costs as deductions and closed the yard stay, so the case stays as sold
		if before and before.loan_security_sale:
			frappe.throw(
				_("The vehicle was sold through {0}. Cancel the sale to change this repossession.").format(
					frappe.bold(before.loan_security_sale)
				),
				title=_("Repossession Closed by Sale"),
			)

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
				self.current_value = get_vehicle_value(self.vehicle)

		if self.repossession_date:
			self.status = "Repossessed"
			self.set_final_notice()
			self.set_costs()
		else:
			if self.yard or self.costs:
				frappe.throw(_("Record the repossession before the yard and the costs"))
			if self.final_notice_date:
				frappe.throw(_("The final notice comes after the repossession. Record the repossession first."))
			self.status = "Withdrawn" if self.withdrawn_on else "Notice Sent"

	def set_final_notice(self):
		if not self.final_notice_date:
			self.earliest_sale_date = None
			return

		if getdate(self.final_notice_date) > getdate(nowdate()):
			frappe.throw(_("Final Notice Date cannot be in the future"))
		if getdate(self.final_notice_date) < getdate(self.repossession_date):
			frappe.throw(_("Final Notice Date cannot be before the Repossession Date"))
		self.earliest_sale_date = add_days(self.final_notice_date, get_final_notice_days())

	def get_parking_charges(self, until=None):
		# A vehicle still in the yard is charged to the given day, today by default
		if not (self.yard_in_date and flt(self.parking_rate_per_day)):
			return 0
		days = date_diff(self.yard_out_date or until or nowdate(), self.yard_in_date)
		return flt(max(days, 0) * flt(self.parking_rate_per_day), 2)

	def get_total_costs(self, until=None):
		return flt(sum(flt(row.amount) for row in self.costs) + self.get_parking_charges(until), 2)

	def set_costs(self):
		for fieldname in ("yard_in_date", "yard_out_date"):
			if self.get(fieldname) and getdate(self.get(fieldname)) > getdate(nowdate()):
				frappe.throw(_("{0} cannot be in the future").format(self.meta.get_label(fieldname)))
		if self.yard_in_date and getdate(self.yard_in_date) < getdate(self.repossession_date):
			frappe.throw(_("Yard In Date cannot be before the Repossession Date"))
		if self.yard_out_date:
			if not self.yard_in_date:
				frappe.throw(_("Yard Out Date needs a Yard In Date"))
			if getdate(self.yard_out_date) < getdate(self.yard_in_date):
				frappe.throw(_("Yard Out Date cannot be before the Yard In Date"))

		for row in self.costs:
			if flt(row.amount) <= 0:
				frappe.throw(_("Row {0}: Enter the amount of the {1} cost").format(row.idx, row.cost_type))
		self.parking_charges = self.get_parking_charges()
		self.total_costs = self.get_total_costs()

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


@frappe.whitelist()
def make_sale(vehicle_repossession: str):
	case = frappe.get_doc("Vehicle Repossession", vehicle_repossession)
	case.check_permission("write")
	if case.status != "Repossessed":
		frappe.throw(_("Only a repossessed vehicle can be sold"))

	loan_security = frappe.db.get_value("Loan Vehicle", case.vehicle, "loan_security")
	draft = frappe.get_all(
		"Loan Security Sale Item",
		filters={"parenttype": "Loan Security Sale", "loan_security": loan_security, "docstatus": 0},
		pluck="parent",
		limit=1,
	)
	if draft:
		return draft[0]

	sale = frappe.new_doc("Loan Security Sale")
	sale.update(
		{
			"loan": case.loan,
			"reason": "Loan Default",
			"posting_date": nowdate(),
			"deductions": case.get_total_costs(until=nowdate()),
		}
	)
	sale.append("items", {"loan_security": loan_security, "qty": 1})
	sale.insert()
	return sale.name


def validate_vehicle_sale(sale):
	# A vehicle is sold only from its repossession, after the borrower's final chance to repay
	rows = get_vehicle_rows(sale)
	if not rows:
		return

	cases = {
		case.vehicle: case
		for case in frappe.get_all(
			"Vehicle Repossession",
			filters={"vehicle": ("in", [vehicle for _row, vehicle in rows]), "status": "Repossessed"},
			fields=["name", "vehicle", "final_notice_date", "earliest_sale_date"],
		)
	}
	for row, vehicle in rows:
		case = cases.get(vehicle)
		if not case:
			frappe.throw(
				_("Row {0}: Vehicle {1} is not repossessed. Record its repossession before selling it.").format(
					row.idx, frappe.bold(vehicle)
				),
				title=_("Vehicle Not Repossessed"),
			)
		if not case.earliest_sale_date:
			frappe.throw(
				_("Row {0}: Serve the final notice on {1} before selling vehicle {2}").format(
					row.idx, frappe.bold(case.name), frappe.bold(vehicle)
				),
				title=_("Final Notice Missing"),
			)
		if getdate(sale.posting_date) < getdate(case.earliest_sale_date):
			frappe.throw(
				_(
					"Row {0}: The borrower got the final notice on {1}. Vehicle {2} cannot be sold before {3}."
				).format(
					row.idx,
					format_date(case.final_notice_date),
					frappe.bold(vehicle),
					format_date(case.earliest_sale_date),
				),
				title=_("Final Notice Period Not Over"),
			)


def validate_repossession_costs(sale):
	# The proceeds repay the repossession costs first, with parking up to the day of the sale
	cases = get_sold_cases(sale)
	costs = flt(sum(case.get_total_costs(until=sale.posting_date) for case in cases), 2)
	if flt(sale.deductions) < costs:
		frappe.throw(
			_("Deductions must include the repossession costs of {0} recorded on {1}").format(
				frappe.bold(frappe.format_value(costs, {"fieldtype": "Currency"})),
				", ".join(frappe.bold(case.name) for case in cases),
			),
			title=_("Repossession Costs Not Deducted"),
		)


def mark_vehicles_sold(sale):
	for case in get_sold_cases(sale):
		values = {"status": "Sold", "loan_security_sale": sale.name}
		if case.yard_in_date and not case.yard_out_date:
			case.yard_out_date = max(getdate(sale.posting_date), getdate(case.yard_in_date))
			values.update({"yard_out_date": case.yard_out_date, "yard_out_by_sale": 1})
		values.update({"parking_charges": case.get_parking_charges(), "total_costs": case.get_total_costs()})
		case.db_set(values)
		frappe.db.set_value("Loan Vehicle", case.vehicle, "status", "Sold")


def validate_sale_cancel(sale):
	for vehicle in frappe.get_all(
		"Vehicle Repossession", filters={"loan_security_sale": sale.name}, pluck="vehicle"
	):
		if frappe.db.get_value("Loan Vehicle", vehicle, "hypothecation_status") == "Terminated":
			frappe.throw(
				_("The hypothecation of vehicle {0} is terminated, so its sale cannot be cancelled").format(
					frappe.bold(vehicle)
				)
			)


def unmark_vehicles_sold(sale):
	for name in frappe.get_all("Vehicle Repossession", filters={"loan_security_sale": sale.name}, pluck="name"):
		case = frappe.get_doc("Vehicle Repossession", name)
		values = {"status": "Repossessed", "loan_security_sale": None}
		if case.yard_out_by_sale:
			case.yard_out_date = None
			values.update({"yard_out_date": None, "yard_out_by_sale": 0})
		values.update({"parking_charges": case.get_parking_charges(), "total_costs": case.get_total_costs()})
		case.db_set(values)

		vehicle = frappe.get_doc("Loan Vehicle", case.vehicle)
		vehicle.db_set("status", "Repossessed")
		# The cancelled sale set the assignment back to Pledged, but its vehicles are still taken
		mark_assignments_repossessed(vehicle)


def get_vehicle_rows(sale):
	securities = [row.loan_security for row in sale.items]
	if not securities:
		return []
	vehicles = dict(
		frappe.get_all(
			"Loan Security",
			filters={"name": ("in", securities), "vehicle": ("is", "set")},
			fields=["name", "vehicle"],
			as_list=True,
		)
	)
	return [(row, vehicles[row.loan_security]) for row in sale.items if row.loan_security in vehicles]


def get_sold_cases(sale):
	vehicles = [vehicle for row, vehicle in get_vehicle_rows(sale) if flt(row.sold_qty) > 0]
	if not vehicles:
		return []
	return [
		frappe.get_doc("Vehicle Repossession", name)
		for name in frappe.get_all(
			"Vehicle Repossession",
			filters={"vehicle": ("in", vehicles), "status": "Repossessed"},
			pluck="name",
		)
	]


def get_vehicle_value(vehicle):
	loan_security = frappe.db.get_value("Loan Vehicle", vehicle, "loan_security")
	return flt(frappe.db.get_value("Loan Security", loan_security, "original_security_value"))


def format_date(value):
	return frappe.format_value(value, {"fieldtype": "Date"})

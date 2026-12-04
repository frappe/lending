# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import DocType
from frappe.utils import add_days, date_diff, flt, getdate, nowdate

from lending.loan_management.doctype.lending_settings.lending_settings import (
	get_final_notice_days,
	get_repossession_notice_days,
)
from lending.vehicle_finance.doctype.loan_vehicle.loan_vehicle import (
	mark_assignments_pledged,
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
		if before and before.released_on:
			frappe.throw(
				_(
					"The vehicle was released to the borrower on {0}. Start a new repossession if the borrower defaults again."
				).format(format_date(before.released_on)),
				title=_("Repossession Closed by Release"),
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
				frappe.throw(_("{0} cannot be in the future").format(_(self.meta.get_label(fieldname))))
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

	def validate_release(self, release_date):
		if self.status != "Repossessed":
			frappe.throw(
				_("Vehicle Repossession {0} is {1}. Only a repossessed vehicle can be released.").format(
					frappe.bold(self.name), self.status
				)
			)
		if release_date > getdate(nowdate()):
			frappe.throw(_("Release Date cannot be in the future"))
		if release_date < getdate(self.repossession_date):
			frappe.throw(_("Release Date cannot be before the Repossession Date"))
		if self.yard_in_date and release_date < getdate(self.yard_in_date):
			frappe.throw(_("Release Date cannot be before the Yard In Date"))

		draft_sale = get_draft_sale(self.vehicle)
		if draft_sale:
			frappe.throw(
				_("Delete the draft Loan Security Sale {0} of this vehicle before releasing it").format(
					frappe.bold(draft_sale)
				)
			)
		self.validate_dues_paid()
		self.validate_costs_paid(release_date)

	def validate_dues_paid(self):
		from lending.loan_management.doctype.loan_repayment.loan_repayment import calculate_amounts

		# As of today, not the release date: a back-dated release must not skip a demand raised since
		dues = flt(calculate_amounts(self.loan, nowdate())["payable_amount"], 2)
		if dues > 0:
			frappe.throw(
				_("The borrower still owes {0} of overdue dues on Loan {1}. Release the vehicle once they are paid.").format(
					frappe.bold(format_currency(dues)), frappe.bold(self.loan)
				),
				title=_("Overdue Dues Not Paid"),
			)

	def validate_costs_paid(self, release_date):
		costs = self.get_total_costs(until=release_date)
		if not costs:
			return
		if not self.costs_payment_entry:
			frappe.throw(
				_("Set Costs Paid By to the borrower's Payment Entry for the repossession costs of {0}").format(
					frappe.bold(format_currency(costs))
				),
				title=_("Repossession Costs Not Paid"),
			)

		payment = frappe.db.get_value(
			"Payment Entry",
			self.costs_payment_entry,
			["docstatus", "payment_type", "party_type", "party", "company", "paid_amount"],
			as_dict=True,
		)
		if not (
			payment
			and payment.docstatus == 1
			and payment.payment_type == "Receive"
			and payment.party_type == self.applicant_type
			and payment.party == self.applicant
			and payment.company == self.company
		):
			frappe.throw(
				_("Payment Entry {0} is not a submitted receipt from {1} in {2}").format(
					frappe.bold(self.costs_payment_entry),
					frappe.bold(self.applicant_name or self.applicant),
					self.company,
				)
			)
		if flt(payment.paid_amount) < costs:
			frappe.throw(
				_("Payment Entry {0} received {1}, less than the repossession costs of {2}").format(
					frappe.bold(self.costs_payment_entry),
					format_currency(payment.paid_amount),
					frappe.bold(format_currency(costs)),
				),
				title=_("Repossession Costs Not Paid"),
			)

		other_case = frappe.db.get_value(
			"Vehicle Repossession",
			{"costs_payment_entry": self.costs_payment_entry, "name": ("!=", self.name)},
			"name",
		)
		if other_case:
			frappe.throw(
				_("Payment Entry {0} already paid the costs of {1}").format(
					frappe.bold(self.costs_payment_entry), frappe.bold(other_case)
				)
			)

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

	draft = get_draft_sale(case.vehicle)
	if draft:
		return draft

	loan_security = frappe.db.get_value("Loan Vehicle", case.vehicle, "loan_security")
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


@frappe.whitelist()
def release_vehicle(vehicle_repossession: str, release_date: str | None = None):
	# Same lock order as a sale submit, Loan then case, so whichever runs second sees the other's result
	loan = frappe.db.get_value("Vehicle Repossession", vehicle_repossession, "loan")
	frappe.db.get_value("Loan", loan, "name", for_update=True)
	case = frappe.get_doc("Vehicle Repossession", vehicle_repossession, for_update=True)
	case.check_permission("write")
	release_date = getdate(release_date or nowdate())
	case.validate_release(release_date)

	values = {"status": "Released", "released_on": release_date}
	if case.yard_in_date and not case.yard_out_date:
		case.yard_out_date = release_date
		values["yard_out_date"] = release_date
	values.update({"parking_charges": case.get_parking_charges(), "total_costs": case.get_total_costs()})
	case.db_set(values)

	vehicle = frappe.get_doc("Loan Vehicle", case.vehicle)
	vehicle.db_set("status", "Financed")
	mark_assignments_pledged(vehicle)


def get_draft_sale(vehicle):
	loan_security = frappe.db.get_value("Loan Vehicle", vehicle, "loan_security")
	draft = frappe.get_all(
		"Loan Security Sale Item",
		filters={"parenttype": "Loan Security Sale", "loan_security": loan_security, "docstatus": 0},
		pluck="parent",
		limit=1,
	)
	return draft[0] if draft else None


def validate_vehicle_sale(sale):
	# A vehicle is sold only from its repossession, after the borrower's final chance to repay
	rows = get_vehicle_rows(sale)
	if not rows:
		return

	repossession = DocType("Vehicle Repossession")
	query = (
		frappe.qb.from_(repossession)
		.select(
			repossession.name,
			repossession.vehicle,
			repossession.final_notice_date,
			repossession.earliest_sale_date,
		)
		.where(repossession.vehicle.isin([vehicle for _row, vehicle in rows]))
		.where(repossession.status == "Repossessed")
	)
	if sale.docstatus == 1:
		# The Loan is already locked; a locking read sees a release that committed meanwhile
		query = query.for_update()
	cases = {case.vehicle: case for case in query.run(as_dict=True)}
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


def get_cases_costs(cases, posting_date):
	return flt(sum(case.get_total_costs(until=posting_date) for case in cases), 2)


@frappe.whitelist()
def get_repossession_costs(loan_securities: str | list, posting_date: str):
	# The deductions the sale form must carry, by the same rule validate_repossession_costs applies
	loan_securities = frappe.parse_json(loan_securities)
	if not isinstance(loan_securities, list) or not all(isinstance(name, str) for name in loan_securities):
		frappe.throw(_("Loan Securities must be a list of names"), frappe.ValidationError)

	vehicles = frappe.get_all(
		"Loan Security",
		filters={"name": ("in", loan_securities or [""]), "vehicle": ("is", "set")},
		pluck="vehicle",
	)
	cases = []
	for name in frappe.get_all(
		"Vehicle Repossession", filters={"vehicle": ("in", vehicles or [""]), "status": "Repossessed"}, pluck="name"
	):
		case = frappe.get_doc("Vehicle Repossession", name)
		case.check_permission("read")
		cases.append(case)
	return get_cases_costs(cases, posting_date)


def validate_repossession_costs(sale):
	# The proceeds repay the repossession costs first, with parking up to the day of the sale
	cases = get_sold_cases(sale)
	costs = get_cases_costs(cases, sale.posting_date)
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


def format_currency(value):
	return frappe.format_value(value, {"fieldtype": "Currency"})

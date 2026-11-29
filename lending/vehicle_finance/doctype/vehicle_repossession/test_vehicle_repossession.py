# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import add_days, getdate, nowdate

from lending.install import add_vehicle_finance_defaults
from lending.loan_management.doctype.lending_settings.lending_settings import (
	get_repossession_notice_days,
)
from lending.tests.test_utils import make_customer, master_init
from lending.tests.utils import LendingTestSuite
from lending.vehicle_finance.doctype.loan_vehicle.test_loan_vehicle import (
	APPLICANT,
	create_vehicle,
	make_loan,
	setup_cv_loan_product,
	setup_vehicle_masters,
)

AGENCY = "_Test Sure Recovery Agency"


def days_ago(days):
	return add_days(nowdate(), -days)


def new_case(vehicle, **values):
	# Notice served ten days ago, so a repossession from three days ago is the first one allowed
	case = frappe.new_doc("Vehicle Repossession")
	case.update(
		{
			"vehicle": vehicle,
			"notice_date": days_ago(10),
			"notice_served_by": "Registered Post",
			"police_station": "Bhosari Police Station",
			**values,
		}
	)
	return case


def repossession(**values):
	return {
		"police_pre_intimation_date": days_ago(5),
		"repossession_date": days_ago(2),
		"repo_agency": AGENCY,
		"repossessed_at": "Pimpri, Pune",
		"inventory_memo": "/files/inventory-memo.pdf",
		"odometer_reading": 18450,
		"keys_received": 1,
		"police_post_intimation_date": days_ago(2),
		**values,
	}


class TestVehicleRepossession(LendingTestSuite):
	def setUp(self):
		master_init()
		make_customer(APPLICANT)
		setup_vehicle_masters()
		setup_cv_loan_product()
		frappe.db.set_single_value("Lending Settings", "block_on_rc_owner_name_mismatch", 0)
		add_vehicle_finance_defaults()
		if not frappe.db.exists("Supplier", AGENCY):
			frappe.get_doc({"doctype": "Supplier", "supplier_name": AGENCY, "supplier_group": "Repo Agency"}).insert()
		self.vehicle = create_vehicle()
		make_loan([self.vehicle])

	def test_vehicle_is_taken_only_after_notice_and_police_intimation(self):
		case = new_case(self.vehicle.name)
		case.insert()
		self.assertEqual(getdate(case.earliest_repossession_date), getdate(days_ago(3)))
		self.assertEqual(case.status, "Notice Sent")

		def save_with(**values):
			case.reload()
			case.update(repossession(**values))
			case.save()

		with self.assertRaisesRegex(frappe.ValidationError, "cannot be taken before"):
			save_with(repossession_date=days_ago(5), police_pre_intimation_date=days_ago(6))

		# Telling the police on the day of the seizure is too late
		with self.assertRaisesRegex(frappe.ValidationError, "before the day of the repossession"):
			save_with(police_pre_intimation_date=days_ago(2))

		with self.assertRaisesRegex(frappe.ValidationError, "Inventory Memorandum"):
			save_with(inventory_memo=None)

		save_with()
		self.assertEqual(case.status, "Repossessed")
		self.assertEqual(frappe.db.get_value("Loan Vehicle", self.vehicle.name, "status"), "Repossessed")

	def test_record_is_locked_once_the_vehicle_is_taken(self):
		case = new_case(self.vehicle.name, **repossession())
		case.insert()

		case.notice_date = days_ago(20)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot change"):
			case.save()
		case.reload()

		case.condition_remarks = "Front bumper dented"
		case.save()

		with self.assertRaisesRegex(frappe.ValidationError, "cannot be deleted"):
			frappe.delete_doc("Vehicle Repossession", case.name)

	def test_one_open_case_per_vehicle(self):
		new_case(self.vehicle.name).insert()
		with self.assertRaisesRegex(frappe.ValidationError, "already has an open repossession"):
			new_case(self.vehicle.name).insert()

	def test_yard_parking_and_costs_add_up(self):
		yard = "_Test Chakan Vehicle Yard"
		if not frappe.db.exists("Supplier", yard):
			frappe.get_doc({"doctype": "Supplier", "supplier_name": yard, "supplier_group": "Vehicle Yard"}).insert()

		# No yard or costs before the vehicle is taken
		case = new_case(self.vehicle.name, yard=yard, yard_in_date=days_ago(1))
		with self.assertRaisesRegex(frappe.ValidationError, "before the yard and the costs"):
			case.insert()

		case = new_case(self.vehicle.name, **repossession())
		case.insert()
		case.update({"yard": yard, "yard_in_date": days_ago(3), "parking_rate_per_day": 300})
		with self.assertRaisesRegex(frappe.ValidationError, "Yard In Date cannot be before"):
			case.save()

		# In the yard from the repossession day, two days ago: ₹600 of parking so far
		case.reload()
		case.update({"yard": yard, "yard_in_date": days_ago(2), "parking_rate_per_day": 300})
		case.append("costs", {"cost_type": "Agency Fee", "supplier": AGENCY, "amount": 15000})
		case.append("costs", {"cost_type": "Towing", "amount": 4500})
		case.save()
		self.assertEqual((case.parking_charges, case.total_costs), (600, 20100))

		# Parking cannot run ahead of today
		case.yard_out_date = add_days(nowdate(), 3)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be in the future"):
			case.save()

		# Out of the yard yesterday, so one day of parking
		case.reload()
		case.yard_out_date = days_ago(1)
		case.save()
		self.assertEqual((case.parking_charges, case.total_costs), (300, 19800))

		after = frappe.get_print("Vehicle Repossession", case.name, print_format="Vehicle Police Intimation")
		self.assertIn(yard, after)

	def test_withdrawn_notice_closes_the_case(self):
		# The borrower paid after the notice
		case = new_case(self.vehicle.name, withdrawn_on=days_ago(4), withdrawal_reason="Overdue dues paid")
		case.insert()
		self.assertEqual(case.status, "Withdrawn")

		case.update(repossession())
		with self.assertRaisesRegex(frappe.ValidationError, "was withdrawn"):
			case.save()

		# The vehicle is free for a new case if the borrower defaults again
		new_case(self.vehicle.name).insert()

	def test_notice_period_cannot_be_shortened(self):
		settings = frappe.get_single("Lending Settings")
		settings.repossession_notice_days = 3
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be fewer than 7"):
			settings.save()

		# A site that never saved the field still gives seven days
		frappe.db.set_single_value("Lending Settings", "repossession_notice_days", 0)
		self.assertEqual(get_repossession_notice_days(), 7)

	def test_notices_print_before_and_after(self):
		case = new_case(self.vehicle.name, police_pre_intimation_date=days_ago(5))
		case.insert()
		notice = frappe.get_print("Vehicle Repossession", case.name, print_format="Vehicle Pre-Repossession Notice")
		self.assertIn("Notice Before Repossession", notice)
		before = frappe.get_print("Vehicle Repossession", case.name, print_format="Vehicle Police Intimation")
		self.assertIn("Intimation Before Repossession", before)

		case.update(repossession())
		case.save()
		after = frappe.get_print("Vehicle Repossession", case.name, print_format="Vehicle Police Intimation")
		self.assertIn("Intimation of Repossession", after)

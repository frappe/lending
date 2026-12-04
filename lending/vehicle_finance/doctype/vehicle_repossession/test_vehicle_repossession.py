# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import add_days, flt, getdate, nowdate

from lending.install import add_vehicle_finance_defaults
from lending.loan_management.doctype.lending_settings.lending_settings import (
	get_final_notice_days,
	get_repossession_notice_days,
)
from lending.loan_management.doctype.loan_repayment.loan_repayment import calculate_amounts
from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
	process_daily_loan_demands,
)
from lending.loan_management.report.ltv_by_loan.ltv_by_loan import execute as ltv_by_loan
from lending.tests.test_utils import (
	create_repayment_entry,
	make_customer,
	make_loan_disbursement_entry,
	master_init,
)
from lending.tests.utils import LendingTestSuite
from lending.vehicle_finance.doctype.loan_vehicle.loan_vehicle import mark_hypothecation_terminated
from lending.vehicle_finance.doctype.loan_vehicle.test_loan_vehicle import (
	APPLICANT,
	assign_vehicles,
	create_valuation,
	create_vehicle,
	make_direct_loan,
	make_loan,
	setup_cv_loan_product,
	setup_vehicle_masters,
)
from lending.vehicle_finance.doctype.vehicle_repossession.vehicle_repossession import (
	get_repossession_costs,
	make_sale,
	release_vehicle,
)
from lending.vehicle_finance.loan_hooks import get_fixed_securities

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


def insert_case_in_yard(vehicle):
	# Taken 30 days ago, in the yard since at ₹300 a night, with a ₹15,000 agency fee: ₹24,000 of
	# costs today. The final notice ran out 13 days ago.
	yard = "_Test Chakan Vehicle Yard"
	if not frappe.db.exists("Supplier", yard):
		frappe.get_doc({"doctype": "Supplier", "supplier_name": yard, "supplier_group": "Vehicle Yard"}).insert()
	case = new_case(
		vehicle,
		notice_date=days_ago(40),
		**repossession(
			police_pre_intimation_date=days_ago(35),
			repossession_date=days_ago(30),
			police_post_intimation_date=days_ago(30),
		),
		yard=yard,
		yard_in_date=days_ago(30),
		parking_rate_per_day=300,
		final_notice_date=days_ago(20),
		final_notice_served_by="Registered Post",
	)
	case.append("costs", {"cost_type": "Agency Fee", "supplier": AGENCY, "amount": 15000})
	case.insert()
	return case


def receive_costs(amount):
	payment = frappe.get_doc(
		{
			"doctype": "Payment Entry",
			"payment_type": "Receive",
			"company": "_Test Company",
			"posting_date": nowdate(),
			"party_type": "Customer",
			"party": APPLICANT,
			"paid_from": "Debtors - _TC",
			"paid_to": "Cash - _TC",
			"paid_amount": amount,
			"received_amount": amount,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
		}
	)
	payment.insert()
	payment.submit()
	return payment.name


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

	def test_revaluation_sets_the_value_of_a_repossessed_vehicle(self):
		loan = frappe.db.get_value("Loan Vehicle", self.vehicle.name, "current_loan")
		make_loan_disbursement_entry(
			loan, 500000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)

		# While financed, the truck keeps its ₹10,00,000 value at sanction
		with self.assertRaisesRegex(frappe.ValidationError, "frozen once it is financed"):
			create_valuation(self.vehicle.name, market_value=700000)

		case = new_case(self.vehicle.name, **repossession())
		case.insert()
		self.assertEqual(flt(case.current_value), 1000000)

		with self.assertRaisesRegex(frappe.ValidationError, "on or after its repossession"):
			create_valuation(self.vehicle.name, market_value=700000, valuation_date=days_ago(3))
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be in the future"):
			create_valuation(self.vehicle.name, market_value=700000, valuation_date=add_days(nowdate(), 1))

		first = create_valuation(self.vehicle.name, market_value=700000, valuation_date=days_ago(2))
		self.assertEqual(first.vehicle_repossession, case.name)
		self.assert_vehicle_value(case, 700000, first.name)

		# The sale and the LTV by Loan report use the new value; a sale needs the final notice served
		frappe.db.set_single_value("Lending Settings", "final_notice_days", 1)
		case.reload()
		case.update({"final_notice_date": days_ago(2), "final_notice_served_by": "Registered Post"})
		case.save()
		sale = frappe.new_doc("Loan Security Sale")
		sale.update({"loan": loan, "reason": "Loan Default"})
		sale.append("items", {"loan_security": self.vehicle.loan_security, "qty": 1})
		sale.insert()
		self.assertEqual(flt(sale.items[0].expected_price), 700000)
		_columns, data = ltv_by_loan({"company": "_Test Company"})
		row = next(row for row in data if row["loan"] == loan)
		self.assertEqual(flt(row["security_value"]), 700000)

		second = create_valuation(self.vehicle.name, market_value=650000, valuation_date=days_ago(1))
		self.assert_vehicle_value(case, 650000, second.name)

		# Cancelling falls back to the earlier valuation, then to the value at sanction
		second.cancel()
		self.assert_vehicle_value(case, 700000, first.name)
		first.cancel()
		self.assert_vehicle_value(case, 1000000, None)

		# The vehicle itself keeps its value and valuation at sanction
		self.assertEqual(
			frappe.db.get_value("Loan Vehicle", self.vehicle.name, ["asset_value", "valuation"]), (1000000, None)
		)

	def test_revaluation_lowers_the_eligible_value_of_a_truck_still_pledged(self):
		# Two new trucks on one assignment: repossessing one leaves the assignment Pledged
		first, second = create_vehicle(), create_vehicle()
		loan = make_direct_loan(500000)
		assign_vehicles(loan.name, [first, second])
		securities = [first.loan_security, second.loan_security]

		new_case(first.name, **repossession()).insert()
		create_valuation(first.name, market_value=600000, valuation_date=days_ago(1))

		# The 85% LTV rule now applies to ₹6,00,000, not to the ₹10,00,000 at sanction
		fixed = get_fixed_securities(securities, loan=loan.name)
		self.assertEqual((fixed[first.loan_security].value, fixed[first.loan_security].eligible), (600000, 510000))
		self.assertEqual(
			(fixed[second.loan_security].value, fixed[second.loan_security].eligible), (1000000, 850000)
		)
		self.assertEqual(get_fixed_securities(securities, applicant=APPLICANT)[first.loan_security].eligible, 510000)

		# A valuation above the value at sanction never lends more than was sanctioned
		create_valuation(first.name, market_value=1200000)
		fixed = get_fixed_securities(securities, loan=loan.name)
		self.assertEqual((fixed[first.loan_security].value, fixed[first.loan_security].eligible), (1200000, 850000))

	def test_vehicle_is_sold_only_after_the_final_notice(self):
		loan = frappe.db.get_value("Loan Vehicle", self.vehicle.name, "current_loan")
		sale = frappe.new_doc("Loan Security Sale")
		sale.update({"loan": loan, "reason": "Loan Default"})
		sale.append("items", {"loan_security": self.vehicle.loan_security, "qty": 1})
		with self.assertRaisesRegex(frappe.ValidationError, "is not repossessed"):
			sale.insert()

		with self.assertRaisesRegex(frappe.ValidationError, "final notice comes after the repossession"):
			new_case(self.vehicle.name, final_notice_date=days_ago(1)).insert()

		case = new_case(self.vehicle.name, **repossession())
		case.insert()
		with self.assertRaisesRegex(frappe.ValidationError, "Serve the final notice"):
			make_sale(case.name)

		case.update({"final_notice_date": days_ago(3), "final_notice_served_by": "Registered Post"})
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be before the Repossession Date"):
			case.save()

		# Served yesterday, so the borrower has seven days from then to repay
		case.reload()
		case.update({"final_notice_date": days_ago(1), "final_notice_served_by": "Registered Post"})
		case.save()
		self.assertEqual(getdate(case.earliest_sale_date), getdate(add_days(nowdate(), 6)))
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be sold before"):
			make_sale(case.name)

		notice = frappe.get_print("Vehicle Repossession", case.name, print_format="Vehicle Final Notice")
		self.assertIn("Final Notice Before Sale", notice)
		self.assertIn(frappe.utils.formatdate(case.earliest_sale_date), notice)

		# A site that never saved the field still gives seven days
		frappe.db.set_single_value("Lending Settings", "final_notice_days", 0)
		self.assertEqual(get_final_notice_days(), 7)

	def test_release_needs_the_dues_and_the_costs_paid(self):
		loan = frappe.db.get_value("Loan Vehicle", self.vehicle.name, "current_loan")
		make_loan_disbursement_entry(
			loan, 500000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		process_daily_loan_demands(posting_date=nowdate(), loan=loan)
		case = insert_case_in_yard(self.vehicle.name)

		# A draft sale still holds the vehicle
		draft = make_sale(case.name)
		with self.assertRaisesRegex(frappe.ValidationError, "Delete the draft Loan Security Sale"):
			release_vehicle(case.name)
		frappe.delete_doc("Loan Security Sale", draft)

		dues = flt(calculate_amounts(loan, nowdate())["payable_amount"], 2)
		self.assertGreater(dues, 0)
		with self.assertRaisesRegex(frappe.ValidationError, "still owes"):
			release_vehicle(case.name)
		create_repayment_entry(loan, nowdate(), dues).submit()

		# The borrower pays the ₹24,000 of costs to the lender, outside the loan
		with self.assertRaisesRegex(frappe.ValidationError, "Set Costs Paid By"):
			release_vehicle(case.name)
		case.reload()
		case.costs_payment_entry = receive_costs(20000)
		case.save()
		with self.assertRaisesRegex(frappe.ValidationError, "less than the repossession costs"):
			release_vehicle(case.name)
		case.reload()
		case.costs_payment_entry = receive_costs(24000)
		case.save()

		with self.assertRaisesRegex(frappe.ValidationError, "cannot be in the future"):
			release_vehicle(case.name, add_days(nowdate(), 1))
		with self.assertRaisesRegex(frappe.ValidationError, "before the Repossession Date"):
			release_vehicle(case.name, days_ago(31))

		release_vehicle(case.name)
		case.reload()
		self.assertEqual((case.status, getdate(case.released_on)), ("Released", getdate(nowdate())))
		self.assertEqual((getdate(case.yard_out_date), flt(case.total_costs)), (getdate(nowdate()), 24000))
		self.assertEqual(frappe.db.get_value("Loan Vehicle", self.vehicle.name, "status"), "Financed")
		assignment = frappe.db.get_value(
			"Pledge", {"loan_security": self.vehicle.loan_security, "parenttype": "Loan Security Assignment"}, "parent"
		)
		self.assertEqual(frappe.db.get_value("Loan Security Assignment", assignment, "status"), "Pledged")

		case.condition_remarks = "Handed back with keys and RC"
		with self.assertRaisesRegex(frappe.ValidationError, "released to the borrower"):
			case.save()

		# If the borrower defaults again, a new case starts from a fresh notice
		new_case(self.vehicle.name).insert()

	def test_sale_deducts_the_costs_and_marks_the_vehicle_sold(self):
		loan = frappe.db.get_value("Loan Vehicle", self.vehicle.name, "current_loan")
		make_loan_disbursement_entry(
			loan, 500000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		case = insert_case_in_yard(self.vehicle.name)

		# ₹15,000 agency fee and ₹9,000 parking come off the proceeds
		sale_name = make_sale(case.name)
		self.assertEqual(make_sale(case.name), sale_name)
		sale = frappe.get_doc("Loan Security Sale", sale_name)
		self.assertEqual(flt(sale.deductions), 24000)

		def submit(deductions):
			sale.reload()
			sale.items[0].update({"sold_qty": 1, "sale_price": 600000})
			sale.deductions = deductions
			sale.submit()

		with self.assertRaisesRegex(frappe.ValidationError, "must include the repossession costs"):
			submit(20000)
		submit(24000)

		self.assertEqual(frappe.db.get_value("Loan Vehicle", self.vehicle.name, "status"), "Sold")
		case.reload()
		self.assertEqual((case.status, case.loan_security_sale), ("Sold", sale.name))
		self.assertEqual((getdate(case.yard_out_date), case.yard_out_by_sale), (getdate(nowdate()), 1))
		self.assertEqual((flt(case.parking_charges), flt(case.total_costs)), (9000, 24000))

		case.condition_remarks = "Rear tyres worn"
		with self.assertRaisesRegex(frappe.ValidationError, "Cancel the sale to change"):
			case.save()
		with self.assertRaisesRegex(frappe.ValidationError, "Only a repossessed vehicle can be released"):
			release_vehicle(case.name)

		# Cancelling the sale gives the case, the vehicle and its assignment back as repossessed
		sale.cancel()
		case.reload()
		self.assertEqual((case.status, case.loan_security_sale, case.yard_out_date), ("Repossessed", None, None))
		self.assertEqual(frappe.db.get_value("Loan Vehicle", self.vehicle.name, "status"), "Repossessed")
		assignment = frappe.db.get_value(
			"Pledge", {"loan_security": self.vehicle.loan_security, "parenttype": "Loan Security Assignment"}, "parent"
		)
		self.assertEqual(frappe.db.get_value("Loan Security Assignment", assignment, "status"), "Repossessed")

		# Once the hypothecation is terminated, the sale stands
		sale = frappe.get_doc("Loan Security Sale", make_sale(case.name))
		submit(24000)
		mark_hypothecation_terminated(self.vehicle.name)
		with self.assertRaisesRegex(frappe.ValidationError, "hypothecation .* is terminated"):
			sale.cancel()

	def test_sale_form_gets_the_costs_up_to_its_date(self):
		# ₹15,000 agency fee plus ₹300 a night since the truck came in 30 days ago
		insert_case_in_yard(self.vehicle.name)

		self.assertEqual(get_repossession_costs([self.vehicle.loan_security], nowdate()), 24000)
		self.assertEqual(get_repossession_costs([self.vehicle.loan_security], add_days(nowdate(), 5)), 25500)
		self.assertEqual(get_repossession_costs(["Test Security 1"], nowdate()), 0)
		self.assertRaises(frappe.ValidationError, get_repossession_costs, [["like", "%"]], nowdate())

	def assert_vehicle_value(self, case, value, valuation):
		self.assertEqual(
			flt(frappe.db.get_value("Loan Security", self.vehicle.loan_security, "original_security_value")),
			value,
		)
		case.reload()
		self.assertEqual((flt(case.current_value), case.latest_valuation), (value, valuation))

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

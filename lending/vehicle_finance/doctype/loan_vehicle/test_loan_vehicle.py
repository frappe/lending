# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from random import randint

import frappe
from frappe.desk.query_report import run
from frappe.utils import add_days, flt, getdate, nowdate

from lending.install import add_vehicle_finance_defaults
from lending.loan_management.doctype.loan_application.loan_application import (
	create_loan_security_assignment,
)
from lending.loan_management.doctype.loan_disbursement.loan_disbursement import (
	get_total_pledged_security_value,
)
from lending.loan_management.doctype.loan_security_assignment.loan_security_assignment import (
	release_loan_security_assignment,
)
from lending.loan_management.doctype.loan_security_shortfall.loan_security_shortfall import (
	check_for_ltv_shortfall,
)
from lending.loan_management.report.ltv_by_loan.ltv_by_loan import execute as ltv_by_loan
from lending.loan_management.report.pledged_collateral.pledged_collateral import (
	execute as pledged_collateral,
)
from lending.loan_management.utils import get_payment_entries_for_bank_clearance
from lending.tests.test_utils import (
	create_loan,
	create_loan_application,
	create_loan_product,
	create_loan_security_price,
	create_loan_security_release,
	create_loan_with_security,
	make_customer,
	make_loan_disbursement_entry,
	master_init,
)
from lending.tests.utils import LendingTestSuite
from lending.vehicle_finance.doctype.loan_vehicle.loan_vehicle import mark_repossessed
from lending.vehicle_finance.doctype.post_disbursal_document.post_disbursal_document import (
	mark_overdue_documents,
	update_status,
)
from lending.vehicle_finance.doctype.vehicle_delivery_order.vehicle_delivery_order import (
	make_delivery_order,
)
from lending.vehicle_finance.loan_hooks import (
	get_loan_vehicles,
	get_vehicle_pledge_values,
	issue_noc,
	pledge_security_query,
)

APPLICANT = "_Test CV Customer"
OTHER_APPLICANT = "_Test CV Other Customer"
PRODUCT = "CV Loan"
DEALER_PAYABLE = "Creditors - _TC"


class TestLoanVehicle(LendingTestSuite):
	def setUp(self):
		master_init()
		make_customer(APPLICANT)
		setup_vehicle_masters()
		setup_cv_loan_product()
		frappe.db.set_single_value("Lending Settings", "block_on_rc_owner_name_mismatch", 0)
		frappe.db.set_single_value("Lending Settings", "issue_noc_on_settled_loans", 0)

	def test_vehicle_creates_loan_security_and_blocks_duplicates(self):
		vehicle = create_vehicle(chassis_number="mat 448 012 a1b2c3d4")

		self.assertEqual(vehicle.chassis_number, "MAT448012A1B2C3D4")
		loan_security = frappe.get_doc("Loan Security", vehicle.loan_security)
		self.assertEqual(loan_security.vehicle, vehicle.name)
		self.assertEqual(loan_security.original_security_value, 1000000)

		self.assertRaises(frappe.ValidationError, create_vehicle, chassis_number=vehicle.chassis_number)

	def test_ltv_rule_caps_loan_amount(self):
		lcv = create_vehicle()
		application = make_application([lcv])
		self.assertEqual(application.maximum_loan_amount, 850000)
		self.assertEqual(application.proposed_pledges[0].haircut, 15)

		hcv = create_vehicle(vehicle_model="_Test Tata Signa 4825", invoice_value=4000000)
		application = make_application([hcv])
		self.assertEqual(application.maximum_loan_amount, 3600000)

		refinance = create_used_vehicle(asset_condition="Refinance")
		self.assertRaises(frappe.ValidationError, make_application, [refinance])

	def test_age_and_valuation_checks_on_approval(self):
		old_vehicle = create_used_vehicle(manufacturing_year=getdate().year - 9)
		create_valuation(old_vehicle.name)
		self.assertRaises(frappe.ValidationError, make_application, [old_vehicle], approve=True)

		used = create_used_vehicle()
		self.assertRaises(frappe.ValidationError, make_application, [used])

		create_valuation(used.name, valuation_date=add_days(nowdate(), -120))
		self.assertRaises(frappe.ValidationError, make_application, [used], approve=True)

		create_valuation(used.name, market_value=600000)
		application = make_application([used], approve=True)
		self.assertEqual(application.maximum_loan_amount, 420000)

	def test_rc_owner_name_mismatch(self):
		used = create_used_vehicle(rc_owner_name="Someone Else Entirely")
		create_valuation(used.name)

		make_application([used], approve=True)

		frappe.db.set_single_value("Lending Settings", "block_on_rc_owner_name_mismatch", 1)
		self.assertRaises(frappe.ValidationError, make_application, [used], approve=True)

	def test_new_vehicle_pledge_disbursement_and_pdd(self):
		vehicle = create_vehicle(chassis_number=None, engine_number=None)
		loan = make_loan([vehicle])

		vehicle.reload()
		self.assertEqual(vehicle.status, "Financed")
		self.assertEqual(vehicle.current_loan, loan.name)

		self.assertRaises(
			frappe.ValidationError, make_application, [vehicle]
		)
		self.assertRaises(
			frappe.ValidationError, make_loan_disbursement_entry, loan.name, 100000, disbursement_date="2026-04-01"
		)

		vehicle.chassis_number = "MAT448012A1B2C3D9"
		vehicle.engine_number = "ENG0001"
		vehicle.save()

		make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		documents = {
			d.document_type: d
			for d in frappe.get_all(
				"Post Disbursal Document",
				filters={"loan": loan.name},
				fields=["document_type", "due_date", "blocks_next_disbursement"],
			)
		}
		self.assertEqual(set(documents), {"RC", "Tax Invoice", "Insurance Policy"})
		self.assertEqual(getdate(documents["RC"].due_date), getdate("2026-04-11"))
		self.assertTrue(documents["RC"].blocks_next_disbursement)

	def test_refinanced_vehicle_owes_the_endorsed_rc(self):
		product = frappe.get_doc("Loan Product", PRODUCT)
		product.append("vehicle_ltv_rules", {"asset_condition": "Refinance", "max_ltv_percent": 65})
		product.save()
		vehicle = create_used_vehicle(asset_condition="Refinance")
		create_valuation(vehicle.name)
		loan = make_loan([vehicle])

		make_loan_disbursement_entry(
			loan.name, 300000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		documents = frappe.get_all("Post Disbursal Document", filters={"loan": loan.name}, pluck="document_type")
		self.assertEqual(set(documents), {"RC", "Insurance Policy"})

		rc = frappe.get_doc("Post Disbursal Document", {"loan": loan.name, "document_type": "RC"})
		rc.update({"file": "/files/rc-endorsed.pdf", "registration_number": vehicle.registration_number})
		rc.hypothecation_endorsed = 1
		rc.save()
		update_status(rc.name, "Received")
		update_status(rc.name, "Verified")
		self.assertEqual(frappe.db.get_value("Loan Vehicle", vehicle.name, "hypothecation_status"), "Endorsed")

	def test_overdue_blocking_pdd_blocks_next_tranche(self):
		vehicle = create_vehicle()
		loan = make_loan([vehicle])
		make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)

		mark_overdue_documents()
		rc = frappe.get_doc("Post Disbursal Document", {"loan": loan.name, "document_type": "RC"})
		self.assertEqual(rc.status, "Overdue")

		self.assertRaises(
			frappe.ValidationError,
			make_loan_disbursement_entry,
			loan.name,
			100000,
			disbursement_date="2026-04-20",
			repayment_start_date="2026-05-05",
		)

		rc.file = "/files/rc.pdf"
		registration_number = f"MH12AB{randint(1000, 9999)}"
		rc.registration_number = registration_number.lower()
		rc.registration_date = "2026-04-10"
		rc.hypothecation_endorsed = 1
		rc.status = "Verified"
		rc.save()

		vehicle.reload()
		self.assertEqual(vehicle.registration_number, registration_number)
		self.assertEqual(vehicle.hypothecation_status, "Endorsed")

		make_loan_disbursement_entry(
			loan.name, 100000, disbursement_date="2026-04-20", repayment_start_date="2026-05-05"
		)

	def test_pdd_status_moves_only_forward(self):
		vehicle = create_vehicle()
		loan = make_loan([vehicle])
		make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		invoice = frappe.get_doc("Post Disbursal Document", {"loan": loan.name, "document_type": "Tax Invoice"})
		insurance = frappe.get_doc(
			"Post Disbursal Document", {"loan": loan.name, "document_type": "Insurance Policy"}
		)

		self.assertRaises(frappe.ValidationError, update_status, invoice.name, "Overdue")
		self.assertRaises(frappe.ValidationError, update_status, invoice.name, "Received")

		invoice.file = "/files/invoice.pdf"
		invoice.save()
		update_status(invoice.name, "Received")
		self.assertEqual(frappe.db.get_value("Post Disbursal Document", invoice.name, "status"), "Received")
		self.assertRaises(frappe.ValidationError, update_status, invoice.name, "Received")

		update_status(insurance.name, "Waived", "Insurer sent the policy to the borrower")
		insurance.reload()
		self.assertEqual(insurance.status, "Waived")
		self.assertEqual(insurance.waiver_reason, "Insurer sent the policy to the borrower")
		self.assertRaises(frappe.ValidationError, update_status, insurance.name, "Verified")

	def test_shortfall_skips_vehicle_only_loans(self):
		vehicle = create_vehicle()
		loan = make_loan([vehicle])
		make_loan_disbursement_entry(
			loan.name, 500000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)

		check_for_ltv_shortfall(None, loan=loan.name, applicant=APPLICANT)

		self.assertFalse(frappe.db.exists("Loan Security Shortfall", {"loan": loan.name}))
		self.assertFalse(
			frappe.db.exists("Loan Security Shortfall", {"applicant": APPLICANT, "status": "Pending"})
		)

	def test_issue_noc_releases_vehicle(self):
		vehicle = create_vehicle()
		loan = make_loan([vehicle])
		frappe.db.set_value("Loan Vehicle", vehicle.name, "hypothecation_status", "Endorsed")

		self.assertRaises(frappe.ValidationError, issue_noc, loan.name)

		loan.db_set("status", "Settled")
		self.assertRaises(frappe.ValidationError, issue_noc, loan.name)

		loan.db_set("status", "Loan Closure Requested")
		self.assertEqual(issue_noc(loan.name), [vehicle.name])

		vehicle.reload()
		loan.reload()
		self.assertEqual(loan.status, "Closed")
		self.assertEqual(vehicle.status, "Released")
		self.assertEqual(vehicle.hypothecation_status, "Termination Requested")
		self.assertEqual(getdate(vehicle.noc_issued_on), getdate())
		self.assertFalse(
			frappe.db.exists("Loan Security Assignment", {"loan": loan.name, "status": "Pledged"})
		)
		self.assertRaises(frappe.ValidationError, issue_noc, loan.name)

		noc = frappe.get_print("Loan Vehicle", vehicle.name, print_format="Vehicle NOC")
		self.assertIn("No Objection Certificate", noc)
		form_35 = frappe.get_print("Loan Vehicle", vehicle.name, print_format="Vehicle Form 35")
		self.assertEqual(form_35.count("FORM 35"), 2)

	def test_reports(self):
		vehicle = create_vehicle()
		loan = make_loan([vehicle])
		make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)

		ageing = run("PDD Ageing", filters={"loan": loan.name, "as_on_date": "2026-05-01"})["result"]
		rc = next(row for row in ageing if row["document_type"] == "RC")
		self.assertEqual(rc["days_overdue"], 20)
		self.assertEqual(rc["bucket"], "0-30")

		portfolio = run("Vehicle Portfolio", filters={"group_by": "Segment"})["result"]
		self.assertTrue(any(row["group"] == "LCV" and row["outstanding_principal"] > 0 for row in portfolio))

		register = run("Hypothecation Register", filters={})["result"]
		self.assertIn(vehicle.name, [row["name"] for row in register])

		age_profile = run("Vehicle Age Profile", filters={})["result"]
		self.assertIn(vehicle.name, [row["name"] for row in age_profile])

	def test_issue_noc_on_settled_loan_follows_setting(self):
		vehicle = create_vehicle()
		loan = make_loan([vehicle])
		loan.db_set("status", "Settled")

		frappe.db.set_single_value("Lending Settings", "issue_noc_on_settled_loans", 1)
		self.assertEqual(issue_noc(loan.name), [vehicle.name])

	def test_direct_assignment_applies_product_ltv(self):
		vehicle = create_vehicle()
		loan = make_direct_loan()

		assignment = frappe.get_doc(
			"Loan Security Assignment", assign_vehicles(loan.name, [vehicle])
		)

		self.assertEqual(assignment.total_security_value, 1000000)
		self.assertEqual(assignment.maximum_loan_value, 850000)
		self.assertEqual(assignment.securities[0].haircut, 15)
		self.assertEqual(frappe.db.get_value("Loan Vehicle", vehicle.name, "status"), "Financed")
		self.assertRaises(frappe.ValidationError, assign_vehicles, loan.name, [vehicle])

	def test_direct_assignment_applies_age_and_valuation_rules(self):
		loan = make_direct_loan()

		old_vehicle = create_used_vehicle(manufacturing_year=getdate().year - 9)
		create_valuation(old_vehicle.name)
		self.assertRaises(frappe.ValidationError, assign_vehicles, loan.name, [old_vehicle])

		stale = create_used_vehicle()
		create_valuation(stale.name, valuation_date=add_days(nowdate(), -120))
		self.assertRaises(frappe.ValidationError, assign_vehicles, loan.name, [stale])

		no_rule = create_used_vehicle(asset_condition="Refinance")
		create_valuation(no_rule.name)
		self.assertRaises(frappe.ValidationError, assign_vehicles, loan.name, [no_rule])

	def test_direct_assignment_applies_vehicle_count(self):
		loan = make_direct_loan()
		assign_vehicles(loan.name, [create_vehicle(), create_vehicle()])

		self.assertRaises(frappe.ValidationError, assign_vehicles, loan.name, [create_vehicle()])

	def test_vehicle_needs_loan_or_application_to_pledge(self):
		vehicle = create_vehicle()

		self.assertRaises(
			frappe.ValidationError,
			create_loan_security_assignment,
			applicant_type="Customer",
			applicant=APPLICANT,
			company="_Test Company",
			securities=[{"loan_security": vehicle.loan_security, "qty": 1}],
		)

	def test_application_takes_security_from_vehicle(self):
		vehicle = create_vehicle()
		other = create_vehicle()

		application = create_loan_application(
			"_Test Company",
			APPLICANT,
			PRODUCT,
			[{"vehicle": vehicle.name, "loan_security": other.loan_security}],
			"Repay Over Number of Periods",
			48,
			do_not_save=True,
		)
		application.save()

		self.assertEqual(application.proposed_pledges[0].loan_security, vehicle.loan_security)

	def test_another_applicants_vehicle_cannot_be_pledged(self):
		make_customer(OTHER_APPLICANT)
		vehicle = create_vehicle(applicant=OTHER_APPLICANT)

		self.assertRaisesRegex(frappe.ValidationError, "not to the applicant", make_application, [vehicle])
		self.assertRaisesRegex(
			frappe.ValidationError, "not to the applicant", assign_vehicles, make_direct_loan().name, [vehicle]
		)

	def test_pledge_values_carry_the_product_haircut(self):
		lcv = create_vehicle()
		hcv = create_vehicle(vehicle_model="_Test Tata Signa 4825", invoice_value=4000000)

		self.assertEqual(
			get_vehicle_pledge_values(lcv.loan_security, PRODUCT),
			{"vehicle": lcv.name, "value": 1000000, "haircut": 15},
		)
		self.assertEqual(get_vehicle_pledge_values(hcv.loan_security, PRODUCT)["haircut"], 10)
		self.assertIsNone(get_vehicle_pledge_values(lcv.loan_security)["haircut"])
		self.assertEqual(get_vehicle_pledge_values(lcv.loan_security, loan=make_direct_loan().name)["haircut"], 15)
		self.assertEqual(get_vehicle_pledge_values("Test Security 1", PRODUCT), {})

	def test_security_search_offers_only_the_applicants_vehicles(self):
		make_customer(OTHER_APPLICANT)
		own = create_vehicle()
		other = create_vehicle(applicant=OTHER_APPLICANT)

		def search(txt):
			filters = {"applicant_type": "Customer", "applicant": APPLICANT}
			return [row[0] for row in pledge_security_query("Loan Security", txt, "name", 0, 20, filters)]

		self.assertEqual(search(own.loan_security), [own.loan_security])
		self.assertEqual(search(other.loan_security), [])
		self.assertIn("Test Security 1", search("Test Security 1"))

		frappe.db.set_value("Loan Security", own.loan_security, "disabled", 1)
		self.assertEqual(search(own.loan_security), [])

		self.assertRaises(
			frappe.ValidationError,
			pledge_security_query,
			"Loan Security",
			other.loan_security,
			"name",
			0,
			20,
			{"applicant_type": "Customer", "applicant": ["is", "set"]},
		)

	def test_approval_checks_use_computed_tenure(self):
		vehicle = create_vehicle()
		application = create_loan_application(
			"_Test Company",
			APPLICANT,
			PRODUCT,
			[{"vehicle": vehicle.name}],
			do_not_save=True,
		)
		application.repayment_method = "Repay Fixed Amount per Period"
		application.repayment_amount = 12000
		application.status = "Approved"

		self.assertRaises(frappe.ValidationError, application.save)

	def test_mixed_collateral_counts_vehicle_value_in_shortfall(self):
		create_loan_security_price(
			"Test Security 1", 500, "Nos", nowdate(), add_days(nowdate(), 1), update_if_existing=True
		)
		vehicle = create_vehicle()
		loan = make_direct_loan(950000)
		create_loan_security_assignment(
			loan=loan.name,
			securities=[
				{"loan_security": vehicle.loan_security, "qty": 1},
				{"loan_security": "Test Security 1", "qty": 400},
			],
		)
		self.assertEqual(get_total_pledged_security_value(loan=loan.name), 950000)

		make_loan_disbursement_entry(
			loan.name, 900000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		check_for_ltv_shortfall(None, loan=loan.name, applicant=APPLICANT)

		self.assertFalse(frappe.db.exists("Loan Security Shortfall", {"loan": loan.name}))

	def test_ltv_by_loan_report_values_vehicles(self):
		create_loan_security_price(
			"Test Security 1", 500, "Nos", nowdate(), add_days(nowdate(), 1), update_if_existing=True
		)
		# Both loans before any pledge, which sets a sanctioned limit that a later loan must fit in
		vehicle_loan = make_direct_loan(850000)
		mixed_loan = make_direct_loan(950000)
		assign_vehicles(vehicle_loan.name, [create_vehicle()])
		make_loan_disbursement_entry(
			vehicle_loan.name, 500000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		create_loan_security_assignment(
			loan=mixed_loan.name,
			securities=[
				{"loan_security": create_vehicle().loan_security, "qty": 1},
				{"loan_security": "Test Security 1", "qty": 400},
			],
		)
		make_loan_disbursement_entry(
			mixed_loan.name, 900000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)

		frappe.db.set_value("Loan Security", "Test Security 1", "sell_ltv", 70)
		_columns, data = ltv_by_loan({"company": "_Test Company"})
		rows = {row["loan"]: row for row in data}

		# ₹9,00,000 against the ₹10,00,000 truck and 400 shares at ₹500
		mixed = rows[mixed_loan.name]
		self.assertEqual(flt(mixed["security_value"]), 1200000)
		self.assertEqual(flt(mixed["allowed_amount"]), 950000)
		self.assertEqual(flt(mixed["current_ltv"]), 75)
		# The sale starts above 70% of the shares plus the truck's ₹8,50,000: ₹9,90,000 of ₹12,00,000
		self.assertEqual(flt(mixed["sell_ltv"]), 82.5)
		self.assertFalse(mixed["missing_price"])

		only_vehicle = rows[vehicle_loan.name]
		self.assertEqual(flt(only_vehicle["security_value"]), 1000000)
		self.assertEqual(flt(only_vehicle["allowed_amount"]), 850000)
		self.assertEqual(flt(only_vehicle["current_ltv"]), 50)
		self.assertIsNone(only_vehicle["sell_ltv"])
		self.assertFalse(only_vehicle["missing_price"])

		_columns, data = ltv_by_loan({"company": "_Test Company", "only_above_ltv": 1})
		self.assertFalse({mixed_loan.name, vehicle_loan.name} & {row["loan"] for row in data})

	def test_pledged_collateral_report_values_vehicles(self):
		create_loan_security_price(
			"Test Security 1", 500, "Nos", nowdate(), add_days(nowdate(), 1), update_if_existing=True
		)
		vehicle = create_vehicle()
		loan = make_direct_loan(950000)
		create_loan_security_assignment(
			loan=loan.name,
			securities=[
				{"loan_security": vehicle.loan_security, "qty": 1},
				{"loan_security": "Test Security 1", "qty": 400},
			],
		)

		# A price saved for the truck before vehicles were refused a price is ignored
		price = frappe.get_doc(
			{
				"doctype": "Loan Security Price",
				"loan_security": vehicle.loan_security,
				"loan_security_price": 1,
				"valid_from": nowdate(),
				"valid_upto": add_days(nowdate(), 1),
			}
		)
		price.flags.ignore_validate = True
		price.insert()
		_columns, data = pledged_collateral({"company": "_Test Company", "loan": loan.name})
		rows = {row["loan_security"]: row for row in data}

		# A new truck invoiced at ₹10,00,000 lends 85%
		truck = rows[vehicle.loan_security]
		self.assertIsNone(truck["price"])
		self.assertIsNone(truck["price_valid_upto"])
		self.assertEqual(flt(truck["value"]), 1000000)
		self.assertEqual(flt(truck["ltv"]), 85)
		self.assertEqual(flt(truck["allowed_amount"]), 850000)

		shares = rows["Test Security 1"]
		self.assertEqual(flt(shares["value"]), 200000)
		self.assertEqual(flt(shares["allowed_amount"]), 100000)

	def test_share_cap_counts_a_vehicle_at_its_pledged_value(self):
		create_loan_security_price(
			"Test Security 1", 500, "Nos", nowdate(), add_days(nowdate(), 1), update_if_existing=True
		)
		loan = make_direct_loan(950000)
		assign_vehicles(loan.name, [create_vehicle()])
		security_type = frappe.db.get_value("Loan Security", "Test Security 1", "loan_security_type")
		frappe.db.set_value("Loan Security Type", security_type, "max_single_security_pct", 50)

		# ₹2,00,000 of shares next to the ₹10,00,000 truck are 16.67% of the collateral
		create_loan_security_assignment(
			loan=loan.name, securities=[{"loan_security": "Test Security 1", "qty": 400}]
		)

		# 2,000 more make ₹12,00,000 of shares, 54.55% of the collateral
		with self.assertRaisesRegex(frappe.ValidationError, "allows at most 50"):
			create_loan_security_assignment(
				loan=loan.name, securities=[{"loan_security": "Test Security 1", "qty": 2000}]
			)

	def test_vehicle_cannot_have_a_market_price(self):
		vehicle = create_vehicle()

		with self.assertRaisesRegex(frappe.ValidationError, "cannot have a market price"):
			create_loan_security_price(vehicle.loan_security, 900000, "Nos", nowdate(), add_days(nowdate(), 1))

		price_update = frappe.get_doc(
			{
				"doctype": "Loan Security Price Update",
				"loan_security_type": "Vehicle",
				"price_date": nowdate(),
				"items": [{"loan_security": vehicle.loan_security, "price": 900000}],
			}
		)
		with self.assertRaisesRegex(frappe.ValidationError, "no market price to update"):
			price_update.insert()

	def test_sale_never_takes_a_vehicle_that_is_not_repossessed(self):
		create_loan_security_price(
			"Test Security 1", 500, "Nos", nowdate(), add_days(nowdate(), 1), update_if_existing=True
		)
		vehicle = create_vehicle()
		loan = make_direct_loan(950000)
		create_loan_security_assignment(
			loan=loan.name,
			securities=[
				{"loan_security": vehicle.loan_security, "qty": 1},
				{"loan_security": "Test Security 1", "qty": 400},
			],
		)
		make_loan_disbursement_entry(
			loan.name, 900000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)

		# Get Items sells the shares, never the truck
		sale = frappe.new_doc("Loan Security Sale")
		sale.loan = loan.name
		sale.reason = "Loan Default"
		sale.prefill_items()
		self.assertEqual([row.loan_security for row in sale.items], ["Test Security 1"])

		# Added by hand, a financed truck is refused; test_vehicle_repossession sells one from its case
		sale.append("items", {"loan_security": vehicle.loan_security, "qty": 1})
		with self.assertRaisesRegex(frappe.ValidationError, "is not repossessed"):
			sale.insert()

	def test_disbursement_pays_the_dealer_through_dealer_payable(self):
		dealer = create_dealer()
		vehicle = create_vehicle(dealer=dealer)
		self.assertEqual(vehicle.dealer_name, dealer)
		loan = make_loan([vehicle])
		order = issue_delivery_order(loan.name)

		# The vehicle's dealer becomes the payee, against its delivery order, without being picked
		disbursement = make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		self.assertEqual((disbursement.payee_type, disbursement.payee), ("Dealer", dealer))
		self.assertEqual(disbursement.delivery_order, order.name)

		credits = {
			row.account: row
			for row in frappe.get_all(
				"GL Entry",
				filters={"voucher_no": disbursement.name, "is_cancelled": 0, "credit": (">", 0)},
				fields=["account", "party_type", "party", "credit"],
			)
		}
		# The dealer is owed the amount net of the upfront broken period interest, and no bank is credited
		self.assertEqual(set(credits), {DEALER_PAYABLE, "Broken Period Interest - _TC"})
		bpi = flt(credits["Broken Period Interest - _TC"].credit)
		self.assertTrue(bpi > 0)
		self.assertEqual(
			(credits[DEALER_PAYABLE].party_type, credits[DEALER_PAYABLE].party), ("Supplier", dealer)
		)
		self.assertEqual(flt(credits[DEALER_PAYABLE].credit, 2), flt(400000 - bpi, 2))

		# The bank pays the dealer later, so bank clearance does not list the disbursement
		bank = frappe.db.get_value("Loan", loan.name, "disbursement_account")
		cleared = get_payment_entries_for_bank_clearance("2026-01-01", "2026-12-31", bank, None, 1, 0)
		self.assertNotIn(disbursement.name, [entry.payment_entry for entry in cleared])

	def test_payee_stays_the_applicant_when_a_vehicle_has_no_dealer(self):
		dealer = create_dealer()
		loan = make_loan([create_vehicle(dealer=dealer), create_vehicle()])

		disbursement = make_loan_disbursement_entry(
			loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		self.assertEqual((disbursement.payee_type, disbursement.payee), ("Applicant", None))

	def test_dealer_payee_must_have_sold_a_vehicle_on_the_loan(self):
		dealer = create_dealer()
		other_dealer = create_dealer("_Test Other Motors")
		loan = make_loan([create_vehicle(dealer=dealer)])

		disbursement = frappe.new_doc("Loan Disbursement")
		disbursement.update(
			{
				"against_loan": loan.name,
				"company": "_Test Company",
				"disbursement_date": "2026-04-01",
				"repayment_start_date": "2026-05-05",
				"disbursed_amount": 400000,
				"cost_center": "Main - _TC",
				"payee_type": "Dealer",
				"payee": other_dealer,
			}
		)
		with self.assertRaisesRegex(frappe.ValidationError, "did not sell a vehicle"):
			disbursement.insert()

	def test_paying_a_dealer_needs_a_dealer_payable_account(self):
		dealer = create_dealer()
		frappe.db.set_value("Loan Product", PRODUCT, "dealer_payable_account", None)
		loan = make_loan([create_vehicle(dealer=dealer)])
		issue_delivery_order(loan.name)

		with self.assertRaisesRegex(frappe.ValidationError, "Set the Dealer Payable Account"):
			make_loan_disbursement_entry(
				loan.name, 400000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
			)

	def test_additional_pledge_cures_mixed_collateral_shortfall(self):
		create_loan_security_price(
			"Test Security 1", 500, "Nos", nowdate(), add_days(nowdate(), 1), update_if_existing=True
		)
		vehicle = create_vehicle()
		loan = make_direct_loan(950000)
		create_loan_security_assignment(
			loan=loan.name,
			securities=[
				{"loan_security": vehicle.loan_security, "qty": 1},
				{"loan_security": "Test Security 1", "qty": 400},
			],
		)
		make_loan_disbursement_entry(
			loan.name, 900000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)

		# The truck covers ₹8,50,000; 400 shares at ₹100 cover ₹20,000 of the remaining ₹50,000
		create_loan_security_price(
			"Test Security 1", 100, "Nos", nowdate(), add_days(nowdate(), 1), update_if_existing=True
		)
		check_for_ltv_shortfall(None, loan=loan.name)
		shortfall = frappe.db.get_value("Loan Security Shortfall", {"loan": loan.name}, "name")
		self.assertEqual(
			flt(frappe.db.get_value("Loan Security Shortfall", shortfall, "shortfall_amount")), 30000
		)

		# The shortfall shows the whole loan against the truck and the shares, as LTV by Loan does
		recorded = frappe.db.get_value(
			"Loan Security Shortfall",
			shortfall,
			["loan_amount", "security_value", "shortfall_percentage"],
			as_dict=True,
		)
		_columns, data = ltv_by_loan({"company": "_Test Company"})
		row = next(row for row in data if row["loan"] == loan.name)
		self.assertEqual(flt(recorded.loan_amount), 900000)
		self.assertEqual(flt(recorded.security_value), 1040000)
		self.assertEqual(flt(row["security_value"]), 1040000)
		self.assertAlmostEqual(flt(recorded.shortfall_percentage), flt(row["current_ltv"]), places=2)

		# 600 more shares cover ₹30,000, which cures the shortfall
		create_loan_security_assignment(
			loan=loan.name, securities=[{"loan_security": "Test Security 1", "qty": 600}]
		)
		self.assertEqual(
			frappe.db.get_value("Loan Security Shortfall", shortfall, "status"), "Completed"
		)

	def test_a_vehicle_left_pledged_covers_its_eligible_value_on_release(self):
		# Each new Dost is invoiced at 10,00,000 and lends 85%, so one left pledged covers 8,50,000
		first, second = create_vehicle(), create_vehicle()
		loan = make_direct_loan(1700000)
		assign_vehicles(loan.name, [first, second])
		make_loan_disbursement_entry(
			loan.name, 800000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		create_loan_security_release(
			APPLICANT, "Customer", [{"loan_security": first.loan_security, "qty": 1}], loan=loan.name
		)

		third, fourth = create_vehicle(), create_vehicle()
		loan = make_direct_loan(1700000)
		assign_vehicles(loan.name, [third, fourth])
		make_loan_disbursement_entry(
			loan.name, 1000000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Maximum loan allowed"):
			create_loan_security_release(
				APPLICANT, "Customer", [{"loan_security": third.loan_security, "qty": 1}], loan=loan.name
			)

	def test_applicant_shortfall_values_a_vehicle_without_a_price(self):
		# A vehicle loan fully covered by its truck, and a term loan drawn on shares pledged without a loan
		vehicle = create_vehicle()
		loan = make_direct_loan(850000)
		assign_vehicles(loan.name, [vehicle])
		make_loan_disbursement_entry(
			loan.name, 850000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)

		create_loan_security_price(
			"Test Security 1", 500, "Nos", nowdate(), add_days(nowdate(), 1), update_if_existing=True
		)
		create_loan_security_assignment(
			applicant_type="Customer",
			applicant=APPLICANT,
			company="_Test Company",
			# ₹30,00,000 at a 50% haircut sanctions ₹15,00,000, enough for both loans
			securities=[{"loan_security": "Test Security 1", "qty": 6000}],
		)
		term_loan = create_loan(
			APPLICANT,
			"Term Loan Product 4",
			500000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2026-05-05",
			posting_date="2026-04-01",
			applicant_type="Customer",
		)
		term_loan.submit()
		make_loan_disbursement_entry(
			term_loan.name, 500000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)

		# 6,000 shares at ₹100 allow ₹3,00,000 and the truck ₹8,50,000, against ₹13,50,000 drawn
		create_loan_security_price(
			"Test Security 1", 100, "Nos", nowdate(), add_days(nowdate(), 1), update_if_existing=True
		)
		check_for_ltv_shortfall(None, applicant=APPLICANT)

		shortfall = frappe.get_doc(
			"Loan Security Shortfall", {"applicant": APPLICANT, "loan": ("is", "not set")}
		)
		self.assertEqual(flt(shortfall.shortfall_amount), 200000)
		# The truck has a value, not a missing price, so the margin call is not held back
		self.assertFalse(shortfall.missing_price)
		# ₹13,50,000 drawn against ₹6,00,000 of shares and the ₹10,00,000 truck
		self.assertEqual(flt(shortfall.shortfall_percentage, 3), 84.375)

	def test_repossessing_one_vehicle_keeps_other_pledges(self):
		first, second = create_vehicle(), create_vehicle()
		loan = make_direct_loan()
		assignment = assign_vehicles(loan.name, [first, second])

		mark_repossessed(first.name)
		self.assertEqual(frappe.db.get_value("Loan Security Assignment", assignment, "status"), "Pledged")
		self.assertIn(second.name, get_loan_vehicles(loan.name))

		mark_repossessed(second.name)
		self.assertEqual(frappe.db.get_value("Loan Security Assignment", assignment, "status"), "Repossessed")

	def test_cancelling_noc_release_restores_vehicle(self):
		vehicle = create_vehicle()
		loan = make_loan([vehicle])
		frappe.db.set_value("Loan Vehicle", vehicle.name, "hypothecation_status", "Endorsed")
		loan.db_set("status", "Loan Closure Requested")
		issue_noc(loan.name)

		frappe.get_doc("Loan Security Release", {"loan": loan.name, "docstatus": 1}).cancel()

		vehicle.reload()
		self.assertEqual(vehicle.status, "Financed")
		self.assertEqual(vehicle.hypothecation_status, "Endorsed")
		self.assertFalse(vehicle.noc_issued_on)
		self.assertTrue(
			frappe.db.exists("Loan Security Assignment", {"loan": loan.name, "status": "Pledged"})
		)

	def test_cancelling_first_tranche_keeps_documents(self):
		vehicle = create_vehicle()
		loan = make_loan([vehicle])
		first = make_loan_disbursement_entry(
			loan.name, 300000, disbursement_date="2026-04-01", repayment_start_date="2026-05-05"
		)
		frappe.db.set_value("Post Disbursal Document", {"loan": loan.name}, "blocks_next_disbursement", 0)
		second = make_loan_disbursement_entry(
			loan.name, 200000, disbursement_date="2026-04-02", repayment_start_date="2026-05-05"
		)

		first.cancel()

		documents = frappe.get_all(
			"Post Disbursal Document", filters={"loan": loan.name}, pluck="loan_disbursement"
		)
		self.assertEqual(len(documents), 3)
		self.assertEqual(set(documents), {second.name})

	def test_fixed_security_value_comes_from_own_pledges(self):
		security = create_fixed_security()
		first_loan, second_loan = make_direct_loan(), make_direct_loan()
		frappe.db.set_value("Loan Security", security, "haircut", 50)
		create_loan_security_assignment(loan=first_loan.name, securities=[{"loan_security": security, "qty": 2}])
		frappe.db.set_value("Loan Security", security, "haircut", 20)
		create_loan_security_assignment(loan=second_loan.name, securities=[{"loan_security": security, "qty": 2}])

		self.assertEqual(get_total_pledged_security_value(loan=first_loan.name), 100000)
		self.assertEqual(get_total_pledged_security_value(loan=second_loan.name), 160000)

	def test_cancelling_release_keeps_earlier_released_assignment(self):
		security = create_fixed_security()
		loan = make_direct_loan()
		assign_vehicles(loan.name, [create_vehicle()])

		pledge = [{"loan_security": security, "qty": 1}]
		first = create_loan_security_assignment(loan=loan.name, securities=pledge)
		release_loan_security_assignment(first)

		create_loan_security_assignment(loan=loan.name, securities=pledge)
		create_loan_security_release(APPLICANT, "Customer", pledge, loan=loan.name).cancel()

		self.assertEqual(frappe.db.get_value("Loan Security Assignment", first, "status"), "Released")

	def test_direct_assignment_checks_maturity_for_fixed_amount_loans(self):
		loan = create_loan(
			APPLICANT,
			PRODUCT,
			850000,
			"Repay Fixed Amount per Period",
			monthly_repayment_amount=12000,
			repayment_start_date="2026-05-05",
			posting_date="2026-04-01",
		)
		loan.submit()

		self.assertRaises(frappe.ValidationError, assign_vehicles, loan.name, [create_vehicle()])

	def test_reports_return_all_rows(self):
		vehicles = [create_vehicle() for _ in range(21)]
		for vehicle in vehicles:
			vehicle.db_set({"status": "Financed", "hypothecated_to": "_Test Company"})

		register = {row["name"] for row in run("Hypothecation Register", filters={})["result"]}
		self.assertTrue({vehicle.name for vehicle in vehicles} <= register)

	def test_assignment_cancel_reverts_vehicle(self):
		vehicle = create_vehicle()
		loan = make_loan([vehicle])

		frappe.get_doc("Loan Security Assignment", {"loan": loan.name}).cancel()

		vehicle.reload()
		self.assertEqual(vehicle.status, "Proposed")
		self.assertFalse(vehicle.current_loan)


def setup_vehicle_masters():
	for make in ("_Test Tata", "_Test Ashok Leyland"):
		if not frappe.db.exists("Vehicle Make", make):
			frappe.get_doc({"doctype": "Vehicle Make", "make_name": make}).insert()

	for make, model, segment in (
		("_Test Ashok Leyland", "Dost", "LCV"),
		("_Test Tata", "Signa 4825", "HCV"),
	):
		if not frappe.db.exists("Vehicle Model", f"{make} {model}"):
			frappe.get_doc(
				{"doctype": "Vehicle Model", "make": make, "model_name": model, "segment": segment}
			).insert()


def setup_cv_loan_product():
	product = create_loan_product(PRODUCT, PRODUCT, 5000000, 14)
	product.max_vehicles_per_loan = 2
	product.valuation_validity_days = 90
	product.set(
		"vehicle_ltv_rules",
		[
			{"asset_condition": "New", "max_ltv_percent": 85, "max_age_at_sanction_years": 1, "max_age_at_maturity_years": 10},
			{"asset_condition": "New", "segment": "HCV", "max_ltv_percent": 90},
			{"asset_condition": "Used", "max_ltv_percent": 70, "max_age_at_sanction_years": 8, "max_age_at_maturity_years": 12},
		],
	)
	product.set(
		"pdd_requirements",
		[
			{"document_type": "RC", "due_in_days": 10, "blocks_next_disbursement": 1},
			{"document_type": "Tax Invoice", "asset_condition": "New", "due_in_days": 15},
			{"document_type": "Insurance Policy", "due_in_days": 15},
		],
	)
	product.save()


def unique_suffix():
	return frappe.generate_hash(length=8).upper()


def create_vehicle(**kwargs):
	today = getdate()
	values = {
		"doctype": "Loan Vehicle",
		"vehicle_model": "_Test Ashok Leyland Dost",
		"asset_condition": "New",
		"loan_security_type": "Vehicle",
		"chassis_number": f"MAT448012{unique_suffix()}",
		"engine_number": f"ENG{unique_suffix()}",
		"manufacturing_month": "January",
		"manufacturing_year": today.year,
		"applicant_type": "Customer",
		"applicant": APPLICANT,
		"invoice_value": 1000000,
	}
	values.update(kwargs)
	return frappe.get_doc(values).insert()


def create_used_vehicle(**kwargs):
	values = {
		"asset_condition": "Used",
		"registration_number": f"MH12CD{randint(1000, 9999)}",
		"rc_copy": "/files/rc.pdf",
		"manufacturing_year": getdate().year - 3,
		"invoice_value": 0,
	}
	values.update(kwargs)
	return create_vehicle(**values)


def create_valuation(vehicle, market_value=500000, valuation_date=None):
	valuation = frappe.get_doc(
		{
			"doctype": "Vehicle Valuation",
			"vehicle": vehicle,
			"valuation_date": valuation_date or nowdate(),
			"market_value": market_value,
		}
	)
	valuation.insert()
	valuation.submit()
	return valuation


def make_application(vehicles, approve=False):
	application = create_loan_application(
		"_Test Company",
		APPLICANT,
		PRODUCT,
		[{"vehicle": vehicle.name} for vehicle in vehicles],
		"Repay Over Number of Periods",
		48,
		do_not_save=True,
	)
	application.status = "Approved" if approve else "Open"
	application.save()
	return application


def make_loan(vehicles):
	application = make_application(vehicles, approve=True)
	application.submit()
	create_loan_security_assignment(application.name)

	loan = create_loan_with_security(
		APPLICANT,
		PRODUCT,
		"Repay Over Number of Periods",
		48,
		application.name,
		posting_date="2026-04-01",
		repayment_start_date="2026-05-05",
	)
	loan.submit()
	return loan


def make_direct_loan(loan_amount=850000):
	loan = create_loan(
		APPLICANT,
		PRODUCT,
		loan_amount,
		"Repay Over Number of Periods",
		48,
		repayment_start_date="2026-05-05",
		posting_date="2026-04-01",
	)
	loan.submit()
	return loan


def assign_vehicles(loan, vehicles):
	return create_loan_security_assignment(
		loan=loan,
		securities=[{"loan_security": vehicle.loan_security, "qty": 1} for vehicle in vehicles],
	)


def create_dealer(name="_Test Concorde Motors"):
	add_vehicle_finance_defaults()
	frappe.db.set_value("Loan Product", PRODUCT, "dealer_payable_account", DEALER_PAYABLE)
	if not frappe.db.exists("Supplier", name):
		frappe.get_doc({"doctype": "Supplier", "supplier_name": name, "supplier_group": "Vehicle Dealer"}).insert()
	return name


def issue_delivery_order(loan, posting_date="2026-03-31", **values):
	order = make_delivery_order(loan)
	order.posting_date = posting_date
	order.update(values)
	order.insert()
	order.submit()
	return order


def create_fixed_security():
	if not frappe.db.exists("Loan Security Type", "_Test Fixed Deposit"):
		frappe.get_doc(
			{
				"doctype": "Loan Security Type",
				"loan_security_type": "_Test Fixed Deposit",
				"valuation_method": "Fixed Valuation",
			}
		).insert()

	return frappe.get_doc(
		{
			"doctype": "Loan Security",
			"loan_security_code": f"_Test FD {unique_suffix()}",
			"loan_security_name": "_Test FD",
			"loan_security_type": "_Test Fixed Deposit",
			"original_security_value": 100000,
		}
	).insert().name

# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe

from erpnext.setup.doctype.employee.test_employee import make_employee

from lending.loan_management.doctype.loan_application.loan_application import (
	create_loan,
	get_instalment_count,
)
from lending.tests.test_utils import (
	create_loan_product,
	make_customer,
	make_loan_disbursement_entry,
	set_product_charges,
)
from lending.tests.utils import LendingTestSuite


class TestLoanApplication(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		create_loan_product(
			"Home Loan",
			"Home Loan",
			500000,
			9.2,
			0,
			1,
			0,
			repayment_schedule_type="Monthly as per repayment start date",
		)
		cls.applicant = make_employee("kate_loan@loan.com", "_Test Company")
		cls.create_loan_application()

	@classmethod
	def create_loan_application(cls):
		loan_application = frappe.new_doc("Loan Application")
		loan_application.update(
			{
				"applicant": cls.applicant,
				"loan_product": "Home Loan",
				"rate_of_interest": 9.2,
				"loan_amount": 250000,
				"repayment_method": "Repay Over Number of Periods",
				"repayment_periods": 18,
				"company": "_Test Company",
				"applicant_type": "Employee",
				"applicant_email_address": "lending@example.com",
				"applicant_phone_number": "+91-9102837465",
			}
		)
		loan_application.insert()

	def test_loan_totals(self):
		loan_application = frappe.get_doc("Loan Application", {"applicant": self.applicant})

		self.assertEqual(loan_application.total_payable_interest, 18601.44)
		self.assertEqual(loan_application.total_payable_amount, 268601.44)
		self.assertEqual(loan_application.repayment_amount, 14923)

		loan_application.repayment_periods = 24
		loan_application.save()
		loan_application.reload()

		self.assertEqual(loan_application.total_payable_interest, 24657.48)
		self.assertEqual(loan_application.total_payable_amount, 274657.48)
		self.assertEqual(loan_application.repayment_amount, 11445)

	def test_approve_submitted_loan_application(self):
		application = frappe.get_doc("Loan Application", {"applicant": self.applicant})
		application.status = "Open"
		application.submit()

		application.status = "Approved"
		application.save()
		application.reload()

		self.assertEqual(application.docstatus, 1)
		self.assertEqual(application.status, "Approved")

	def test_status_cannot_change_after_loan_is_created(self):
		make_customer("_Test Loan Customer")
		application = frappe.get_doc("Loan Application", {"applicant": self.applicant})
		application.applicant_type = "Customer"
		application.applicant = "_Test Loan Customer"
		application.status = "Approved"
		application.save()
		application.submit()

		loan = create_loan(application.name)
		loan.save()

		application.status = "Rejected"
		with self.assertRaisesRegex(frappe.ValidationError, "already created"):
			application.save()

	def test_instalment_count_for_repayment_frequency(self):
		for months, frequency, expected in (
			(12, "Monthly", 12),
			(12, "Bi-Weekly", 26),
			(12, "Weekly", 52),
			(12, "Quarterly", 4),
			(18, "Bi-Weekly", 39),
			(10, "Bi-Weekly", 22),
		):
			self.assertEqual(get_instalment_count(months, frequency), expected, f"{months} {frequency}")

	def test_tenure_in_months_becomes_instalments_for_bi_weekly_loan(self):
		loan_application = frappe.get_doc("Loan Application", {"applicant": self.applicant})
		loan_application.repayment_periods = 12
		loan_application.repayment_frequency = "Bi-Weekly"
		loan_application.status = "Approved"
		loan_application.save()
		loan_application.submit()

		self.assertLess(loan_application.repayment_amount, 14923)

		loan = create_loan(loan_application.name)
		self.assertEqual(loan.repayment_frequency, "Bi-Weekly")
		self.assertEqual(loan.repayment_periods, 26)
		loan.repayment_start_date = "2026-01-15"
		loan.posting_date = "2026-01-01"
		loan.save()
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2026-01-01", repayment_start_date="2026-01-15"
		)

		schedule = frappe.get_doc("Loan Repayment Schedule", {"loan": loan.name, "status": "Active"})
		self.assertEqual(len(schedule.repayment_schedule), 26)
		self.assertEqual(schedule.repayment_schedule[-1].payment_date.isoformat(), "2026-12-31")

	def test_monthly_loan_keeps_tenure_in_months(self):
		loan_application = frappe.get_doc("Loan Application", {"applicant": self.applicant})
		loan_application.status = "Approved"
		loan_application.save()
		loan_application.submit()

		loan = create_loan(loan_application.name)
		self.assertEqual(loan.repayment_periods, 18)

	def test_fixed_amount_method_resets_repayment_frequency(self):
		loan_application = frappe.get_doc("Loan Application", {"applicant": self.applicant})
		loan_application.repayment_frequency = "Bi-Weekly"
		loan_application.repayment_method = "Repay Fixed Amount per Period"
		loan_application.repayment_amount = 15000
		loan_application.save()

		self.assertEqual(loan_application.repayment_frequency, "Monthly")

	def test_create_loan_only_from_approved_application(self):
		application = frappe.get_doc("Loan Application", {"applicant": self.applicant})
		application.status = "Open"
		application.submit()

		with self.assertRaisesRegex(frappe.ValidationError, "status=Approved"):
			create_loan(application.name)

		application.db_set("status", "Approved")
		loan = create_loan(application.name)
		application.db_set("status", "Rejected")
		with self.assertRaisesRegex(frappe.ValidationError, "not Approved"):
			loan.save()

		application.db_set("status", "Approved")
		loan = create_loan(application.name)
		loan.save()
		self.assertEqual(loan.loan_application, application.name)

	def test_repayment_amount_just_above_interest(self):
		loan_application = frappe.get_doc("Loan Application", {"applicant": self.applicant})
		loan_application.repayment_method = "Repay Fixed Amount per Period"
		loan_application.repayment_amount = 1916.9
		loan_application.save()

		self.assertEqual(loan_application.repayment_periods, 1181)
		self.assertEqual(loan_application.total_payable_interest, 2012441.92)
		self.assertEqual(loan_application.total_payable_amount, 2262441.92)

	def test_repayment_amount_equal_to_interest_is_refused(self):
		loan_application = frappe.get_doc("Loan Application", {"applicant": self.applicant})
		loan_application.repayment_method = "Repay Fixed Amount per Period"
		loan_application.repayment_amount = 1916.67

		with self.assertRaisesRegex(frappe.ValidationError, "increase the Repayment Amount"):
			loan_application.save()

	def test_product_charges_on_loan_from_application(self):
		make_customer("_Test Loan Customer")
		set_product_charges("Home Loan")
		template = frappe.get_doc("Loan Application", {"applicant": self.applicant})

		# charges are billed to a customer, so a loan to an employee gets none
		for applicant_type, applicant, charges in (
			("Customer", "_Test Loan Customer", [("Processing Fee", 1500), ("Documentation Charge", 3750)]),
			("Employee", self.applicant, []),
		):
			application = frappe.copy_doc(template)
			application.applicant_type = applicant_type
			application.applicant = applicant
			application.status = "Approved"
			application.submit()

			loan = create_loan(application.name)
			loan.save()

			self.assertEqual([(d.charge, d.amount) for d in loan.loan_charges], charges, applicant_type)

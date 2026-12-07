# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.query_builder import DocType
from frappe.query_builder import functions as fn
from frappe.utils import add_days, add_months, date_diff, flt, get_datetime, getdate, nowdate

from lending.loan_management.doctype.loan_repayment.loan_repayment import (
	calculate_amounts,
	get_amounts,
	init_amounts,
	post_bulk_payments,
)
from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
	process_daily_loan_demands,
)
from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
	process_loan_interest_accrual_for_loans,
)
from lending.patches.v16_0 import close_schedules_of_v15_closed_loans as v15_closed_loans_patch
from lending.tests.test_utils import (
	create_demand_offset_order,
	create_loan,
	create_loan_partner,
	create_repayment_entry,
	make_loan_disbursement_entry,
	set_loan_accrual_frequency,
)
from lending.tests.utils import LendingTestSuite


class TestLoanRepayment(LendingTestSuite):
	applicant2 = "_Test Loan Customer"

	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

	def test_in_between_payments(self):
		posting_date = get_datetime("2024-04-18")
		repayment_start_date = get_datetime("2024-05-05")
		loan_a = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			4,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loan_b = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			4,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loans = [loan_a, loan_b]
		for loan in loans:
			loan.submit()
			make_loan_disbursement_entry(
				loan.name,
				loan.loan_amount,
				disbursement_date=posting_date,
				repayment_start_date=repayment_start_date,
			)
			process_loan_interest_accrual_for_loans(
				loan=loan.name, posting_date=add_months(posting_date, 4), company="_Test Company"
			)
			process_daily_loan_demands(loan=loan.name, posting_date=add_months(repayment_start_date, 4))

		create_repayment_entry(
			loan=loan_a.name, value_date=repayment_start_date, paid_amount=178025
		).submit()
		create_repayment_entry(
			loan=loan_a.name, value_date=add_months(repayment_start_date, 2), paid_amount=178025
		).submit()
		create_repayment_entry(
			loan=loan_a.name,
			value_date=add_months(repayment_start_date, 1),
			paid_amount=178025,
		).submit()

		create_repayment_entry(
			loan=loan_b.name, value_date=repayment_start_date, paid_amount=178025
		).submit()
		create_repayment_entry(
			loan=loan_b.name, value_date=add_months(repayment_start_date, 1), paid_amount=178025
		).submit()
		create_repayment_entry(
			loan=loan_b.name, value_date=add_months(repayment_start_date, 2), paid_amount=178025
		).submit()

		dates = [add_months(repayment_start_date, i) for i in range(3)]
		for date in dates:
			repayment_a = frappe.get_doc(
				"Loan Repayment", {"docstatus": 1, "against_loan": loan_a.name, "value_date": date}
			)
			repayment_b = frappe.get_doc(
				"Loan Repayment", {"docstatus": 1, "against_loan": loan_b.name, "value_date": date}
			)

			self.assertEqual(repayment_a.principal_amount_paid, repayment_b.principal_amount_paid)
			self.assertEqual(repayment_a.pending_principal_amount, repayment_b.pending_principal_amount)
			self.assertEqual(repayment_a.interest_payable, repayment_b.interest_payable)

	def test_in_between_cancellations(self):
		loan_a = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			4,
			applicant_type="Customer",
			repayment_start_date="2024-05-05",
			posting_date="2024-04-18",
			rate_of_interest=23,
		)

		loan_b = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			4,
			applicant_type="Customer",
			repayment_start_date="2024-05-05",
			posting_date="2024-04-18",
			rate_of_interest=23,
		)

		loans = [loan_a, loan_b]
		for loan in loans:
			loan.submit()
			make_loan_disbursement_entry(
				loan.name,
				loan.loan_amount,
				disbursement_date="2024-04-18",
				repayment_start_date="2024-05-05",
			)
			process_loan_interest_accrual_for_loans(
				loan=loan.name, posting_date=add_months("2024-05-05", 4), company="_Test Company"
			)
			process_daily_loan_demands(loan=loan.name, posting_date=add_months("2024-05-05", 4))

		create_repayment_entry(loan=loan_a.name, value_date="2024-05-05", paid_amount=178025).submit()
		entry_to_be_deleted = create_repayment_entry(
			loan=loan_a.name,
			value_date=add_months("2024-05-05", 1),
			paid_amount=178025,
		)
		entry_to_be_deleted.submit()
		create_repayment_entry(
			loan=loan_a.name, value_date=add_months("2024-05-05", 2), paid_amount=178025
		).submit()
		entry_to_be_deleted.load_from_db()
		entry_to_be_deleted.cancel()

		create_repayment_entry(loan=loan_b.name, value_date="2024-05-05", paid_amount=178025).submit()
		create_repayment_entry(
			loan=loan_b.name, value_date=add_months("2024-05-05", 2), paid_amount=178025
		).submit()

		dates = [add_months("2024-05-05", i) for i in [0, 2]]
		for date in dates:
			repayment_a = frappe.get_doc(
				"Loan Repayment", {"docstatus": 1, "against_loan": loan_a.name, "value_date": date}
			)
			repayment_b = frappe.get_doc(
				"Loan Repayment", {"docstatus": 1, "against_loan": loan_b.name, "value_date": date}
			)

			self.assertEqual(repayment_a.interest_payable, repayment_b.interest_payable)

	def test_cancelled_penalties_on_timely_backdated_repayment(self):
		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date="2024-05-05",
			posting_date="2024-04-18",
			rate_of_interest=23,
			penalty_charges_rate=12,
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2024-04-18",
			repayment_start_date="2024-05-05",
		)
		process_daily_loan_demands(loan=loan.name, posting_date="2024-05-05")
		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date=add_days("2024-05-05", 6), company="_Test Company"
		)

		LoanInterestAccrual = DocType("Loan Interest Accrual")

		penal_interest = (
			frappe.qb.from_(LoanInterestAccrual)
			.select(fn.Sum(LoanInterestAccrual.interest_amount))
			.where(
				(LoanInterestAccrual.loan == loan.name)
				& (LoanInterestAccrual.interest_type == "Penal Interest")
				& (LoanInterestAccrual.docstatus == 1)
			)
		).run()[0][0]

		self.assertGreater(penal_interest, 0)
		create_repayment_entry(loan=loan.name, value_date="2024-05-05", paid_amount=178025).submit()

		penal_interest = (
			frappe.qb.from_(LoanInterestAccrual)
			.select(fn.Sum(LoanInterestAccrual.interest_amount))
			.where(
				(LoanInterestAccrual.loan == loan.name)
				& (LoanInterestAccrual.interest_type == "Penal Interest")
				& (LoanInterestAccrual.docstatus == 1)
			)
		).run()[0][0]

		self.assertEqual(penal_interest, None)

	def test_demand_generation_upon_pre_payment(self):
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			22,
			repayment_start_date="2024-09-16",
			posting_date="2024-08-16",
			rate_of_interest=8.5,
			applicant_type="Customer",
		)

		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-08-16", repayment_start_date="2024-09-16"
		)

		process_loan_interest_accrual_for_loans(
			posting_date="2024-08-31", loan=loan.name, company="_Test Company"
		)

		amounts = get_amounts(init_amounts(), loan.name, "2024-09-01")

		repayment_entry = create_repayment_entry(
			loan.name,
			"2024-09-01",
			amounts["pending_principal_amount"] + amounts["unbooked_interest"],
			repayment_type="Pre Payment",
		)
		repayment_entry.submit()

		generated_demands = frappe.db.get_all(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 1},
			pluck="demand_amount",
			order_by="demand_amount",
		)
		self.assertEqual(
			generated_demands, [amounts["unbooked_interest"], amounts["pending_principal_amount"]]
		)
		loan.load_from_db()
		self.assertEqual(loan.status, "Closed")

	def test_prepayments_before_first_emi_keep_deferred_repayment_start_date(self):
		for repayment_type, amount in (("Pre Payment", 3000), ("Advance Payment", 750)):
			loan = create_loan(
				"_Test Customer 1",
				"Term Loan Product 1",
				9000,
				"Repay Fixed Amount per Period",
				monthly_repayment_amount=750,
				repayment_start_date="2027-02-28",
				posting_date="2026-10-21",
				rate_of_interest=0,
				applicant_type="Customer",
			)
			loan.submit()
			make_loan_disbursement_entry(
				loan.name, loan.loan_amount, disbursement_date="2026-10-21", repayment_start_date="2027-02-28"
			)

			create_repayment_entry(loan.name, "2026-10-21", amount, repayment_type=repayment_type).submit()
			create_repayment_entry(loan.name, "2026-10-22", amount, repayment_type=repayment_type).submit()

			schedule = frappe.db.get_value(
				"Loan Repayment Schedule", {"loan": loan.name, "status": "Active"}, "name"
			)
			emi_dates = frappe.db.get_all(
				"Repayment Schedule",
				{"parent": schedule, "principal_amount": (">", 0)},
				pluck="payment_date",
				order_by="payment_date",
			)

			self.assertEqual(getdate(emi_dates[0]), getdate("2027-02-28"), repayment_type)

	def test_correct_generation_and_cancellation_of_demands_and_accruals(self):
		set_loan_accrual_frequency(
			"Daily"
		)  # just cuz daily accruals and daily normal accruals together look more pleasing to the eye
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 2",
			100000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2024-09-01",
			posting_date="2024-08-16",
			rate_of_interest=12,
			applicant_type="Customer",
			penalty_charges_rate=12,
		)

		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-08-16", repayment_start_date="2024-09-01"
		)

		process_loan_interest_accrual_for_loans(posting_date="2024-09-01", loan=loan.name)
		process_daily_loan_demands(posting_date="2024-09-16", loan=loan.name)
		process_loan_interest_accrual_for_loans(posting_date="2024-10-01", loan=loan.name)

		payable_amount = get_amounts(init_amounts(), loan.name, "2024-09-01")["payable_amount"]

		accrual_dates = [
			get_datetime(add_days("2024-09-01", i))
			for i in range(date_diff("2024-10-01", "2024-09-01") + 1)
		]  # one month's worth of dates. This is to cover the time period for the generated (and subsequently cancelled) demands

		demand_dates = [
			get_datetime(add_days(add_days("2024-09-01", i), 1))
			for i in range(date_diff("2024-10-01", "2024-09-01") + 1)
		]

		generated_penal_demands = frappe.db.get_all(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 1, "demand_type": "Penalty"},
			pluck="demand_date",
			order_by="demand_date ASC",
		)
		generated_additional_demands = frappe.db.get_all(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 1, "demand_type": "Additional Interest"},
			pluck="demand_date",
			order_by="demand_date ASC",
		)
		generated_penal_accruals = frappe.db.get_all(
			"Loan Interest Accrual",
			{"loan": loan.name, "docstatus": 1, "interest_type": "Penal Interest"},
			pluck="posting_date",
			order_by="posting_date ASC",
		)

		# Below checks if the penal accruals and penalty and additional interests are happening from "2024-09-01" to "2024-10-01"
		for idx, generated_penal_demand in enumerate(generated_penal_demands):
			self.assertEqual(demand_dates[idx], generated_penal_demand)
		for idx, generated_additional_demand in enumerate(generated_additional_demands):
			self.assertEqual(demand_dates[idx], generated_additional_demand)
		for idx, generated_penal_accrual in enumerate(generated_penal_accruals):
			self.assertEqual(accrual_dates[idx], generated_penal_accrual)

		repayment_entry = create_repayment_entry(
			loan.name, "2024-09-01", payable_amount, repayment_type="Normal Repayment"
		)
		repayment_entry.submit()

		generated_penal_demands = frappe.db.get_all(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 2, "demand_type": "Penalty"},
			pluck="demand_date",
			order_by="demand_date ASC",
		)
		generated_additional_demands = frappe.db.get_all(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 2, "demand_type": "Additional Interest"},
			pluck="demand_date",
			order_by="demand_date ASC",
		)
		generated_penal_accruals = frappe.db.get_all(
			"Loan Interest Accrual",
			{"loan": loan.name, "docstatus": 2, "interest_type": "Penal Interest"},
			pluck="posting_date",
			order_by="posting_date ASC",
		)

		for idx, generated_penal_demand in enumerate(generated_penal_demands):
			self.assertEqual(demand_dates[idx], generated_penal_demand)
		for idx, generated_additional_demand in enumerate(generated_additional_demands):
			self.assertEqual(demand_dates[idx], generated_additional_demand)
		for idx, generated_penal_accrual in enumerate(generated_penal_accruals):
			self.assertEqual(accrual_dates[idx], generated_penal_accrual)

	def test_backdated_correct_demand_amounts(self):
		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			500000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2025-05-05",
			posting_date="2025-04-11",
			applicant_type="Customer",
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name,
			500000,
			repayment_start_date="2025-05-05",
			disbursement_date="2025-04-11",
		)
		process_loan_interest_accrual_for_loans(
			posting_date="2025-06-05", loan=loan.name, company="_Test Company"
		)
		process_daily_loan_demands(posting_date="2025-06-05", loan=loan.name)

		payable_amount = calculate_amounts(against_loan=loan.name, posting_date="2025-05-05")[
			"payable_amount"
		]
		repayment1 = create_repayment_entry(
			loan=loan.name, value_date="2025-05-05", paid_amount=payable_amount
		)
		repayment1.submit()

		demands = frappe.get_all(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 1},
			["demand_amount", "outstanding_amount", "paid_amount", "demand_date"],
		)
		for demand in demands:
			if demand.demand_date > get_datetime("2025-05-05"):
				self.assertEqual(demand.outstanding_amount, demand.demand_amount)
				self.assertEqual(demand.paid_amount, 0)
			else:
				self.assertEqual(demand.outstanding_amount, 0)
				self.assertEqual(demand.paid_amount, demand.demand_amount)

		payable_amount = calculate_amounts(against_loan=loan.name, posting_date="2025-06-05")[
			"payable_amount"
		]
		repayment2 = create_repayment_entry(
			loan=loan.name, value_date="2025-06-05", paid_amount=payable_amount
		)
		repayment2.submit()

		demands = frappe.get_all(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 1},
			["demand_amount", "outstanding_amount", "paid_amount", "demand_date"],
		)
		for demand in demands:
			self.assertEqual(demand.outstanding_amount, 0)
			self.assertEqual(demand.paid_amount, demand.demand_amount)

		repayment1.cancel()
		demands = frappe.get_all(
			"Loan Demand",
			{"loan": loan.name, "docstatus": 1},
			["demand_amount", "outstanding_amount", "paid_amount", "demand_date"],
		)
		for demand in demands:
			if demand.demand_date > get_datetime("2025-05-05"):
				self.assertEqual(demand.outstanding_amount, demand.demand_amount)
				self.assertEqual(demand.paid_amount, 0)
			else:
				self.assertEqual(demand.outstanding_amount, 0)
				self.assertEqual(demand.paid_amount, demand.demand_amount)

	def test_on_time_penal_cancellations(self):
		set_loan_accrual_frequency(loan_accrual_frequency="Daily")
		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			500000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2025-05-05",
			posting_date="2025-04-26",
			penalty_charges_rate=25,
			applicant_type="Customer",
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name,
			500000,
			repayment_start_date="2025-05-05",
			disbursement_date="2025-04-26",
		)
		process_daily_loan_demands(posting_date="2025-05-14", loan=loan.name)
		process_loan_interest_accrual_for_loans(
			posting_date="2025-05-14", loan=loan.name, company="_Test Company"
		)
		accrual_dates = []
		demand_dates = []
		current_date = get_datetime("2025-05-05")

		while getdate(current_date) < getdate("2025-05-15"):
			accrual_dates.append(current_date)
			current_date = add_days(current_date, 1)
			demand_dates.append(current_date)

		penal_accrual_dates = frappe.db.get_all(
			"Loan Interest Accrual",
			{"loan": loan.name, "interest_type": "Penal Interest", "docstatus": 1},
			pluck="posting_date",
			order_by="posting_date",
		)
		penal_demand_dates = frappe.db.get_all(
			"Loan Demand",
			{"loan": loan.name, "demand_type": "Penalty", "docstatus": 1},
			pluck="demand_date",
			order_by="demand_date",
		)
		self.assertEqual(accrual_dates, penal_accrual_dates)
		self.assertEqual(demand_dates, penal_demand_dates)

		payable_amount = calculate_amounts(against_loan=loan.name, posting_date="2025-05-05")[
			"payable_amount"
		]
		repayment = create_repayment_entry(
			loan=loan.name, value_date="2025-05-05", paid_amount=payable_amount
		)
		repayment.submit()
		penal_accrual_dates = frappe.db.get_all(
			"Loan Interest Accrual",
			{"loan": loan.name, "interest_type": "Penal Interest", "docstatus": 2},
			pluck="posting_date",
			order_by="posting_date",
		)
		penal_demand_dates = frappe.db.get_all(
			"Loan Demand",
			{"loan": loan.name, "demand_type": "Penalty", "docstatus": 2},
			pluck="demand_date",
			order_by="demand_date",
		)
		self.assertEqual(accrual_dates, penal_accrual_dates)
		self.assertEqual(demand_dates, penal_demand_dates)

	def test_value_dated_loan_repayment(self):
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			22,
			repayment_start_date="2024-04-05",
			posting_date="2024-02-20",
			rate_of_interest=8.5,
			applicant_type="Customer",
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-02-20", repayment_start_date="2024-04-05"
		)

		process_loan_interest_accrual_for_loans(
			posting_date="2024-04-01", loan=loan.name, company="_Test Company"
		)

		repayment_entry = create_repayment_entry(
			loan.name,
			"2024-04-01",
			100945.80,
		)
		repayment_entry.submit()

		self.assertEqual(repayment_entry.value_date, "2024-04-01")

		dates = frappe.get_all(
			"GL Entry",
			{
				"voucher_type": "Loan Repayment",
				"voucher_no": repayment_entry.name,
			},
			pluck="posting_date",
		)

		for posting_date in dates:
			self.assertEqual(posting_date, getdate())

	def test_loc_loan_unbooked_interest(self):
		set_loan_accrual_frequency("Daily")
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 5",
			500000,
			"Repay Over Number of Periods",
			1,
			posting_date="2024-10-17",
			rate_of_interest=17,
			applicant_type="Customer",
			limit_applicable_start="2024-10-16",
			limit_applicable_end="2026-10-16",
		)
		loan.submit()

		disbursement = make_loan_disbursement_entry(
			loan.name,
			171000,
			disbursement_date="2024-11-30",
			repayment_start_date="2025-02-28",
			repayment_frequency="One Time",
		)
		disbursement.submit()

		process_loan_interest_accrual_for_loans(
			posting_date="2024-12-01",
			loan=loan.name,
			company="_Test Company",
			loan_disbursement=disbursement.name,
		)

		repayment_entry1 = create_repayment_entry(
			loan.name,
			"2024-12-02",
			3859,
			loan_disbursement=disbursement.name,
			repayment_type="Pre Payment",
		)
		repayment_entry1.submit()

		process_loan_interest_accrual_for_loans(
			posting_date="2024-12-02",
			loan=loan.name,
			company="_Test Company",
			loan_disbursement=disbursement.name,
		)

		repayment_entry = create_repayment_entry(
			loan.name,
			"2024-12-03",
			1930,
			loan_disbursement=disbursement.name,
			repayment_type="Pre Payment",
		)
		repayment_entry.submit()

		process_loan_interest_accrual_for_loans(
			posting_date="2024-12-03",
			loan=loan.name,
			company="_Test Company",
			loan_disbursement=disbursement.name,
		)

		repayment_entry = create_repayment_entry(
			loan.name,
			"2024-12-04",
			1930,
			loan_disbursement=disbursement.name,
			repayment_type="Pre Payment",
		)
		repayment_entry.submit()

		process_loan_interest_accrual_for_loans(
			posting_date="2024-12-04",
			loan=loan.name,
			company="_Test Company",
			loan_disbursement=disbursement.name,
		)

		repayment_entry = create_repayment_entry(
			loan.name,
			"2024-12-05",
			1930,
			loan_disbursement=disbursement.name,
			repayment_type="Pre Payment",
		)
		repayment_entry.submit()

		process_loan_interest_accrual_for_loans(
			posting_date="2024-12-05",
			loan=loan.name,
			company="_Test Company",
			loan_disbursement=disbursement.name,
		)

		repayment_entry = create_repayment_entry(
			loan.name,
			"2024-12-06",
			1947,
			loan_disbursement=disbursement.name,
			repayment_type="Pre Payment",
		)
		repayment_entry.submit()

		accrual_dates = frappe.get_all(
			"Loan Interest Accrual",
			{"loan": loan.name, "docstatus": 1},
			["posting_date", "start_date", "interest_amount"],
		)

		self.assertEqual(repayment_entry1.unbooked_interest_paid, 159.28)

		for accrual_date in accrual_dates:
			self.assertEqual(accrual_date.start_date, accrual_date.posting_date)

		frappe.get_doc(
			{
				"doctype": "Loan Repayment Repost",
				"loan": loan.name,
				"loan_disbursement": disbursement.name,
				"repost_date": "2024-12-02",
				"cancel_future_emi_demands": 1,
				"cancel_future_accruals_and_demands": 1,
			}
		).submit()

		interest_accrual_revised = frappe.db.get_value(
			"Loan Interest Accrual",
			{
				"loan": loan.name,
				"docstatus": 1,
				"posting_date": "2024-12-02",
				"interest_type": "Normal Interest",
			},
			"interest_amount",
		)

		self.assertEqual(interest_accrual_revised, 77.92)

	def test_bulk_payments(self):
		posting_date = get_datetime("2024-04-18")
		repayment_start_date = get_datetime("2024-05-05")
		loan_a = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loan_b = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loan_c = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loans = [loan_a, loan_b, loan_c]
		for loan in loans:
			loan.submit()
			make_loan_disbursement_entry(
				loan.name,
				loan.loan_amount,
				disbursement_date=posting_date,
				repayment_start_date=repayment_start_date,
			)
			process_loan_interest_accrual_for_loans(
				loan=loan.name, posting_date=add_months(posting_date, 6), company="_Test Company"
			)
			process_daily_loan_demands(loan=loan.name, posting_date=add_months(repayment_start_date, 6))

		data = []
		for i in range(5):
			data.append(
				{
					"against_loan": loan_a.name,
					"value_date": add_months(repayment_start_date, i),
					"amount_paid": 178025,
				}
			)
		# Extra repayment because why not?
		for i in range(5):
			data.append(
				{
					"against_loan": loan_c.name,
					"value_date": add_months(repayment_start_date, i),
					"amount_paid": 178025 + i,
				}
			)
		post_bulk_payments(data)

		create_repayment_entry(
			loan=loan_b.name, value_date=repayment_start_date, paid_amount=178025
		).submit()
		create_repayment_entry(
			loan=loan_b.name, value_date=add_months(repayment_start_date, 1), paid_amount=178025
		).submit()
		create_repayment_entry(
			loan=loan_b.name, value_date=add_months(repayment_start_date, 2), paid_amount=178025
		).submit()
		create_repayment_entry(
			loan=loan_b.name, value_date=add_months(repayment_start_date, 3), paid_amount=178025
		).submit()
		create_repayment_entry(
			loan=loan_b.name, value_date=add_months(repayment_start_date, 4), paid_amount=178025
		).submit()

		dates = [add_months(repayment_start_date, i) for i in range(5)]
		for date in dates:
			repayment_a = frappe.get_doc(
				"Loan Repayment", {"docstatus": 1, "against_loan": loan_a.name, "value_date": date}
			)
			repayment_b = frappe.get_doc(
				"Loan Repayment", {"docstatus": 1, "against_loan": loan_b.name, "value_date": date}
			)

			self.assertEqual(repayment_a.principal_amount_paid, repayment_b.principal_amount_paid)
			self.assertEqual(repayment_a.pending_principal_amount, repayment_b.pending_principal_amount)
			self.assertEqual(repayment_a.interest_payable, repayment_b.interest_payable)

	def test_bulk_repayment_logs(self):
		posting_date = get_datetime("2024-04-18")
		repayment_start_date = get_datetime("2024-05-05")
		loan_a = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loan_b = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loans = [loan_a, loan_b]
		for loan in loans:
			loan.submit()
			make_loan_disbursement_entry(
				loan.name,
				loan.loan_amount,
				disbursement_date=posting_date,
				repayment_start_date=repayment_start_date,
			)
			process_loan_interest_accrual_for_loans(
				loan=loan.name, posting_date=add_months(posting_date, 6), company="_Test Company"
			)
			process_daily_loan_demands(loan=loan.name, posting_date=add_months(repayment_start_date, 6))

		data = []
		for i in range(5):
			data.append(
				{
					"against_loan": loan_a.name,
					"value_date": add_months(repayment_start_date, i),
					"amount_paid": 178025,
				}
			)
		# This should fail (closed loan)
		frappe.db.set_value("Loan", loan_b.name, "status", "Closed")
		for i in range(5):
			data.append(
				{
					"against_loan": loan_b.name,
					"value_date": add_months(repayment_start_date, i),
					"amount_paid": 178025,
				}
			)
		post_bulk_payments(data)

		successful_log = frappe.get_doc("Bulk Repayment Log", {"loan": loan_a.name})
		failed_log = frappe.get_doc("Bulk Repayment Log", {"loan": loan_b.name})

		self.assertEqual(successful_log.status, "Success")
		self.assertEqual(failed_log.status, "Failure")

	def test_loan_repayment_cancel_with_amount_overlimit(self):
		frappe.db.set_value("Loan Product", "Term Loan Product 4", "excess_amount_acceptance_limit", 100)
		set_loan_accrual_frequency(loan_accrual_frequency="Monthly")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			22,
			repayment_start_date="2024-04-05",
			posting_date="2024-02-20",
			rate_of_interest=8.5,
			applicant_type="Customer",
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-02-20", repayment_start_date="2024-04-05"
		)

		process_loan_interest_accrual_for_loans(
			posting_date="2024-04-05", loan=loan.name, company="_Test Company"
		)

		repayment = create_repayment_entry(loan.name, "2024-04-05", paid_amount=102000).submit()

		repayment.cancel()

		repayment_schedule = frappe.db.get_value(
			"Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1, "status": "Active"}, "name"
		)

		self.assertTrue(repayment_schedule)

	def test_advance_payment_before_first_payment(self):
		set_loan_accrual_frequency(loan_accrual_frequency="Daily")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			200000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2025-01-05",
			posting_date="2024-12-26",
			rate_of_interest=31,
			applicant_type="Customer",
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-12-26", repayment_start_date="2025-01-05"
		)

		process_loan_interest_accrual_for_loans(
			posting_date="2025-01-02", loan=loan.name, company="_Test Company"
		)

		create_repayment_entry(
			loan.name, "2025-01-03", paid_amount=19596, repayment_type="Advance Payment"
		).submit()

		repayment_schedule = frappe.get_doc(
			"Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1, "status": "Active"}
		)

		self.assertEqual(
			repayment_schedule.get("repayment_schedule")[0].payment_date, getdate("2025-01-05")
		)

		self.assertEqual(repayment_schedule.get("repayment_schedule")[0].demand_generated, 1)

	def test_back_date_closure_payment_with_penalty_cancel(self):
		set_loan_accrual_frequency(loan_accrual_frequency="Daily")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			2500000,
			"Repay Over Number of Periods",
			1,
			repayment_start_date="2025-06-05",
			posting_date="2025-01-26",
			rate_of_interest=19,
			applicant_type="Customer",
			penalty_charges_rate=36,
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2025-01-27", repayment_start_date="2025-06-05"
		)

		process_loan_interest_accrual_for_loans(
			posting_date="2025-06-04", loan=loan.name, company="_Test Company"
		)

		process_daily_loan_demands(loan=loan.name, posting_date="2025-06-05")

		process_loan_interest_accrual_for_loans(
			posting_date="2025-06-05", loan=loan.name, company="_Test Company"
		)

		repayment_entry = create_repayment_entry(
			loan.name,
			"2025-06-05",
			paid_amount=2540342.47,
		)
		repayment_entry.submit()

		loan.load_from_db()

		self.assertEqual(loan.status, "Closed")
		self.assertEqual(loan.closure_date, getdate("2025-06-05"))

		repayment_entry.cancel()
		loan.load_from_db()

		self.assertEqual(loan.status, "Disbursed")
		self.assertIsNone(loan.closure_date)

	def test_v15_closed_loan_reopens_on_repayment_cancel(self):
		"""Version 15 closed the loan but left its schedule Active, so cancel did not reopen it"""
		set_loan_accrual_frequency(loan_accrual_frequency="Daily")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			1,
			repayment_start_date="2025-06-05",
			posting_date="2025-05-05",
			rate_of_interest=12,
			applicant_type="Customer",
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2025-05-05", repayment_start_date="2025-06-05"
		)
		process_loan_interest_accrual_for_loans(
			posting_date="2025-06-04", loan=loan.name, company="_Test Company"
		)
		process_daily_loan_demands(loan=loan.name, posting_date="2025-06-05")

		payable_amount = calculate_amounts(loan.name, "2025-06-05")["payable_amount"]
		repayment_entry = create_repayment_entry(loan.name, "2025-06-05", payable_amount)
		repayment_entry.submit()

		schedule = frappe.db.get_value("Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1})
		self.assertEqual(frappe.db.get_value("Loan", loan.name, "status"), "Closed")
		frappe.db.set_value("Loan Repayment Schedule", schedule, "status", "Active")

		with patch.object(v15_closed_loans_patch, "has_v15_accrual_columns", return_value=True):
			v15_closed_loans_patch.execute()
			v15_closed_loans_patch.execute()

		self.assertEqual(frappe.db.get_value("Loan Repayment Schedule", schedule, "status"), "Closed")

		repayment_entry.cancel()

		self.assertEqual(frappe.db.get_value("Loan", loan.name, "status"), "Disbursed")
		self.assertEqual(frappe.db.get_value("Loan Repayment Schedule", schedule, "status"), "Active")

	def test_closure_date_cleared_on_loc_repayment_cancel(self):
		from lending.loan_management.doctype.loan.loan import auto_close_loc_loans

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 5",
			2700000,
			"Repay Over Number of Periods",
			1,
			posting_date="2024-10-30",
			rate_of_interest=17.25,
			applicant_type="Customer",
			limit_applicable_start="2024-10-28",
			limit_applicable_end="2025-12-05",
		)
		loan.submit()

		disbursement = make_loan_disbursement_entry(
			loan.name,
			335533,
			disbursement_date="2024-11-25",
			repayment_start_date="2025-01-24",
			repayment_frequency="One Time",
		)
		disbursement.submit()

		loan.load_from_db()
		self.assertEqual(loan.status, "Active")

		process_loan_interest_accrual_for_loans(
			posting_date="2025-01-23", loan=loan.name, company="_Test Company"
		)
		repayment_entry = create_repayment_entry(
			loan.name,
			"2025-01-23",
			344890,
			loan_disbursement=disbursement.name,
			repayment_type="Pre Payment",
		)
		repayment_entry.submit()

		loan.load_from_db()
		self.assertEqual(flt(loan.utilized_limit_amount), 0)

		auto_close_loc_loans(posting_date="2025-12-06")
		loan.load_from_db()
		self.assertEqual(loan.status, "Closed")
		self.assertEqual(loan.closure_date, getdate("2025-12-06"))

		repayment_entry.cancel()
		loan.load_from_db()

		self.assertEqual(loan.status, "Active")
		self.assertIsNone(loan.closure_date)

	def test_advance_payment_with_daily_frequency(self):
		set_loan_accrual_frequency("Daily")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			200000,
			"Repay Over Number of Periods",
			10,
			"Customer",
			repayment_start_date="2025-07-02",
			posting_date="2025-07-01",
			rate_of_interest=17,
			repayment_frequency="Daily",
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2025-07-01",
			repayment_start_date="2025-07-02",
			repayment_frequency="Daily",
		)

		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2025-07-01", company="_Test Company"
		)

		process_daily_loan_demands(loan=loan.name, posting_date="2025-07-02")

		create_repayment_entry(loan.name, "2025-07-02", 40104, repayment_type="Advance Payment").submit()

		repayment_schedule = frappe.get_doc(
			"Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1, "status": "Active"}
		)

		self.assertEqual(
			repayment_schedule.get("repayment_schedule")[1].payment_date, getdate("2025-07-03")
		)

		self.assertEqual(repayment_schedule.get("repayment_schedule")[1].demand_generated, 1)

		create_repayment_entry(loan.name, "2025-07-02", 40104, repayment_type="Advance Payment").submit()

		self.assertEqual(
			repayment_schedule.get("repayment_schedule")[1].payment_date, getdate("2025-07-03")
		)

		self.assertEqual(repayment_schedule.get("repayment_schedule")[1].demand_generated, 1)

	def test_excess_payment_via_security_adjustment(self):
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			5000,
			"Repay Over Number of Periods",
			12,
			"Customer",
			posting_date="2024-03-25",
			rate_of_interest=12,
		)
		loan.submit()

		disbursement = make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-03-25", repayment_start_date="2024-04-01"
		)

		frappe.get_doc(
			{
				"doctype": "Loan Security Deposit",
				"loan": loan.name,
				"loan_disbursement": disbursement.name,
				"deposit_amount": 5200,
				"available_amount": 5200,
			}
		).submit()

		frappe.get_doc(
			{
				"doctype": "Loan Adjustment",
				"loan": loan.name,
				"posting_date": "2024-04-05",
				"foreclosure_type": "Manual Foreclosure",
				"adjustments": [
					{
						"loan_repayment_type": "Security Deposit Adjustment",
						"amount": 5200,
					}
				],
			}
		).submit()

		# Since excess amount is more than 0 it should be parked in customer refund account
		customer_refund_account = frappe.get_value(
			"Loan Product", loan.loan_product, "customer_refund_account"
		)

		loan_repayment = frappe.db.get_value(
			"Loan Repayment",
			{"repayment_type": "Security Deposit Adjustment", "against_loan": loan.name, "docstatus": 1},
			"name",
		)

		gl_entry = frappe.db.get_value(
			"GL Entry",
			{
				"voucher_no": loan_repayment,
				"voucher_type": "Loan Repayment",
				"account": customer_refund_account,
			},
			"name",
		)

		self.assertTrue(gl_entry, "GL Entry not created for customer refund account")

	def test_same_day_cancel_reposting(self):
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			200000,
			"Repay Over Number of Periods",
			4,
			"Customer",
			repayment_start_date="2025-07-05",
			posting_date="2025-07-01",
			rate_of_interest=17,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2025-07-01",
			repayment_start_date="2025-07-05",
		)

		process_daily_loan_demands(loan=loan.name, posting_date="2025-07-05")

		repayment_entry1 = create_repayment_entry(loan.name, "2025-07-05", 5068)
		repayment_entry1.submit()

		repayment_entry2 = create_repayment_entry(loan.name, "2025-07-05", 5068)
		repayment_entry2.submit()

		repayment_entry1.cancel()
		repayment_entry1.load_from_db()

		self.assertEqual(repayment_entry1.is_backdated, 1)

	def test_cancel_normal_repayment_cancels_booked_demands(self):
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			500000,
			"Repay Over Number of Periods",
			12,
			"Customer",
			repayment_start_date="2024-04-05",
			posting_date="2024-03-06",
			rate_of_interest=25,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2024-03-06",
			repayment_start_date="2024-04-05",
		)

		process_loan_interest_accrual_for_loans(
			posting_date="2024-04-03", loan=loan.name, company="_Test Company"
		)

		# Paid before the first EMI date, so it books its own paid Interest and Principal demands
		repayment_entry = create_repayment_entry(loan.name, "2024-04-04", 40000)
		repayment_entry.submit()

		booked_demands = frappe.db.get_all(
			"Loan Demand",
			{"loan_repayment": repayment_entry.name, "docstatus": 1},
			pluck="demand_subtype",
			order_by="demand_subtype",
		)
		self.assertEqual(booked_demands, ["Interest", "Principal"])

		repayment_entry.cancel()

		booked_demands = frappe.db.get_all(
			"Loan Demand",
			{"loan_repayment": repayment_entry.name, "docstatus": 1},
		)
		self.assertFalse(booked_demands)

	def test_bulk_payments_for_multiple_disbursements(self):
		posting_date = get_datetime("2024-04-18")
		repayment_start_date = get_datetime("2024-05-05")
		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			1000000,
			"Repay Over Number of Periods",
			6,
			applicant_type="Customer",
			repayment_start_date=repayment_start_date,
			posting_date=posting_date,
			rate_of_interest=23,
		)
		loan.submit()
		disbursement_a = make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount / 2,
			disbursement_date=posting_date,
			repayment_start_date=repayment_start_date,
		)
		disbursement_b = make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount / 2,
			disbursement_date=posting_date,
			repayment_start_date=repayment_start_date,
		)
		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date=add_months(posting_date, 6), company="_Test Company"
		)
		process_daily_loan_demands(loan=loan.name, posting_date=add_months(repayment_start_date, 6))

		data = []
		for i in range(5):
			data.append(
				{
					"against_loan": loan.name,
					"value_date": add_months(repayment_start_date, i),
					"amount_paid": 178025,
					"loan_disbursement": disbursement_a.name,
				}
			)
		# This should fail (closed disbursement)
		frappe.db.set_value("Loan Disbursement", disbursement_b.name, "status", "Closed")
		for i in range(5):
			data.append(
				{
					"against_loan": loan.name,
					"value_date": add_months(repayment_start_date, i),
					"amount_paid": 178025,
					"loan_disbursement": disbursement_b.name,
				}
			)
		post_bulk_payments(data)

		successful_log = frappe.get_doc("Bulk Repayment Log", {"loan_disbursement": disbursement_a.name})
		failed_log = frappe.get_doc("Bulk Repayment Log", {"loan_disbursement": disbursement_b.name})

		self.assertEqual(successful_log.status, "Success")
		self.assertEqual(failed_log.status, "Failure")

		self.assertEqual(
			len(
				frappe.db.get_all("Loan Repayment", {"docstatus": 1, "loan_disbursement": disbursement_a.name})
			),
			5,
		)
		self.assertFalse(
			frappe.db.exists("Loan Repayment", {"docstatus": 1, "loan_disbursement": disbursement_b.name})
		)

	def test_additional_interest_demand_allocation(self):
		frappe.db.set_value(
			"Company",
			"_Test Company",
			"collection_offset_sequence_for_standard_asset",
			"Test EMI Based Standard Loan Demand Offset Order",
		)

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			500000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2024-04-05",
			posting_date="2024-03-06",
			rate_of_interest=25,
			penalty_charges_rate=36.5,
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-03-06", repayment_start_date="2024-04-05"
		)

		process_daily_loan_demands(posting_date="2024-05-05", loan=loan.name)

		# Process Loan Interest Accrual
		process_loan_interest_accrual_for_loans(
			posting_date="2024-05-09", loan=loan.name, company="_Test Company"
		)

		repayment_entry = create_repayment_entry(
			loan.name,
			"2024-05-10",
			96946.80,
		)
		repayment_entry.submit()

		allocated_demands = [d.loan_demand for d in repayment_entry.get("repayment_details")]

		demands = frappe.db.get_all(
			"Loan Demand", {"name": ("in", allocated_demands), "docstatus": 1}, pluck="name"
		)

		self.assertEqual(len(demands), len(allocated_demands))

	def test_an_offset_order_that_reaches_a_demand_twice_pays_it_only_its_outstanding(self):
		create_demand_offset_order("Test EMI Then Principal Offset Order", ["EMI (Principal + Interest)", "Principal"])
		frappe.db.set_value(
			"Company",
			"_Test Company",
			"collection_offset_sequence_for_standard_asset",
			"Test EMI Then Principal Offset Order",
		)
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			500000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2024-04-05",
			posting_date="2024-03-06",
			rate_of_interest=25,
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-03-06", repayment_start_date="2024-04-05"
		)
		process_daily_loan_demands(posting_date="2024-04-05", loan=loan.name)
		demanded = dict(
			frappe.get_all(
				"Loan Demand", {"loan": loan.name, "docstatus": 1}, ["name", "demand_amount"], as_list=True
			)
		)

		repayment = create_repayment_entry(loan.name, "2024-04-05", sum(demanded.values()) + 10000)

		paid = {}
		for row in repayment.get("repayment_details"):
			paid[row.loan_demand] = flt(paid.get(row.loan_demand)) + row.paid_amount
		self.assertEqual(paid, demanded)

	def test_interest_in_standard_offset_order_pays_emi_interest_demand(self):
		if not frappe.db.exists("Loan Partner", "Test Loan Partner 1"):
			create_loan_partner("Test Loan Partner 1", "Test Loan Partner 1", 80, "2024-01-01", 10)
		create_demand_offset_order("Test Principal Then Interest Offset Order", ["Principal", "Interest"])
		frappe.db.set_value(
			"Company",
			"_Test Company",
			"collection_offset_sequence_for_standard_asset",
			"Test Principal Then Interest Offset Order",
		)
		loan = create_loan(
			"_Test Customer 1",
			"Personal Loan",
			500000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2024-04-05",
			posting_date="2024-03-06",
			rate_of_interest=25,
			loan_partner="Test Loan Partner 1",
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-03-06", repayment_start_date="2024-04-05"
		)
		process_daily_loan_demands(posting_date="2024-04-05", loan=loan.name)
		demands = {
			d.demand_subtype: d
			for d in frappe.get_all(
				"Loan Demand",
				{"loan": loan.name, "docstatus": 1},
				["name", "demand_subtype", "demand_amount", "partner_share"],
			)
		}

		# principal is paid in full first and the 2000 left must go to the interest demand
		repayment = create_repayment_entry(loan.name, "2024-04-05", demands["Principal"].demand_amount + 2000)
		repayment.submit()

		rows = {row.demand_subtype: row for row in repayment.get("repayment_details")}
		self.assertEqual(rows["Principal"].paid_amount, demands["Principal"].demand_amount)
		self.assertEqual(rows["Interest"].paid_amount, 2000)
		for subtype, row in rows.items():
			self.assertTrue(0 <= flt(row.partner_share, 2) <= flt(demands[subtype].partner_share, 2))

	def test_create_loan_repayment_from_bank_transaction(self):
		from lending.loan_management.doctype.loan_repayment.loan_repayment import (
			create_loan_repayment_bts,
		)

		loan = create_loan(
			self.applicant2,
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			12,
			applicant_type="Customer",
			repayment_start_date="2024-04-05",
			posting_date="2024-03-25",
			rate_of_interest=12,
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-03-25", repayment_start_date="2024-04-05"
		)
		process_daily_loan_demands(loan=loan.name, posting_date="2024-05-05")

		bank_account = make_bank_account("Payment Account - _TC")
		deposit = make_bank_transaction(bank_account, deposit=500, date="2024-05-05")

		transaction = create_loan_repayment_bts(
			deposit.name, loan.name, reference_number="UTR-123", posting_date="2024-05-05"
		)

		self.assertEqual(transaction.status, "Reconciled")
		self.assertEqual(transaction.unallocated_amount, 0)
		self.assertEqual((transaction.party_type, transaction.party), ("Customer", self.applicant2))
		self.assertEqual(transaction.payment_entries[0].payment_document, "Loan Repayment")
		self.assertEqual(transaction.payment_entries[0].reconciliation_type, "Voucher Created")

		repayment = frappe.get_doc("Loan Repayment", transaction.payment_entries[0].payment_entry)
		self.assertEqual(repayment.docstatus, 1)
		self.assertEqual(repayment.against_loan, loan.name)
		self.assertEqual(repayment.applicant, self.applicant2)
		self.assertEqual(repayment.amount_paid, 500)
		self.assertEqual(repayment.repayment_type, "Normal Repayment")
		self.assertEqual(repayment.reference_number, "UTR-123")
		self.assertEqual(repayment.bank_account, bank_account)
		self.assertEqual(repayment.payment_account, "Payment Account - _TC")
		self.assertEqual(getdate(repayment.value_date), getdate("2024-05-05"))
		self.assertEqual(getdate(repayment.clearance_date), getdate("2024-05-05"))

		editable_deposit = make_bank_transaction(bank_account, deposit=300, date="2024-05-06")
		draft = create_loan_repayment_bts(editable_deposit.name, loan.name, allow_edit=True)
		self.assertTrue(draft.is_new())
		self.assertEqual(draft.amount_paid, 300)
		self.assertEqual(draft.payment_account, "Payment Account - _TC")
		self.assertFalse(
			frappe.db.exists("Bank Transaction Payments", {"parent": editable_deposit.name})
		)

		withdrawal = make_bank_transaction(bank_account, withdrawal=200, date="2024-05-06")
		self.assertRaises(frappe.ValidationError, create_loan_repayment_bts, withdrawal.name, loan.name)

		for invalid_kwargs in (
			{"repayment_type": "Interest Waiver"},
			{"loan_disbursement": "LD-DOES-NOT-EXIST"},
			{"mode_of_payment": "No Such Mode"},
			{"cost_center": "Main - _TC1"},
			{"posting_date": "not-a-date"},
			{"reference_date": "2024-13-45"},
			{"reference_number": "x" * 141},
		):
			with self.subTest(invalid_kwargs=invalid_kwargs):
				self.assertRaises(
					frappe.ValidationError,
					create_loan_repayment_bts,
					editable_deposit.name,
					loan.name,
					**invalid_kwargs,
				)
		self.assertRaises(
			frappe.DoesNotExistError, create_loan_repayment_bts, editable_deposit.name, "LOAN-DOES-NOT-EXIST"
		)

		other_party_deposit = make_bank_transaction(
			bank_account, deposit=100, date="2024-05-06", party_type="Customer", party="_Test Customer 1"
		)
		self.assertRaises(
			frappe.ValidationError, create_loan_repayment_bts, other_party_deposit.name, loan.name
		)
		self.assertRaises(
			frappe.ValidationError,
			create_loan_repayment_bts,
			other_party_deposit.name,
			loan.name,
			allow_edit=True,
		)

		self.assertRaises(
			frappe.ValidationError,
			create_loan_repayment_bts,
			editable_deposit.name,
			loan.name,
			repayment_type="Charge Payment",
		)
		charge_draft = create_loan_repayment_bts(
			editable_deposit.name, loan.name, repayment_type="Charge Payment", allow_edit=True
		)
		self.assertTrue(charge_draft.is_new())
		self.assertEqual(charge_draft.repayment_type, "Charge Payment")



def make_bank_account(gl_account):
	frappe.get_doc({"doctype": "Bank", "bank_name": "_Test Loan Bank"}).insert(ignore_if_duplicate=True)
	bank_account = frappe.get_doc(
		{
			"doctype": "Bank Account",
			"account_name": "_Test Loan Repayment Account",
			"bank": "_Test Loan Bank",
			"account": gl_account,
			"company": "_Test Company",
			"is_company_account": 1,
		}
	).insert(ignore_if_duplicate=True)

	return bank_account.name


def make_bank_transaction(bank_account, deposit=0, withdrawal=0, date=None, party_type=None, party=None):
	return frappe.get_doc(
		{
			"doctype": "Bank Transaction",
			"bank_account": bank_account,
			"company": "_Test Company",
			"date": date or nowdate(),
			"deposit": deposit,
			"withdrawal": withdrawal,
			"currency": "INR",
			"party_type": party_type,
			"party": party,
		}
	).submit()


class TestEmiAdvancePayment(LendingTestSuite):
	applicant2 = "_Test Loan Customer"

	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

		frappe.db.set_value(
			"Company",
			"_Test Company",
			"collection_offset_sequence_for_standard_asset",
			"Test EMI Based Standard Loan Demand Offset Order",
		)

		frappe.db.set_value("Loan Product", "Term Loan Product 4", "advance_payment_handling", "Reduce EMI")

		loan = create_loan(
			cls.applicant2,
			"Term Loan Product 4",
			500000,
			"Repay Over Number of Periods",
			12,
			applicant_type="Customer",
			repayment_start_date="2024-05-05",
			posting_date="2024-04-01",
		)

		loan.submit()

		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-04-01", repayment_start_date="2024-05-05"
		)
		process_daily_loan_demands(posting_date="2024-05-05", loan=loan.name)

		# Clear the first EMI as a scheduled repayment
		repayment_entry = create_repayment_entry(loan.name, "2024-05-05", 47523)
		repayment_entry.submit()
		cls.loan = loan.name

	def test_full_emi_advance_payment_reduces_emi(self):
		loan = frappe.get_doc("Loan", self.loan)

		# Make an advance payment of at least one EMI
		repayment_entry = create_repayment_entry(
			loan.name, "2024-05-29", 60000, repayment_type="Advance Payment"
		)
		repayment_entry.submit()

		loan_restructure = frappe.get_doc("Loan Restructure", {"loan_repayment": repayment_entry.name})
		self.assertEqual(loan_restructure.new_repayment_method, "Repay Over Number of Periods")
		self.assertNotEqual(loan_restructure.new_monthly_repayment_amount, 47523)

		lrs = frappe.get_doc(
			"Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1, "status": "Active"}
		)

		# An advance payment of at least one EMI keeps the tenure fixed and reduces the EMI,
		# and the active schedule must reflect the same reduced EMI as the restructure
		self.assertEqual(lrs.repayment_periods, 12)
		self.assertEqual(lrs.monthly_repayment_amount, loan_restructure.new_monthly_repayment_amount)
		self.assertNotEqual(lrs.monthly_repayment_amount, 47523)

	def test_partial_emi_advance_payment(self):
		loan = frappe.get_doc("Loan", self.loan)

		# Make an advance payment smaller than one EMI
		repayment_entry = create_repayment_entry(
			loan.name, "2024-05-29", 20000, repayment_type="Advance Payment"
		)
		repayment_entry.submit()

		lrs = frappe.get_doc(
			"Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1, "status": "Active"}
		)

		# A partial advance payment neither changes the tenure nor the EMI
		self.assertEqual(lrs.repayment_periods, 12)
		self.assertEqual(lrs.monthly_repayment_amount, 47523)

		# The paid amount is adjusted against the upcoming demand as a principal demand
		adjusted_principal = frappe.db.get_value(
			"Loan Demand",
			{
				"loan": loan.name,
				"demand_type": "EMI",
				"demand_subtype": "Principal",
				"demand_date": "2024-05-29",
				"docstatus": 1,
			},
			"demand_amount",
		)
		self.assertEqual(adjusted_principal, 20000)

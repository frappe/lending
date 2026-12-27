import frappe
from frappe.query_builder import DocType
from frappe.query_builder import functions as fn
from frappe.utils import add_days, date_diff, flt, getdate

from lending.loan_management.doctype.loan_demand.loan_demand import create_loan_demand
from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
	make_loan_interest_accrual_entry,
	process_interest_accrual_batch,
)
from lending.loan_management.doctype.loan_repayment.loan_repayment import (
	calculate_amounts,
	get_accrued_interest,
)
from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
	process_daily_loan_demands,
)
from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
	process_loan_interest_accrual_for_loans,
)
from lending.patches.v16_0 import set_interest_type_on_v15_accruals as v15_accruals_patch
from lending.tests.test_utils import (
	create_loan,
	create_repayment_entry,
	make_loan_disbursement_entry,
	set_interest_day_count_convention,
	set_loan_accrual_frequency,
)
from lending.tests.utils import LendingTestSuite


class TestLoanInterestAccrual(LendingTestSuite):
	applicant2 = "_Test Loan Customer"

	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

	def test_accrual_in_batch_with_freeze_date(self):
		set_loan_accrual_frequency("Daily")

		posting_date = "2024-04-05"
		repayment_start_date = "2024-05-05"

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

		frappe.db.set_value("Loan", loan_a.name, {"freeze_account": 1, "freeze_date": "2024-04-10"})

		loan_batch = [get_loan_object(loan.load_from_db()) for loan in loans]

		process_interest_accrual_batch(
			loans=loan_batch,
			posting_date="2024-04-20",
			process_loan_interest="",
			accrual_type="Regular",
			accrual_date="2024-04-20",
		)

		LoanInterestAccrual = DocType("Loan Interest Accrual")

		last_accrual_date_a = (
			frappe.qb.from_(LoanInterestAccrual)
			.select(fn.Max(LoanInterestAccrual.posting_date))
			.where((LoanInterestAccrual.loan == loan_a.name) & (LoanInterestAccrual.docstatus == 1))
		).run()[0][0]

		last_accrual_date_b = (
			frappe.qb.from_(LoanInterestAccrual)
			.select(fn.Max(LoanInterestAccrual.posting_date))
			.where((LoanInterestAccrual.loan == loan_b.name) & (LoanInterestAccrual.docstatus == 1))
		).run()[0][0]

		self.assertEqual(getdate(last_accrual_date_a), getdate("2024-04-10"))
		self.assertEqual(getdate(last_accrual_date_b), getdate("2024-04-20"))

	def test_loc_loan_interest_accrual(self):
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

		disbursement_a = make_loan_disbursement_entry(
			loan.name,
			171000,
			disbursement_date="2024-11-30",
			repayment_start_date="2025-02-28",
			repayment_frequency="One Time",
		)
		disbursement_a.submit()

		disbursement_b = make_loan_disbursement_entry(
			loan.name,
			200000,
			disbursement_date="2024-12-01",
			repayment_start_date="2025-02-28",
			repayment_frequency="One Time",
		)
		disbursement_b.submit()

		process_loan_interest_accrual_for_loans(
			posting_date="2024-12-05", loan=loan.name, company="_Test Company"
		)

		loan_interest_accrual_1 = frappe.get_all(
			"Loan Interest Accrual",
			filters={
				"loan": loan.name,
				"loan_disbursement": disbursement_a.name,
				"docstatus": 1,
			},
			fields=["name", "posting_date"],
			order_by="posting_date asc",
		)

		loan_interest_accrual_2 = frappe.get_all(
			"Loan Interest Accrual",
			filters={
				"loan": loan.name,
				"loan_disbursement": disbursement_b.name,
				"docstatus": 1,
			},
			fields=["name", "posting_date"],
			order_by="posting_date asc",
		)

		self.assertEqual(
			len(loan_interest_accrual_1), date_diff("2024-12-05", disbursement_a.disbursement_date) + 1
		)
		self.assertEqual(
			len(loan_interest_accrual_2), date_diff("2024-12-05", disbursement_b.disbursement_date) + 1
		)

		self.assertEqual(
			getdate(loan_interest_accrual_1[0].posting_date), getdate(disbursement_a.disbursement_date)
		)
		self.assertEqual(
			getdate(loan_interest_accrual_2[0].posting_date), getdate(disbursement_b.disbursement_date)
		)

	def test_loan_interest_accruals_after_maturity_date(self):
		set_loan_accrual_frequency("Monthly")
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			500000,
			"Repay Over Number of Periods",
			3,
			"Customer",
			posting_date="2024-03-25",
			rate_of_interest=12,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2024-03-25",
			repayment_start_date="2024-04-07",
			withhold_security_deposit=1,
		)

		process_daily_loan_demands(posting_date="2024-09-01", loan=loan.name)

		process_loan_interest_accrual_for_loans(
			posting_date="2024-8-05", loan=loan.name, company="_Test Company"
		)

		maturity_date = frappe.db.get_value(
			"Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1}, "maturity_date"
		)

		LoanInterestAccrual = DocType("Loan Interest Accrual")
		last_accrual_date = (
			frappe.qb.from_(LoanInterestAccrual)
			.select(fn.Max(LoanInterestAccrual.posting_date))
			.where((LoanInterestAccrual.loan == loan.name) & (LoanInterestAccrual.docstatus == 1))
		).run()[0][0]

		self.assertEqual(getdate(last_accrual_date), add_days(getdate(maturity_date), -1))

		process_loan_interest_accrual_for_loans(
			posting_date="2024-8-05", loan=loan.name, company="_Test Company"
		)

		self.assertEqual(getdate(last_accrual_date), add_days(getdate(maturity_date), -1))

	def test_future_interest_amount(self):
		set_loan_accrual_frequency("Daily")
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			500000,
			"Repay Over Number of Periods",
			3,
			"Customer",
			posting_date="2024-03-25",
			rate_of_interest=12,
		)
		loan.submit()

		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2024-03-25",
			repayment_start_date="2024-04-07",
			withhold_security_deposit=1,
		)

		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-03-27", company="_Test Company"
		)

		amounts = calculate_amounts(loan.name, "2024-04-06", payment_type="Loan Closure")

		no_of_days = date_diff("2024-04-06", "2024-03-27")
		interest_amount = 500000 * 12 * no_of_days / 36500

		self.assertEqual(flt(amounts.get("unaccrued_interest", 0), 2), flt(interest_amount, 2))

	def test_unbooked_interest_accrual_calculation_till_freeze_date(self):
		set_loan_accrual_frequency("Daily")

		posting_date = "2024-01-05"
		repayment_start_date = "2024-01-05"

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
		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date=posting_date,
			repayment_start_date=repayment_start_date,
		)

		process_loan_interest_accrual_for_loans(
			loan=loan.name, posting_date="2024-04-20", company="_Test Company"
		)
		freeze_date = "2024-04-10"

		LoanInterestAccrual = DocType("Loan Interest Accrual")

		accrual_sum_till_freeze_date = (
			frappe.qb.from_(LoanInterestAccrual)
			.select(fn.Sum(LoanInterestAccrual.interest_amount))
			.where(
				(LoanInterestAccrual.loan == loan.name)
				& (LoanInterestAccrual.docstatus == 1)
				& (LoanInterestAccrual.posting_date < freeze_date)
				& (LoanInterestAccrual.interest_type == "Normal Interest")
			)
		).run()[0][0] or 0

		frappe.db.set_value("Loan", loan.name, {"freeze_account": 1, "freeze_date": freeze_date})

		amounts = calculate_amounts(against_loan=loan.name, posting_date="2024-04-20")

		self.assertEqual(accrual_sum_till_freeze_date, amounts["unbooked_interest"])
		self.assertEqual(amounts["unaccrued_interest"], 0)

		amounts = calculate_amounts(against_loan=loan.name, posting_date="2024-04-25")

		self.assertEqual(accrual_sum_till_freeze_date, amounts["unbooked_interest"])
		self.assertEqual(amounts["unaccrued_interest"], 0)

	def test_demand_loan_interest_demand(self):
		set_loan_accrual_frequency("Monthly")
		LoanInterestAccrual = DocType("Loan Interest Accrual")
		LoanDemand = DocType("Loan Demand")

		loan = create_loan(
			self.applicant2,
			"Demand Loan",
			50000,
			None,
			rate_of_interest=12,
			posting_date="2024-08-01",
			repayment_start_date="2024-08-01",
		)
		loan.submit()

		accrual_filters = {"loan": loan.name, "docstatus": 1, "interest_type": "Normal Interest"}
		demand_filters = {"loan": loan.name, "docstatus": 1, "demand_subtype": "Interest"}

		# Second disbursement before the first interest demand
		make_loan_disbursement_entry(loan.name, 25000, disbursement_date="2024-08-01")
		process_loan_interest_accrual_for_loans(
			posting_date="2024-08-10", loan=loan.name, company="_Test Company"
		)
		make_loan_disbursement_entry(loan.name, 25000, disbursement_date="2024-08-11")
		process_daily_loan_demands(posting_date="2024-08-11", loan=loan.name)

		# Accrual and demand run for the same date, then a repayment
		process_loan_interest_accrual_for_loans(
			posting_date="2024-08-31", loan=loan.name, company="_Test Company"
		)
		process_daily_loan_demands(posting_date="2024-08-31", loan=loan.name)
		repayment_entry = create_repayment_entry(loan.name, "2024-09-01", 10000)
		repayment_entry.submit()

		# Interest already demanded must not be paid again
		interest_accrued = frappe.db.get_value(
			"Loan Interest Accrual",
			{**accrual_filters, "posting_date": ("<", "2024-09-01")},
			fn.Sum(LoanInterestAccrual.interest_amount),
		)
		self.assertEqual(flt(repayment_entry.total_interest_paid, 2), flt(interest_accrued, 2))

		# Like the scheduler: accrual for yesterday, then demand for today
		for accrual_date, demand_date in (("2024-09-02", "2024-09-03"), ("2024-09-03", "2024-09-04")):
			process_loan_interest_accrual_for_loans(
				posting_date=accrual_date, loan=loan.name, company="_Test Company"
			)
			process_daily_loan_demands(posting_date=demand_date, loan=loan.name)

		# Repayment on a demand date makes its own accrual for that date
		create_repayment_entry(loan.name, "2024-09-04", 3000).submit()

		# Extra interest demanded before this fix is taken off the next demand
		for accrual_date, demand_date, extra_demand in (
			("2024-09-30", "2024-10-01", 10),
			("2024-10-31", "2024-11-01", 0),
		):
			process_loan_interest_accrual_for_loans(
				posting_date=accrual_date, loan=loan.name, company="_Test Company"
			)
			process_daily_loan_demands(posting_date=demand_date, loan=loan.name)

			self.assertEqual(
				flt(frappe.db.get_value("Loan Demand", demand_filters, fn.Sum(LoanDemand.demand_amount)), 2),
				flt(
					frappe.db.get_value(
						"Loan Interest Accrual", accrual_filters, fn.Sum(LoanInterestAccrual.interest_amount)
					),
					2,
				),
			)

			if extra_demand:
				create_loan_demand(loan.name, demand_date, "Normal", "Interest", extra_demand)

	def test_daily_accrual_for_30_360_convention(self):
		set_loan_accrual_frequency("Daily")
		set_interest_day_count_convention("30/360")
		loan = create_loan(
			self.applicant2,
			"Term Loan Product 1",
			100000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2026-01-03",
			posting_date="2025-11-17",
			rate_of_interest=18,
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, 100000, disbursement_date="2025-11-17", repayment_start_date="2026-01-03"
		)
		process_loan_interest_accrual_for_loans(
			posting_date="2026-01-02", loan=loan.name, company="_Test Company"
		)

		# 100000 * 18% / 360 = 50 a day, nothing for the 31st and 30 days for a full period
		for last_demand_date, posting_date, expected_interest in (
			("2025-12-15", "2025-12-16", 50),
			("2025-12-31", "2026-01-01", 0),
			("2025-12-03", "2026-01-03", 1500),
		):
			self.assertEqual(
				get_accrued_interest(loan.name, posting_date, last_demand_date=last_demand_date),
				expected_interest,
			)

		# Schedule uses the same count: 16 days of BPI and 30 days for the first EMI
		schedule_interest = frappe.get_all(
			"Repayment Schedule",
			{"parent": frappe.db.get_value("Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1})},
			pluck="interest_amount",
			order_by="payment_date",
			limit=2,
		)
		self.assertEqual(schedule_interest, [800, 1500])

	def test_tranche_disbursed_on_31st_for_30_360_convention(self):
		set_loan_accrual_frequency("Daily")
		set_interest_day_count_convention("30/360")
		loan = create_loan(
			self.applicant2,
			"Term Loan Product 5",
			100000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2025-05-05",
			posting_date="2025-03-10",
			rate_of_interest=18,
			limit_applicable_start="2025-01-01",
			limit_applicable_end="2026-12-31",
		)
		loan.submit()
		disbursements = [
			make_loan_disbursement_entry(
				loan.name, 50000, disbursement_date=disbursement_date, repayment_start_date="2025-05-05"
			).name
			for disbursement_date in ("2025-03-10", "2025-03-31")
		]
		process_loan_interest_accrual_for_loans(
			posting_date="2025-04-01", loan=loan.name, company="_Test Company"
		)

		# 25 a day per tranche: the running tranche gets nothing for the 31st, the new tranche does
		for loan_disbursement, expected_interest in zip(disbursements, (25, 50)):
			self.assertEqual(
				get_accrued_interest(
					loan.name, "2025-04-02", last_demand_date="2025-03-31", loan_disbursement=loan_disbursement
				),
				expected_interest,
			)


def get_loan_object(loan_doc):
	return frappe._dict(
		{
			"name": loan_doc.name,
			"total_payment": loan_doc.total_payment,
			"total_amount_paid": loan_doc.total_amount_paid,
			"debit_adjustment_amount": loan_doc.debit_adjustment_amount,
			"credit_adjustment_amount": loan_doc.credit_adjustment_amount,
			"refund_amount": loan_doc.refund_amount,
			"loan_account": loan_doc.loan_account,
			"interest_income_account": loan_doc.interest_income_account,
			"penalty_income_account": loan_doc.penalty_income_account,
			"loan_amount": loan_doc.loan_amount,
			"is_term_loan": loan_doc.is_term_loan,
			"status": loan_doc.status,
			"disbursement_date": loan_doc.disbursement_date,
			"disbursement_amount": loan_doc.disbursed_amount,
			"applicant_type": loan_doc.applicant_type,
			"applicant": loan_doc.applicant,
			"rate_of_interest": loan_doc.rate_of_interest,
			"total_interest_payable": loan_doc.total_interest_payable,
			"write_off_amount": loan_doc.written_off_amount,
			"total_principal_paid": loan_doc.total_principal_paid,
			"repayment_start_date": loan_doc.repayment_start_date,
			"company": loan_doc.company,
			"freeze_account": loan_doc.freeze_account,
			"freeze_date": loan_doc.freeze_date,
		}
	)


class TestLocNoInterestTillMonthEnd(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

		set_loan_accrual_frequency("Daily")
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 6",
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
		cls.loan = loan.name

	def test_loc_loan_no_interest_till_month_end(self):
		loan = frappe.get_doc("Loan", self.loan)

		# Disburse mid-month on Dec 15
		disbursement_a = make_loan_disbursement_entry(
			loan.name,
			171000,
			disbursement_date="2024-12-15",
			repayment_start_date="2025-02-28",
			repayment_frequency="One Time",
		)
		disbursement_a.submit()

		# Run accrual through Dec 31 — should produce no interest accruals
		process_loan_interest_accrual_for_loans(
			posting_date="2024-12-31", loan=loan.name, company="_Test Company"
		)

		accruals_dec = frappe.get_all(
			"Loan Interest Accrual",
			filters={
				"loan": loan.name,
				"loan_disbursement": disbursement_a.name,
				"docstatus": 1,
				"interest_type": "Normal Interest",
			},
			fields=["name", "posting_date"],
		)
		self.assertEqual(len(accruals_dec), 0)

		# Run accrual for Jan 5 — interest should accrue from Jan 1 to Jan 5 (5 days)
		process_loan_interest_accrual_for_loans(
			posting_date="2025-01-05", loan=loan.name, company="_Test Company"
		)

		accruals_jan = frappe.get_all(
			"Loan Interest Accrual",
			filters={
				"loan": loan.name,
				"loan_disbursement": disbursement_a.name,
				"docstatus": 1,
				"interest_type": "Normal Interest",
			},
			fields=["name", "posting_date"],
			order_by="posting_date asc",
		)
		self.assertEqual(len(accruals_jan), date_diff("2025-01-05", "2024-12-31"))
		self.assertEqual(getdate(accruals_jan[0].posting_date), getdate("2025-01-01"))

	def test_loc_loan_no_interest_till_month_end_multiple_disbursements(self):
		loan = frappe.get_doc("Loan", self.loan)

		# First drawdown: Dec 15
		disbursement_a = make_loan_disbursement_entry(
			loan.name,
			100000,
			disbursement_date="2024-12-15",
			repayment_start_date="2025-03-31",
			repayment_frequency="One Time",
		)
		disbursement_a.submit()

		# Second drawdown: Jan 10 (different month)
		disbursement_b = make_loan_disbursement_entry(
			loan.name,
			100000,
			disbursement_date="2025-01-10",
			repayment_start_date="2025-03-31",
			repayment_frequency="One Time",
		)
		disbursement_b.submit()

		# Run accrual through Jan 15
		process_loan_interest_accrual_for_loans(
			posting_date="2025-01-15", loan=loan.name, company="_Test Company"
		)

		# Disbursement A: interest-free till Dec 31, accrual from Jan 1 to Jan 15 = 15 entries
		accruals_a = frappe.get_all(
			"Loan Interest Accrual",
			filters={
				"loan": loan.name,
				"loan_disbursement": disbursement_a.name,
				"docstatus": 1,
				"interest_type": "Normal Interest",
			},
			fields=["name", "posting_date"],
			order_by="posting_date asc",
		)
		self.assertEqual(len(accruals_a), date_diff("2025-01-15", "2024-12-31"))
		self.assertEqual(getdate(accruals_a[0].posting_date), getdate("2025-01-01"))

		# Disbursement B: interest-free till Jan 31, so no accruals yet
		accruals_b = frappe.get_all(
			"Loan Interest Accrual",
			filters={
				"loan": loan.name,
				"loan_disbursement": disbursement_b.name,
				"docstatus": 1,
				"interest_type": "Normal Interest",
			},
			fields=["name", "posting_date"],
		)
		self.assertEqual(len(accruals_b), 0)


class TestVersion15Accruals(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		"""A loan migrated from version 15 with its first installment accrued and demanded there.
		Version 15 accruals have GL but no interest type."""
		set_loan_accrual_frequency("Daily")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			120000,
			"Repay Over Number of Periods",
			12,
			repayment_start_date="2024-12-05",
			posting_date="2024-11-05",
			rate_of_interest=12,
			applicant_type="Customer",
		)
		loan.submit()
		make_loan_disbursement_entry(
			loan.name, loan.loan_amount, disbursement_date="2024-11-05", repayment_start_date="2024-12-05"
		)

		cls.loan = loan.name
		schedule = frappe.get_doc("Loan Repayment Schedule", {"loan": loan.name, "docstatus": 1})
		cls.row = next(row for row in schedule.repayment_schedule if row.principal_amount)

		make_loan_interest_accrual_entry(
			loan.name,
			loan.loan_amount,
			cls.row.interest_amount,
			None,
			"2024-11-05",
			cls.row.payment_date,
			"Regular",
			"Normal Interest",
			12,
		)
		cls.v15_accrual = frappe.db.get_value("Loan Interest Accrual", {"loan": loan.name, "docstatus": 1})
		frappe.db.set_value("Loan Interest Accrual", cls.v15_accrual, {"interest_type": None, "start_date": None})

		frappe.db.set_value("Repayment Schedule", cls.row.name, "demand_generated", 1)
		for subtype, amount in (("Interest", cls.row.interest_amount), ("Principal", cls.row.principal_amount)):
			create_loan_demand(
				loan.name,
				cls.row.payment_date,
				"EMI",
				subtype,
				amount,
				loan_repayment_schedule=schedule.name,
				loan_disbursement=schedule.loan_disbursement,
				repayment_schedule_detail=cls.row.name,
				is_imported=True,
			)

		# The second run must not change anything
		v15_accruals_patch.execute()
		v15_accruals_patch.execute()

	def test_interest_after_v15_accrual_is_accrued_once(self):
		self.assertEqual(
			frappe.db.get_value("Loan Interest Accrual", self.v15_accrual, ["interest_type", "is_imported"]),
			("Normal Interest", 1),
		)

		posting_date = add_days(self.row.payment_date, 3)
		process_loan_interest_accrual_for_loans(posting_date=posting_date, loan=self.loan, company="_Test Company")

		accruals = frappe.get_all(
			"Loan Interest Accrual",
			filters={"loan": self.loan, "docstatus": 1, "interest_type": "Normal Interest", "is_imported": 0},
			fields=["start_date", "posting_date", "interest_amount"],
			order_by="posting_date",
		)
		self.assertEqual(getdate(accruals[0].start_date), add_days(self.row.payment_date, 1))

		# Version 15 already booked its interest as due, so only the new accruals are unbooked
		dues = calculate_amounts(self.loan, posting_date, payment_type="Loan Closure")
		unbooked = sum(a.interest_amount for a in accruals if getdate(a.posting_date) < getdate(posting_date))
		self.assertEqual(flt(dues["unbooked_interest"], 2), flt(unbooked, 2))

	def test_cancel_of_v15_accrual_reverses_its_gl(self):
		filters = {"voucher_type": "Loan Interest Accrual", "voucher_no": self.v15_accrual, "is_cancelled": 0}
		self.assertTrue(frappe.db.exists("GL Entry", filters))

		frappe.get_doc("Loan Interest Accrual", self.v15_accrual).cancel()

		balance = {}
		for gle in frappe.get_all("GL Entry", filters=filters, fields=["account", "debit", "credit"]):
			balance[gle.account] = flt(balance.get(gle.account, 0) + gle.debit - gle.credit, 2)
		self.assertFalse(any(balance.values()))


class TestLoanInterestAccrualFreezeMultiDisbursement(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Monthly")
		set_interest_day_count_convention("Actual/365")

	def _make_loc_loan(self):
		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 5",
			500000,
			"Repay Over Number of Periods",
			1,
			posting_date="2026-01-01",
			rate_of_interest=10,
			applicant_type="Customer",
			limit_applicable_start="2025-12-01",
			limit_applicable_end="2027-12-31",
		)
		loan.submit()
		return loan

	def _disburse(self, loan_name, amount, disbursement_date="2026-01-01", maturity_date="2026-03-31"):
		disbursement = make_loan_disbursement_entry(
			loan_name,
			amount,
			disbursement_date=disbursement_date,
			repayment_start_date=maturity_date,
			repayment_frequency="One Time",
		)
		disbursement.submit()
		return disbursement

	def _freeze(self, loan_name, freeze_date="2026-01-15"):
		loan = frappe.get_doc("Loan", loan_name)
		loan.freeze_account = 1
		loan.freeze_date = freeze_date
		loan.save()

	def _accrued_interest(self, loan_name, loan_disbursement=None):
		filters = {"loan": loan_name, "docstatus": 1, "interest_type": "Normal Interest"}
		if loan_disbursement:
			filters["loan_disbursement"] = loan_disbursement
		return flt(
			sum(
				flt(d.interest_amount)
				for d in frappe.get_all("Loan Interest Accrual", filters=filters, fields=["interest_amount"])
			),
			2,
		)

	def test_freeze_accrual_distributed_across_disbursements(self):
		loan = self._make_loc_loan()
		disbursement_a = self._disburse(loan.name, 36500)
		disbursement_b = self._disburse(loan.name, 73000)

		self._freeze(loan.name)

		# Jan 1 to Jan 15 at 10% Actual/365: 36500 -> 150.00, 73000 -> 300.00
		self.assertEqual(self._accrued_interest(loan.name, disbursement_a.name), 150.00)
		self.assertEqual(self._accrued_interest(loan.name, disbursement_b.name), 300.00)
		self.assertEqual(self._accrued_interest(loan.name), 450.00)

	def test_freeze_accrual_independent_of_disbursement_order(self):
		loan = self._make_loc_loan()
		disbursement_b = self._disburse(loan.name, 73000)
		disbursement_a = self._disburse(loan.name, 36500)

		self._freeze(loan.name)

		self.assertEqual(self._accrued_interest(loan.name, disbursement_a.name), 150.00)
		self.assertEqual(self._accrued_interest(loan.name, disbursement_b.name), 300.00)
		self.assertEqual(self._accrued_interest(loan.name), 450.00)

	def test_freeze_accrual_recovered_fully_after_unfreeze(self):
		loan = self._make_loc_loan()
		disbursement_a = self._disburse(loan.name, 36500)
		disbursement_b = self._disburse(loan.name, 73000)

		self._freeze(loan.name)

		loan = frappe.get_doc("Loan", loan.name)
		loan.freeze_account = 0
		loan.save()

		# Full contractual interest till maturity (Mar 30) for both draws
		self.assertEqual(self._accrued_interest(loan.name, disbursement_a.name), 890.00)
		self.assertEqual(self._accrued_interest(loan.name, disbursement_b.name), 1780.00)

	def test_freeze_accrual_not_booked_after_maturity(self):
		loan = self._make_loc_loan()
		disbursement_a = self._disburse(loan.name, 36500)
		disbursement_b = self._disburse(loan.name, 73000)

		self._freeze(loan.name)

		loan = frappe.get_doc("Loan", loan.name)
		loan.freeze_account = 0
		loan.save()

		# Freeze again with a date past maturity; no interest may accrue after maturity
		self._freeze(loan.name, freeze_date="2026-12-24")

		self.assertEqual(self._accrued_interest(loan.name, disbursement_a.name), 890.00)
		self.assertEqual(self._accrued_interest(loan.name, disbursement_b.name), 1780.00)
		self.assertEqual(self._accrued_interest(loan.name), 2670.00)

	def test_freeze_accrual_for_schedule_matured_before_freeze(self):
		loan = self._make_loc_loan()
		matured = self._disburse(loan.name, 36500, maturity_date="2026-01-10")
		active = self._disburse(loan.name, 36500)

		self._freeze(loan.name)

		# Matured schedule accrues only till Jan 9 (day before maturity): 9 days -> 90.00
		self.assertEqual(self._accrued_interest(loan.name, matured.name), 90.00)
		# Active schedule accrues till the freeze date: 15 days -> 150.00
		self.assertEqual(self._accrued_interest(loan.name, active.name), 150.00)

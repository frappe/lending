# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import add_days, flt, getdate, nowdate

from lending.loan_management.doctype.loan_disbursement.loan_disbursement import (
	get_disbursal_amount,
)
from lending.loan_management.doctype.loan_restructure.test_loan_restructure import (
	create_loan_restructure,
)
from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
	process_daily_loan_demands,
)
from lending.loan_management.utils import (
	get_amounts_not_reflected_in_system_for_bank_reconciliation_statement,
	get_entries_for_bank_reconciliation_statement,
	get_ld_matching_query,
	get_payment_entries_for_bank_clearance,
)
from lending.tests.test_utils import (
	create_loan,
	create_repayment_entry,
	make_loan_disbursement_entry,
	set_loan_accrual_frequency,
)
from lending.tests.utils import LendingTestSuite


class TestLoanDisbursement(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

	def test_disbursal_uses_saved_maximum_loan_amount_without_security_assignment(self):
		loan = create_loan(
			"_Test Customer 1",
			"Personal Loan",
			50000,
			"Repay Over Number of Periods",
			2,
		)
		loan.is_secured_loan = 1
		loan.maximum_loan_amount = 50000
		loan.save()
		loan.submit()

		self.assertEqual(get_disbursal_amount(loan.name), (50000, 0))

		disbursement = make_loan_disbursement_entry(loan.name, 50000)
		self.assertEqual(disbursement.docstatus, 1)

	def test_maximum_loan_amount_mandatory_for_secured_loan_without_loan_application(self):
		loan = create_loan(
			"_Test Customer 1",
			"Personal Loan",
			50000,
			"Repay Over Number of Periods",
			2,
		)
		loan.is_secured_loan = 1
		loan.maximum_loan_amount = 0

		self.assertRaises(frappe.ValidationError, loan.save)

	def test_bank_reconciliation_matching_query(self):
		loan = create_loan("_Test Customer 1", "Personal Loan", 50000, "Repay Over Number of Periods", 2)
		loan.submit()
		disbursement = make_loan_disbursement_entry(loan.name, 50000, withhold_security_deposit=True)
		disbursement.db_set("reference_number", "REF-LD-1")

		# the withheld deposit is posted back to the bank, so the bank pays out the net amount
		net_amount = 50000 - disbursement.monthly_repayment_amount
		transaction = frappe._dict(party_type="Customer", party="_Test Customer 1", reference_number="REF-LD-1")

		def get_match(exact_match, amount):
			transaction.unallocated_amount = amount
			query = get_ld_matching_query(disbursement.disbursement_account, exact_match, transaction)
			return next((row for row in query.run(as_dict=True) if row.name == disbursement.name), None)

		# the Bank Reconciliation Tool dialog reads these columns by name
		row = get_match(False, net_amount)
		self.assertEqual(row.rank, 3)  # reference + party + base
		self.assertEqual(row.paid_amount, net_amount)
		self.assertEqual(row.reference_no, "REF-LD-1")
		self.assertEqual(row.posting_date, getdate(disbursement.posting_date))
		self.assertEqual((row.party_type, row.party), (loan.applicant_type, loan.applicant))
		self.assertEqual(row.currency, frappe.get_cached_value("Company", loan.company, "default_currency"))

		# exact match uses the net bank amount, not the disbursed amount
		self.assertIsNotNone(get_match(True, net_amount))
		self.assertIsNone(get_match(True, 50000))

		# no reference or party match only keeps the base rank
		transaction.update(party="_Test Customer 2", reference_number="REF-OTHER")
		self.assertEqual(get_match(False, net_amount).rank, 1)

	def test_bank_reconciliation_for_back_dated_disbursement(self):
		loan = create_loan(
			"_Test Customer 1",
			"Personal Loan",
			50000,
			"Repay Over Number of Periods",
			2,
			posting_date=add_days(nowdate(), -30),
		)
		loan.submit()

		# paid 20 days ago, entered today: the GL is dated today
		disbursement_date = add_days(nowdate(), -20)
		disbursement = make_loan_disbursement_entry(
			loan.name, 50000, disbursement_date=disbursement_date, withhold_security_deposit=True
		)
		net_amount = 50000 - disbursement.monthly_repayment_amount
		account = disbursement.disbursement_account
		yesterday = add_days(nowdate(), -1)

		# like Payment Entry: matched by Posting Date, or by Reference Date when filtering by it
		disbursement.db_set("reference_date", disbursement_date)
		transaction = frappe._dict(unallocated_amount=net_amount, party_type=None, party=None)

		def is_matched(**date_filters):
			query = get_ld_matching_query(account, True, transaction, frappe._dict(date_filters))
			return disbursement.name in [row.name for row in query.run(as_dict=True)]

		self.assertFalse(is_matched(from_date=disbursement_date, to_date=yesterday))
		self.assertTrue(is_matched(from_date=disbursement_date, to_date=nowdate()))
		self.assertTrue(
			is_matched(
				filter_by_reference_date=1, from_reference_date=disbursement_date, to_reference_date=yesterday
			)
		)

		# Bank Clearance lists it by Posting Date, for the net amount
		def get_bank_clearance_row(from_date, to_date):
			entries = get_payment_entries_for_bank_clearance(from_date, to_date, account, None, 1, 0)
			return next((row for row in entries if row.payment_entry == disbursement.name), None)

		self.assertIsNone(get_bank_clearance_row(disbursement_date, yesterday))
		self.assertEqual(get_bank_clearance_row(nowdate(), nowdate()).credit, net_amount)

		def get_uncleared_entry(report_date):
			filters = frappe._dict(account=account, report_date=report_date)
			entries = get_entries_for_bank_reconciliation_statement(filters)
			return next((row for row in entries if row.payment_entry == disbursement.name), None)

		def get_not_reflected(report_date):
			filters = frappe._dict(account=account, report_date=report_date)
			return get_amounts_not_reflected_in_system_for_bank_reconciliation_statement(filters)

		# not cleared: counted from the GL date, for the net amount
		self.assertIsNone(get_uncleared_entry(yesterday))
		row = get_uncleared_entry(nowdate())
		self.assertEqual(flt(row.credit - row.debit), net_amount)

		# cleared before the GL date: paid out by the bank but not in the GL yet
		not_reflected_before = get_not_reflected(yesterday)
		disbursement.db_set("clearance_date", disbursement_date)

		self.assertEqual(flt(get_not_reflected(yesterday) - not_reflected_before), -net_amount)
		self.assertIsNone(get_uncleared_entry(nowdate()))

		# not counted once this bank is not its Disbursement Account
		disbursement.db_set("disbursement_account", "Payment Account - _TC")
		self.assertEqual(get_not_reflected(yesterday), not_reflected_before)

	def test_bank_reconciliation_for_disbursement_posted_on_disbursement_date(self):
		loan = create_loan(
			"_Test Customer 1",
			"Personal Loan",
			50000,
			"Repay Over Number of Periods",
			2,
			posting_date=add_days(nowdate(), -30),
		)
		loan.submit()

		# before version 16 the GL was posted on the Disbursement Date, not the Posting Date
		disbursement_date = add_days(nowdate(), -20)
		disbursement = make_loan_disbursement_entry(loan.name, 50000, disbursement_date=disbursement_date)
		frappe.db.set_value(
			"GL Entry",
			{"voucher_type": "Loan Disbursement", "voucher_no": disbursement.name},
			"posting_date",
			disbursement_date,
		)
		account = disbursement.disbursement_account

		def get_bank_clearance_row(from_date, to_date):
			entries = get_payment_entries_for_bank_clearance(from_date, to_date, account, None, 1, 0)
			return next((row for row in entries if row.payment_entry == disbursement.name), None)

		self.assertIsNone(get_bank_clearance_row(nowdate(), nowdate()))
		row = get_bank_clearance_row(disbursement_date, disbursement_date)
		self.assertEqual(getdate(row.posting_date), getdate(disbursement_date))

		transaction = frappe._dict(party_type=None, party=None)
		date_filters = frappe._dict(from_date=disbursement_date, to_date=disbursement_date)
		query = get_ld_matching_query(account, False, transaction, date_filters)
		self.assertIn(disbursement.name, [row.name for row in query.run(as_dict=True)])

	def test_total_payment_and_tranche_number_on_demand_loan_disbursement(self):
		loan = create_loan(
			"_Test Customer 1",
			"Demand Loan",
			50000,
			None,
			rate_of_interest=12,
			posting_date="2024-08-01",
			repayment_start_date="2024-08-01",
		)
		loan.submit()

		d1 = make_loan_disbursement_entry(loan.name, 25000, disbursement_date="2024-08-01")
		d2 = make_loan_disbursement_entry(loan.name, 25000, disbursement_date="2024-08-11")

		loan.reload()
		self.assertEqual(loan.status, "Disbursed")
		self.assertEqual(loan.total_payment, 50000)
		self.assertEqual(get_disbursal_amount(loan.name), (0, 50000))
		self.assertEqual(frappe.db.get_value("Loan Disbursement", d1.name, "tranche_number"), 1)
		self.assertEqual(frappe.db.get_value("Loan Disbursement", d2.name, "tranche_number"), 2)


class TestSanctionedLoanDisbursement(LendingTestSuite):
	@classmethod
	def make_class_data(cls):
		set_loan_accrual_frequency("Weekly")

		loan = create_loan(
			"_Test Customer 1",
			"Term Loan Product 4",
			100000,
			"Repay Over Number of Periods",
			2,
			"Customer",
			"2024-07-15",
			"2024-06-25",
			10,
		)
		loan.submit()
		cls.loan = loan.name

	def test_sales_invoice_created_on_loan_disbursement_with_charges(self):
		loan = frappe.get_doc("Loan", self.loan)

		make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2024-06-25",
			repayment_start_date="2024-07-15",
			loan_disbursement_charges=[{"charge": "Processing Fee", "amount": 5000}],
		)

		invoices = frappe.get_all(
			"Sales Invoice",
			filters={
				"docstatus": 1,
				"customer": "_Test Customer 1",
				"loan": loan.name,
			},
		)

		self.assertTrue(
			len(invoices) == 1, "Expected 1 Sales Invoice to be created for Loan Disbursement charge."
		)

	def test_tranche_number_assignment_on_loan_disbursement(self):
		loan = frappe.get_doc("Loan", self.loan)

		disbursement_1 = make_loan_disbursement_entry(
			loan.name,
			50000,
			disbursement_date="2024-07-15",
			repayment_start_date="2024-08-05",
		)

		disbursement_2 = make_loan_disbursement_entry(
			loan.name,
			30000,
			disbursement_date="2024-07-20",
			repayment_start_date="2024-08-05",
		)

		disbursement_3 = make_loan_disbursement_entry(
			loan.name,
			20000,
			disbursement_date="2024-07-10",
			repayment_start_date="2024-08-05",
		)

		disbursement_1.load_from_db()
		disbursement_2.load_from_db()
		disbursement_3.load_from_db()

		self.assertEqual(disbursement_1.tranche_number, 2)
		self.assertEqual(disbursement_2.tranche_number, 3)
		self.assertEqual(disbursement_3.tranche_number, 1)

		schedules_before = frappe.get_all(
			"Loan Repayment Schedule",
			filters={"loan": loan.name, "docstatus": 1},
			fields=["status", "loan_disbursement"],
		)
		status_map_before = {s.loan_disbursement: s.status for s in schedules_before}

		self.assertEqual(status_map_before.get(disbursement_1.name), "Outdated")
		self.assertEqual(status_map_before.get(disbursement_2.name), "Active")
		self.assertEqual(status_map_before.get(disbursement_3.name), "Outdated")

		disbursement_3.cancel()

		disbursement_1.load_from_db()
		disbursement_2.load_from_db()
		disbursement_3.load_from_db()

		self.assertEqual(disbursement_1.tranche_number, 1)
		self.assertEqual(disbursement_2.tranche_number, 2)
		self.assertEqual(disbursement_3.tranche_number, 0)

		schedules_after = frappe.get_all(
			"Loan Repayment Schedule",
			filters={"loan": loan.name, "docstatus": 1},
			fields=["status", "loan_disbursement"],
		)
		status_map_after = {s.loan_disbursement: s.status for s in schedules_after}

		self.assertEqual(status_map_after.get(disbursement_1.name), "Outdated")
		self.assertEqual(status_map_after.get(disbursement_2.name), "Active")

	def get_schedule_status(self):
		"""{schedule name: status} of the submitted schedules of the loan, oldest first"""
		return dict(
			frappe.get_all(
				"Loan Repayment Schedule",
				filters={"loan": self.loan, "docstatus": 1},
				fields=["name", "status"],
				order_by="creation",
				as_list=True,
			)
		)

	def make_tranche(self, amount, disbursement_date):
		return make_loan_disbursement_entry(
			self.loan, amount, disbursement_date=disbursement_date, repayment_start_date="2024-08-05"
		)

	def make_prepayment(self, value_date, loan_disbursement=None):
		repayment = create_repayment_entry(
			self.loan, value_date, 10000, repayment_type="Pre Payment", loan_disbursement=loan_disbursement
		)
		repayment.submit()
		return repayment

	def test_one_active_schedule_after_prepayment_and_cancelled_tranche(self):
		self.make_tranche(50000, "2024-07-01")
		self.make_prepayment("2024-07-10")
		self.assertEqual(list(self.get_schedule_status().values()), ["Rescheduled", "Active"])

		tranche_2 = self.make_tranche(20000, "2024-07-20")
		self.assertEqual(
			list(self.get_schedule_status().values()), ["Rescheduled", "Outdated", "Active"]
		)

		tranche_2.reload()
		tranche_2.cancel()

		schedules = self.get_schedule_status()
		self.assertEqual(list(schedules.values()), ["Rescheduled", "Active"])

		# the installment is demanded once, from the prepayment schedule
		process_daily_loan_demands(posting_date="2024-08-05", loan=self.loan)
		demands = frappe.get_all(
			"Loan Demand",
			filters={"loan": self.loan, "docstatus": 1, "demand_date": "2024-08-05"},
			fields=["demand_subtype", "loan_repayment_schedule"],
		)
		self.assertCountEqual([d.demand_subtype for d in demands], ["Interest", "Principal"])
		self.assertEqual({d.loan_repayment_schedule for d in demands}, {list(schedules)[-1]})

	def test_one_active_schedule_after_prepayment_and_backdated_tranche(self):
		self.make_tranche(50000, "2024-07-10")
		self.make_prepayment("2024-07-15")
		self.make_tranche(20000, "2024-07-05")

		self.assertEqual(
			list(self.get_schedule_status().values()), ["Rescheduled", "Active", "Outdated"]
		)

	def test_one_active_schedule_after_cancelling_prepaid_tranche_and_prepayment(self):
		self.make_tranche(50000, "2024-07-01")
		tranche_2 = self.make_tranche(20000, "2024-07-10")
		prepayment = self.make_prepayment("2024-07-15")

		# both schedules of the cancelled tranche are cancelled with it
		tranche_2.reload()
		tranche_2.cancel()
		self.assertEqual(list(self.get_schedule_status().values()), ["Active"])

		prepayment.reload()
		prepayment.cancel()
		self.assertEqual(list(self.get_schedule_status().values()), ["Active"])

	def test_one_active_schedule_after_cancelling_prepayment_replaced_by_tranche(self):
		self.make_tranche(50000, "2024-07-01")
		self.make_prepayment("2024-07-15")
		prepayment_2 = self.make_prepayment("2024-07-20")
		self.make_tranche(20000, "2024-07-12")
		self.assertEqual(
			list(self.get_schedule_status().values()), ["Rescheduled", "Rescheduled", "Outdated", "Active"]
		)

		prepayment_2.reload()
		prepayment_2.cancel()
		self.assertEqual(
			list(self.get_schedule_status().values()), ["Rescheduled", "Rescheduled", "Active"]
		)

	def test_one_active_schedule_after_cancelling_prepayment_of_earlier_tranche(self):
		tranche_1 = self.make_tranche(50000, "2024-07-01")
		prepayment = self.make_prepayment("2024-07-10", loan_disbursement=tranche_1.name)
		self.make_tranche(20000, "2024-07-20")

		prepayment.reload()
		prepayment.cancel()
		self.assertEqual(list(self.get_schedule_status().values()), ["Rescheduled", "Active"])

	def test_restructured_schedule_stays_active_on_cancel_of_earlier_tranche(self):
		tranche_1 = self.make_tranche(50000, "2024-07-01")
		self.make_tranche(50000, "2024-07-10")
		restructure = create_loan_restructure(
			loan=self.loan,
			restructure_date="2024-07-15",
			repayment_start_date="2024-08-05",
			treatment_of_normal_interest="Add To First EMI",
			unaccrued_interest_treatment="Add To First EMI",
			new_repayment_method="Repay Over Number of Periods",
			new_repayment_period_in_months=12,
			waive_off_restructure_charges=1,
		)
		restructure.status = "Approved"
		restructure.save()
		self.assertEqual(
			list(self.get_schedule_status().values()), ["Outdated", "Restructured", "Active"]
		)

		tranche_1.reload()
		tranche_1.cancel()
		self.assertEqual(list(self.get_schedule_status().values()), ["Restructured", "Active"])

	def test_cancel_prepayment_after_its_disbursement(self):
		disbursement = self.make_tranche(50000, "2024-07-01")
		prepayment = self.make_prepayment("2024-07-10")

		disbursement.reload()
		disbursement.cancel()
		self.assertEqual(self.get_schedule_status(), {})

		prepayment.reload()
		prepayment.cancel()
		self.assertEqual(prepayment.docstatus, 2)
		self.assertEqual(self.get_schedule_status(), {})

	def test_cancel_on_loan_disbursement_with_missing_repayment_schedule(self):
		loan = frappe.get_doc("Loan", self.loan)

		disbursement = make_loan_disbursement_entry(
			loan.name,
			loan.loan_amount,
			disbursement_date="2024-06-25",
			repayment_start_date="2024-07-15",
		)

		schedule_name = frappe.db.get_value(
			"Loan Repayment Schedule",
			{"loan_disbursement": disbursement.name, "docstatus": 1},
			"name",
		)
		schedule = frappe.get_doc("Loan Repayment Schedule", schedule_name)

		self.assertRaises(frappe.ValidationError, schedule.cancel)

		frappe.db.sql("delete from `tabRepayment Schedule` where parent=%s", schedule_name)
		frappe.db.sql("delete from `tabLoan Repayment Schedule` where name=%s", schedule_name)

		disbursement.cancel()

		disbursement.load_from_db()
		loan.reload()
		self.assertEqual(disbursement.docstatus, 2)
		self.assertEqual(loan.status, "Sanctioned")
		self.assertEqual(loan.total_payment, 0)
		self.assertEqual(loan.total_interest_payable, 0)

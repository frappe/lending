# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.query_builder import functions as fn
from frappe.query_builder.functions import Cast
from frappe.utils import (
	add_days,
	add_months,
	cint,
	date_diff,
	flt,
	get_datetime,
	get_first_day_of_week,
	get_last_day,
	getdate,
	nowdate,
)

from erpnext.accounts.general_ledger import make_reverse_gl_entries

from lending.loan_management.controllers.loan_controller import LoanController
from lending.loan_management.doctype.loan_demand.loan_demand import create_loan_demand
from lending.loan_management.doctype.loan_product.loan_product import get_loan_product_accounts
from lending.loan_management.utils import (
	async_gl_reversal_enabled,
	gl_consolidation_enabled,
	loan_accounting_enabled,
)
from lending.utils import daterange

THIRTY_DAY_CONVENTIONS = ("30/360", "30/365")


class LoanInterestAccrual(LoanController):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		accrual_date: DF.Date | None
		accrual_type: DF.Literal["Regular", "Repayment", "Disbursement", "Credit Adjustment", "Debit Adjustment", "Refund"]
		additional_interest_amount: DF.Currency
		additional_interest_suspense_entry: DF.Link | None
		amended_from: DF.Link | None
		applicant: DF.DynamicLink | None
		applicant_type: DF.Literal["Employee", "Member", "Customer"]
		base_amount: DF.Currency
		company: DF.Link | None
		cost_center: DF.Link | None
		interest_amount: DF.Currency
		interest_type: DF.Literal["Normal Interest", "Penal Interest"]
		is_gl_cancelled: DF.Check
		is_imported: DF.Check
		is_npa: DF.Check
		is_term_loan: DF.Check
		last_accrual_date: DF.Date | None
		loan: DF.Link
		loan_demand: DF.Link | None
		loan_disbursement: DF.Link | None
		loan_product: DF.Link | None
		loan_repayment_schedule: DF.Link | None
		loan_repayment_schedule_detail: DF.Data | None
		normal_interest_journal_entry: DF.Link | None
		posting_date: DF.Datetime | None
		process_loan_interest_accrual: DF.Link | None
		rate_of_interest: DF.Float
		start_date: DF.Datetime | None
		unmark_npa: DF.Check
	# end: auto-generated types

	def validate(self):
		if not self.posting_date:
			self.posting_date = nowdate()

		self.accrual_date = nowdate()

		if not self.interest_amount:
			frappe.throw(_("Interest Amount is mandatory"))

		if not self.last_accrual_date:
			self.last_accrual_date = get_last_accrual_date(
				self.loan,
				self.posting_date,
				self.interest_type,
				loan_disbursement=self.loan_disbursement,
			)

		if self.interest_type == "Normal Interest" and not self.flags.overlapping_accruals_checked:
			self.validate_overlapping_accruals()
			self.flags.overlapping_accruals_checked = True

	def validate_overlapping_accruals(self):
		if self.interest_type != "Normal Interest":
			return

		loan_interest_accrual_doc = frappe.qb.DocType("Loan Interest Accrual")
		query = (
			frappe.qb.from_(loan_interest_accrual_doc)
			.where(loan_interest_accrual_doc.docstatus == 1)
			.where(loan_interest_accrual_doc.loan == self.loan)
			.where(loan_interest_accrual_doc.loan_disbursement == self.loan_disbursement)
			.where(loan_interest_accrual_doc.interest_type == "Normal Interest")
			.where(
				Cast(loan_interest_accrual_doc.posting_date, "date") >= getdate(self.start_date)
			)  # checking for
			.where(
				Cast(loan_interest_accrual_doc.start_date, "date") <= getdate(self.posting_date)
			)  # overlaps
			.select(
				loan_interest_accrual_doc.name,
				loan_interest_accrual_doc.start_date,
				loan_interest_accrual_doc.posting_date,
			)
		)

		overlapping_accruals = query.run(as_list=True)
		if overlapping_accruals:
			frappe.throw(
				_(
					"There are overlapping accruals here {}, the current acrrual date gets accrued from {} to {}"
				).format(overlapping_accruals, self.start_date, self.posting_date)
			)

	def on_submit(self):
		from lending.loan_management.doctype.loan.loan import make_suspense_journal_entry

		self.make_gl_entries()
		if self.is_npa and not self.unmark_npa:
			# Deferred to the monthly consolidation job when consolidation is enabled.
			if gl_consolidation_enabled(self.company, self.posting_date):
				return

			if self.interest_type == "Normal Interest":
				is_penal = False
			else:
				is_penal = True

			loan_status = frappe.db.get_value("Loan", self.loan, "status")

			if loan_status != "Written Off":
				normal_interest_jv, additional_interest_jv = make_suspense_journal_entry(
					self.loan,
					self.company,
					self.loan_product,
					self.interest_amount,
					self.accrual_date,
					self.posting_date,
					is_penal=is_penal,
					additional_interest=self.additional_interest_amount,
				)

				self.db_set("normal_interest_journal_entry", normal_interest_jv)
				self.db_set("additional_interest_suspense_entry", additional_interest_jv)

	def on_cancel(self):
		self.ignore_linked_doctypes = ["GL Entry", "Payment Ledger Entry"]

		if not self.queue_cancel_gl() or frappe.flags.in_test:
			self.make_gl_entries(cancel=1)
			self.db_set("is_gl_cancelled", 1)

		if self.normal_interest_journal_entry and loan_accounting_enabled(self.company):
			doc = frappe.get_doc("Journal Entry", self.normal_interest_journal_entry)
			doc.flags.ignore_links = True
			if frappe.flags.on_repost:
				doc.flags.notify_update = False
			doc.cancel()

		if self.additional_interest_suspense_entry and loan_accounting_enabled(self.company):
			doc = frappe.get_doc("Journal Entry", self.additional_interest_suspense_entry)
			doc.flags.ignore_links = True
			if frappe.flags.on_repost:
				doc.flags.notify_update = False
			doc.cancel()

	def queue_cancel_gl(self):
		return async_gl_reversal_enabled(self.company, getdate())

	def make_gl_entries(self, cancel=0, adv_adj=0):
		if not loan_accounting_enabled(self.company):
			return

		# When monthly consolidation is on, defer GL for BOTH submit and cancel. The consolidation job
		# posts one voucher from build_gl_map() of deferred docs, and posts a reversing delta for docs
		# cancelled after consolidation. Posting reversal GL here (on cancel) would defeat consolidation
		# by creating per-doc GL, so we skip it and let the job net it out.
		if gl_consolidation_enabled(self.company, self.posting_date):
			return

		# Imported accruals post no GL but version 15 accruals did, so reverse only what is booked
		if cancel and self.is_imported:
			make_reverse_gl_entries(voucher_type=self.doctype, voucher_no=self.name, adv_adj=adv_adj)
			return

		gle_map = self.build_gl_map()

		if gle_map:
			super().make_gl_entries(gle_map, cancel=cancel, adv_adj=adv_adj, merge_entries=False)

	def build_gl_map(self):
		gle_map = []
		loan_status = frappe.db.get_value("Loan", self.loan, "status", cache=True)

		if loan_status == "Written Off":
			write_off_date = frappe.db.get_value(
				"Loan Write Off",
				{"loan": self.loan, "docstatus": 1},
				"value_date",
				order_by="value_date desc",
			)

			if write_off_date and getdate(self.posting_date) >= write_off_date:
				return

		precision = cint(frappe.db.get_default("currency_precision")) or 2

		cost_center = frappe.db.get_value("Loan", self.loan, "cost_center", cache=True)
		account_details = get_loan_product_accounts(
			self.loan_product,
			[
				"interest_accrued_account",
				"interest_income_account",
				"penalty_accrued_account",
				"penalty_income_account",
				"additional_interest_income",
				"additional_interest_accrued",
			],
		)

		if self.interest_type == "Normal Interest":
			receivable_account = account_details.interest_accrued_account
			income_account = account_details.interest_income_account

			if not receivable_account:
				frappe.throw(
					_("Please set Interest Accrued Account in Loan Product {0}").format(self.loan_product)
				)

			if not income_account:
				frappe.throw(
					_("Please set Interest Income Account in Loan Product {0}").format(self.loan_product)
				)
		else:
			receivable_account = account_details.penalty_accrued_account
			income_account = account_details.penalty_income_account

			if not receivable_account:
				frappe.throw(
					_("Please set Penalty Accrued Account in Loan Product {0}").format(self.loan_product)
				)

			if not income_account:
				frappe.throw(
					_("Please set Penalty Income Account in Loan Product {0}").format(self.loan_product)
				)

		if self.additional_interest_amount:
			if not account_details.additional_interest_income:
				frappe.throw(
					_(
						"Please set Additional Interest Income Account or tick Same as regular interest accounts in Loan Product {0}"
					).format(self.loan_product)
				)

			if not account_details.additional_interest_accrued:
				frappe.throw(
					_(
						"Please set Additional Interest Accrued Account or tick Same as regular interest accounts in Loan Product {0}"
					).format(self.loan_product)
				)

		if self.interest_amount:
			final_interest_amount = self.interest_amount - self.additional_interest_amount
			if flt(final_interest_amount, precision):
				gle_map.append(
					self.get_gl_dict(
						{
							"account": receivable_account,
							"against": income_account,
							"debit": final_interest_amount,
							"debit_in_account_currency": final_interest_amount,
							"against_voucher_type": "Loan",
							"against_voucher": self.loan,
							"remarks": _("Interest accrued from {0} to {1} against loan: {2}").format(
								self.last_accrual_date, self.posting_date, self.loan
							),
							"cost_center": cost_center,
							"posting_date": self.accrual_date if self.docstatus == 1 else getdate(),
						}
					)
				)

				gle_map.append(
					self.get_gl_dict(
						{
							"account": income_account,
							"against": receivable_account,
							"credit": final_interest_amount,
							"credit_in_account_currency": final_interest_amount,
							"against_voucher_type": "Loan",
							"against_voucher": self.loan,
							"remarks": ("Interest accrued from {0} to {1} against loan: {2}").format(
								self.last_accrual_date, self.posting_date, self.loan
							),
							"cost_center": cost_center,
							"posting_date": self.accrual_date if self.docstatus == 1 else getdate(),
						}
					)
				)

		if flt(self.additional_interest_amount, precision):
			gle_map.append(
				self.get_gl_dict(
					{
						"account": account_details.additional_interest_accrued,
						"against": account_details.additional_interest_income,
						"debit": self.additional_interest_amount,
						"debit_in_account_currency": self.additional_interest_amount,
						"against_voucher_type": "Loan",
						"against_voucher": self.loan,
						"remarks": _("Interest accrued from {0} to {1} against loan: {2}").format(
							self.last_accrual_date, self.posting_date, self.loan
						),
						"cost_center": cost_center,
						"posting_date": self.accrual_date if self.docstatus == 1 else getdate(),
					}
				)
			)

			gle_map.append(
				self.get_gl_dict(
					{
						"account": account_details.additional_interest_income,
						"against": income_account,
						"credit": self.additional_interest_amount,
						"credit_in_account_currency": self.additional_interest_amount,
						"against_voucher_type": "Loan",
						"against_voucher": self.loan,
						"remarks": ("Interest accrued from {0} to {1} against loan: {2}").format(
							self.last_accrual_date, self.posting_date, self.loan
						),
						"cost_center": cost_center,
						"posting_date": self.accrual_date if self.docstatus == 1 else getdate(),
					}
				)
			)

		return gle_map


# For Eg: If Loan disbursement date is '01-09-2019' and disbursed amount is 1000000 and
# rate of interest is 13.5 then first loan interest accrual will be on '01-10-2019'
# which means interest will be accrued for 30 days which should be equal to 11095.89
def calculate_accrual_amount_for_loans(
	loan,
	posting_date,
	process_loan_interest=None,
	accrual_type=None,
	is_future_accrual=0,
	accrual_date=None,
	loan_disbursement=None,
	loan_accrual_frequency=None,
	accrue_till_posting_date=False,
):
	from lending.loan_management.doctype.loan_repayment.loan_repayment import (
		get_pending_principal_amount,
	)

	posting_date = getdate(posting_date)
	accrual_date = getdate(accrual_date)

	total_payable_interest = 0

	if loan_accrual_frequency is None:
		loan_accrual_frequency = frappe.db.get_value("Company", loan.company, "loan_accrual_frequency")

	if loan.is_term_loan:
		parent_wise_schedules, last_accrual_date_map = get_overlapping_dates(
			loan.name,
			posting_date,
			loan_accrual_frequency,
			loan_disbursement=loan_disbursement,
			include_posting_date=accrue_till_posting_date,
		)

		total_payable_interest = process_loan_interest_accrual_per_schedule(
			parent_wise_schedules,
			loan,
			last_accrual_date_map,
			is_future_accrual=is_future_accrual,
			process_loan_interest=process_loan_interest,
			accrual_type=accrual_type,
		)
	else:
		last_accrual_date = get_last_accrual_date(
			loan.name, posting_date, "Normal Interest", loan_disbursement=loan_disbursement
		)

		no_of_days = date_diff(posting_date or nowdate(), last_accrual_date)
		if no_of_days <= 0:
			return

		pending_principal_amount = get_pending_principal_amount(loan)
		from_date = add_days(last_accrual_date, 1)

		payable_interest = get_interest_amount(
			no_of_days,
			principal_amount=pending_principal_amount,
			rate_of_interest=loan.rate_of_interest,
			company=loan.company,
			posting_date=posting_date,
			starts_on_disbursement_date=is_thirty_day_convention(loan.company)
			and is_first_disbursement_date(loan.name, from_date),
		)

		if payable_interest > 0:
			make_loan_interest_accrual_entry(
				loan.name,
				pending_principal_amount,
				payable_interest,
				process_loan_interest,
				last_accrual_date,
				posting_date,
				accrual_type,
				"Normal Interest",
				loan.rate_of_interest,
			)

	if is_future_accrual:
		return total_payable_interest


def get_accrual_frequency_breaks(last_accrual_date, accrual_date, loan_accrual_frequency):
	last_accrual_date = getdate(last_accrual_date)
	accrual_date = getdate(accrual_date)
	out = []
	if loan_accrual_frequency == "Daily":
		current_date = add_days(last_accrual_date, 1)
		day_delta = 1
	elif loan_accrual_frequency == "Weekly":
		current_date = add_days(get_first_day_of_week(last_accrual_date), 7)
		day_delta = 7
	elif loan_accrual_frequency == "Monthly":
		current_date = get_last_day(last_accrual_date)
		day_delta = 1
	else:
		frappe.throw(_("Loan Accrual Frequency not set in the Company DocType."))

	while current_date <= accrual_date:
		if loan_accrual_frequency in ("Daily", "Weekly"):
			out.append(current_date)
			current_date = add_days(current_date, day_delta)
		elif loan_accrual_frequency == "Monthly":
			out.append(current_date)
			current_date = get_last_day(add_months(current_date, 1))
	return out


# Continuation of calculate_accrual_amount_for_loans for term loans
# Broken for reusability
def process_loan_interest_accrual_per_schedule(
	parent_wise_schedules,
	loan,
	last_accrual_date_map,
	is_future_accrual=False,
	process_loan_interest=None,
	accrual_type=None,
):
	precision = cint(frappe.db.get_default("currency_precision")) or 2
	total_payable_interest = 0
	thirty_day_convention = is_thirty_day_convention(loan.company)

	for parent in parent_wise_schedules:
		for payment_date in parent_wise_schedules[parent]:
			last_accrual_date_for_schedule = last_accrual_date_map.get(parent)
			pending_principal_amount = get_principal_amount_for_term_loan(parent, payment_date)
			payable_interest = get_interest_for_term(
				loan.company,
				loan.rate_of_interest,
				pending_principal_amount,
				last_accrual_date_for_schedule,
				payment_date,
				starts_on_disbursement_date=thirty_day_convention
				and is_schedule_disbursement_date(parent, last_accrual_date_for_schedule),
			)

			if payable_interest > 0:
				total_payable_interest += payable_interest
				if not is_future_accrual:
					make_loan_interest_accrual_entry(
						loan.name,
						pending_principal_amount,
						flt(payable_interest, precision),
						process_loan_interest,
						last_accrual_date_for_schedule,
						payment_date,
						accrual_type,
						"Normal Interest",
						loan.rate_of_interest,
						loan_repayment_schedule=parent,
						accrual_date=payment_date,
					)

				last_accrual_date_map[parent] = add_days(payment_date, 1)

	return total_payable_interest


def is_posting_date_accrual_day(loan_accrual_frequency, posting_date):
	day_of_the_month = getdate(posting_date).day
	weekday = getdate(posting_date).weekday()
	match loan_accrual_frequency:
		case "Daily":
			return True
		case "Weekly":
			if weekday == 0:
				return True
		case "Monthly":
			if day_of_the_month == 1:
				return True
	return False


def get_interest_for_term(
	company, rate_of_interest, pending_principal_amount, from_date, to_date, starts_on_disbursement_date=False
):
	no_of_days = date_diff(to_date, from_date) + 1
	payable_interest = get_interest_amount(
		no_of_days,
		principal_amount=pending_principal_amount,
		rate_of_interest=rate_of_interest,
		company=company,
		posting_date=to_date,
		starts_on_disbursement_date=starts_on_disbursement_date,
	)

	return payable_interest


def make_loan_interest_accrual_entry(
	loan,
	base_amount,
	interest_amount,
	process_loan_interest,
	start_date,
	posting_date,
	accrual_type,
	interest_type,
	rate_of_interest,
	loan_demand=None,
	loan_repayment_schedule=None,
	additional_interest=0,
	accrual_date=None,
	loan_repayment_schedule_detail=None,
	loan_disbursement=None,
	is_imported=False,
):
	precision = cint(frappe.db.get_default("currency_precision")) or 2
	if flt(interest_amount, precision) > 0:
		loan_interest_accrual = frappe.new_doc("Loan Interest Accrual")
		loan_interest_accrual.loan = loan
		loan_interest_accrual.interest_amount = flt(interest_amount, precision)
		loan_interest_accrual.base_amount = flt(base_amount, precision)
		loan_interest_accrual.posting_date = posting_date or nowdate()
		loan_interest_accrual.start_date = start_date
		loan_interest_accrual.process_loan_interest_accrual = process_loan_interest
		loan_interest_accrual.accrual_type = accrual_type
		loan_interest_accrual.interest_type = interest_type
		loan_interest_accrual.rate_of_interest = rate_of_interest
		loan_interest_accrual.loan_demand = loan_demand
		loan_interest_accrual.loan_repayment_schedule = loan_repayment_schedule
		loan_interest_accrual.additional_interest_amount = additional_interest
		loan_interest_accrual.accrual_date = accrual_date
		loan_interest_accrual.loan_repayment_schedule_detail = loan_repayment_schedule_detail
		loan_interest_accrual.loan_disbursement = loan_disbursement
		loan_interest_accrual.is_imported = is_imported

		if frappe.flags.on_repost:
			loan_interest_accrual.flags.notify_update = False

		loan_interest_accrual.save()
		loan_interest_accrual.submit()


def get_overlapping_dates(
	loan, posting_date, loan_accrual_frequency, loan_disbursement=None, include_posting_date=False
):
	parent_wise_schedules, maturity_map, accrual_schedule_map = get_parent_wise_dates(
		loan, posting_date, loan_accrual_frequency, loan_disbursement=loan_disbursement
	)

	# Merge accrual_frequency_breaks into repayment_schedule breaks and get all unique dates
	for schedule_parent in parent_wise_schedules:
		# accruals only till maturity_date
		accrual_frequency_breaks = get_accrual_frequency_breaks(
			accrual_schedule_map.get(schedule_parent), posting_date, loan_accrual_frequency
		)

		maturity_date = maturity_map[schedule_parent]

		if not maturity_date:
			continue

		accrual_frequency_breaks = [x for x in accrual_frequency_breaks if x < maturity_date]

		# without it, the days after the last break are left out when no break falls before this date
		if include_posting_date and getdate(posting_date) < getdate(maturity_date):
			accrual_frequency_breaks.append(getdate(posting_date))

		parent_wise_schedules[schedule_parent].extend((accrual_frequency_breaks))
		parent_wise_schedules[schedule_parent] = list(set(parent_wise_schedules[schedule_parent]))
		parent_wise_schedules[schedule_parent].sort()

	return parent_wise_schedules, accrual_schedule_map


def get_principal_amount_for_term_loan(repayment_schedule, date):
	principal_amount = frappe.db.get_value(
		"Repayment Schedule",
		{"parent": repayment_schedule, "payment_date": ("<=", date)},
		"balance_loan_amount",
		order_by="payment_date DESC",
	)

	if not principal_amount:
		principal_amount = frappe.db.get_value(
			"Loan Repayment Schedule", repayment_schedule, "current_principal_amount", cache=True
		)

	return principal_amount


def calculate_penal_interest_for_loans(
	loan,
	posting_date,
	process_loan_interest=None,
	accrual_type=None,
	is_future_accrual=0,
	loan_disbursement=None,
	one_entry_per_demand=False,
):
	"""With one_entry_per_demand, all days of a demand are booked as one entry, not one per day."""
	from lending.loan_management.doctype.loan_repayment.loan_repayment import get_unpaid_demands

	precision = cint(frappe.db.get_default("currency_precision")) or 2

	loan_product = loan.loan_product
	freeze_date = loan.freeze_date
	penal_interest_rate = loan.penalty_charges_rate

	if not penal_interest_rate:
		penal_interest_rate = frappe.get_value(
			"Loan Product", loan_product, "penalty_interest_rate", cache=True
		)

	if flt(penal_interest_rate, precision) <= 0:
		return 0

	demands = get_unpaid_demands(loan.name, posting_date, emi_wise=True)

	grace_period_days = cint(
		frappe.get_value("Loan Product", loan_product, "grace_period_in_days", cache=True)
	)
	# Constant for the loan; fetch once instead of re-reading it for every day in the loop below.
	interest_day_count_convention = frappe.get_cached_value(
		"Company", loan.company, "interest_day_count_convention"
	)
	total_penal_interest = 0

	if freeze_date and getdate(freeze_date) < getdate(posting_date):
		posting_date = freeze_date

	principal_amount_map = {}
	repayment_schedule_details = [d.repayment_schedule_detail for d in demands if d.repayment_schedule_detail]
	if repayment_schedule_details:
		for row in frappe.db.get_all(
			"Loan Demand",
			filters={
				"loan": loan.name,
				"repayment_schedule_detail": ("in", repayment_schedule_details),
				"demand_type": "EMI",
				"demand_subtype": "Principal",
			},
			fields=["repayment_schedule_detail", "outstanding_amount"],
			order_by="creation desc",
		):
			if row.repayment_schedule_detail not in principal_amount_map:
				principal_amount_map[row.repayment_schedule_detail] = row.outstanding_amount

	# Batch-fetch the last Penal Interest accrual date per repayment_schedule_detail
	# instead of one query per demand below. Split into a lock query and a separate
	# aggregate query since PostgreSQL rejects FOR UPDATE combined with GROUP BY.
	last_accrual_date_map = {}
	if repayment_schedule_details:
		LoanInterestAccrual = DocType("Loan Interest Accrual")
		base_filters = (
			(LoanInterestAccrual.loan == loan.name)
			& (LoanInterestAccrual.docstatus == 1)
			& (LoanInterestAccrual.interest_type == "Penal Interest")
			& (LoanInterestAccrual.loan_repayment_schedule_detail.isin(repayment_schedule_details))
		)
		if loan_disbursement:
			base_filters = base_filters & (LoanInterestAccrual.loan_disbursement == loan_disbursement)

		(
			frappe.qb.from_(LoanInterestAccrual)
			.select(LoanInterestAccrual.name)
			.where(base_filters)
			.for_update()
		).run()

		accrual_query = (
			frappe.qb.from_(LoanInterestAccrual)
			.select(
				LoanInterestAccrual.loan_repayment_schedule_detail,
				fn.Max(LoanInterestAccrual.posting_date).as_("last_posting_date"),
			)
			.where(base_filters)
			.groupby(LoanInterestAccrual.loan_repayment_schedule_detail)
		)

		for row in accrual_query.run(as_dict=True):
			last_accrual_date_map[row.loan_repayment_schedule_detail] = row.last_posting_date

	for demand in demands:
		penal_interest_amount = 0
		additional_interest = 0
		on_migrate = False

		if getdate(posting_date) >= add_days(getdate(demand.demand_date), grace_period_days):
			if demand.repayment_schedule_detail:
				last_accrual_date = last_accrual_date_map.get(demand.repayment_schedule_detail)
			else:
				last_accrual_date = get_last_accrual_date(
					loan.name,
					posting_date,
					"Penal Interest",
					loan_disbursement=loan_disbursement,
				)

			if not last_accrual_date:
				last_accrual_date = get_last_accrual_date(
					loan.name,
					posting_date,
					"Penal Interest",
					demand=demand.name,
				)
				on_migrate = True

			if not last_accrual_date:
				from_date = demand.demand_date
			elif on_migrate:
				from_date = last_accrual_date
				if getdate(from_date) <= getdate(demand.demand_date):
					from_date = demand.demand_date
			else:
				from_date = add_days(last_accrual_date, 1)

			principal_amount = principal_amount_map.get(demand.repayment_schedule_detail)

			if not principal_amount:
				continue

			pending_amount = flt(demand.pending_amount)

			per_day_interest_cache = {}
			combined_amounts = frappe._dict(penal_interest=0, penalty=0, additional_interest=0)

			for current_date in daterange(getdate(from_date), getdate(posting_date)):

				penal_interest_amount = get_per_day_interest(
					pending_amount,
					penal_interest_rate,
					loan.company,
					current_date,
					interest_day_count_convention=interest_day_count_convention,
				)

				if flt(penal_interest_amount, precision) > 0:
					total_penal_interest += penal_interest_amount

					year = getdate(current_date).year
					per_day_interest = per_day_interest_cache.get(year)
					if per_day_interest is None:
						per_day_interest = get_per_day_interest(
							principal_amount,
							loan.rate_of_interest,
							loan.company,
							current_date,
							interest_day_count_convention=interest_day_count_convention,
						)
						per_day_interest_cache[year] = per_day_interest
					additional_interest = flt(per_day_interest, precision)
					penalty_amount = max(penal_interest_amount - additional_interest, 0)

					if one_entry_per_demand:
						combined_amounts.penal_interest += flt(penal_interest_amount, precision)
						combined_amounts.penalty += flt(penalty_amount, precision)
						combined_amounts.additional_interest += additional_interest
					elif not is_future_accrual:
						make_penal_interest_entries(
							loan,
							demand,
							penal_interest_amount,
							penalty_amount,
							additional_interest,
							penal_interest_rate,
							current_date,
							current_date,
							process_loan_interest,
							accrual_type,
						)

			if one_entry_per_demand and combined_amounts.penal_interest:
				make_penal_interest_entries(
					loan,
					demand,
					combined_amounts.penal_interest,
					combined_amounts.penalty,
					combined_amounts.additional_interest,
					penal_interest_rate,
					from_date,
					posting_date,
					process_loan_interest,
					accrual_type,
				)

	if is_future_accrual:
		return total_penal_interest


def validate_date_after_migrated_penalty(loan, date, loan_disbursement=None):
	"""Penalty of overdue installments is booked as one entry per installment while migrating,
	so an entry dated inside it would cancel or miss the whole penalty."""
	booked_till = frappe.db.get_default("migrated_penalty_booked_till")
	date = getdate(date)
	if not booked_till or date > getdate(booked_till):
		return

	filters = {
		"loan": loan,
		"docstatus": 1,
		"interest_type": "Penal Interest",
		"start_date": ("<", date),
		"posting_date": (">=", date),
	}
	if loan_disbursement:
		filters["loan_disbursement"] = loan_disbursement

	if frappe.db.exists("Loan Interest Accrual", filters):
		frappe.throw(
			_("Penalty of loan {0} till {1} was booked as one entry while migrating, so the date must be after {1}.").format(
				frappe.bold(loan), frappe.bold(getdate(booked_till))
			),
			title=_("Date Before Migration"),
		)


def make_penal_interest_entries(
	loan,
	demand,
	penal_interest_amount,
	penalty_amount,
	additional_interest,
	penal_interest_rate,
	start_date,
	posting_date,
	process_loan_interest,
	accrual_type,
):
	precision = cint(frappe.db.get_default("currency_precision")) or 2

	make_loan_interest_accrual_entry(
		loan.name,
		demand.pending_amount,
		penal_interest_amount,
		process_loan_interest,
		start_date,
		posting_date,
		accrual_type,
		"Penal Interest",
		penal_interest_rate,
		loan_demand=demand.name,
		additional_interest=additional_interest,
		loan_disbursement=demand.loan_disbursement,
		loan_repayment_schedule_detail=demand.repayment_schedule_detail,
	)

	if loan.status == "Written Off":
		return

	if penalty_amount > 0:
		create_loan_demand(
			loan.name,
			add_days(posting_date, 1),
			"Penalty",
			"Penalty",
			penalty_amount,
			loan_repayment_schedule=demand.loan_repayment_schedule,
			loan_disbursement=demand.loan_disbursement,
		)

	if flt(additional_interest, precision) > 0:
		create_loan_demand(
			loan.name,
			add_days(posting_date, 1),
			"Additional Interest",
			"Additional Interest",
			additional_interest,
			loan_repayment_schedule=demand.loan_repayment_schedule,
			loan_disbursement=demand.loan_disbursement,
		)


def make_accrual_interest_entry_for_loans(
	posting_date,
	process_loan_interest=None,
	loan=None,
	loan_product=None,
	accrual_type="Regular",
	accrual_date=None,
	limit=0,
	company=None,
	from_demand=False,
	loan_disbursement=None,
):

	loan_doc = frappe.qb.DocType("Loan")

	query = (
		frappe.qb.from_(loan_doc)
		.select(
			loan_doc.name,
			loan_doc.total_payment,
			loan_doc.total_amount_paid,
			loan_doc.debit_adjustment_amount,
			loan_doc.credit_adjustment_amount,
			loan_doc.refund_amount,
			loan_doc.loan_account,
			loan_doc.interest_income_account,
			loan_doc.penalty_income_account,
			loan_doc.loan_amount,
			loan_doc.is_term_loan,
			loan_doc.status,
			loan_doc.disbursement_date,
			loan_doc.disbursed_amount,
			loan_doc.applicant_type,
			loan_doc.applicant,
			loan_doc.rate_of_interest,
			loan_doc.total_interest_payable,
			loan_doc.written_off_amount,
			loan_doc.total_principal_paid,
			loan_doc.repayment_start_date,
			loan_doc.company,
			loan_doc.freeze_account,
			loan_doc.freeze_date,
			loan_doc.loan_product,
			loan_doc.penalty_charges_rate,
			loan_doc.repayment_schedule_type,
			loan_doc.no_interest_till_month_end,
		)
		.where(loan_doc.docstatus == 1)
		.where(loan_doc.status.isin(["Disbursed", "Partially Disbursed", "Active", "Written Off"]))
		.where(
			(loan_doc.excess_amount_paid <= 0) | (loan_doc.repayment_schedule_type == "Line of Credit")
		)
		.where((loan_doc.loan_product.isnotnull()) & (loan_doc.loan_product != ""))
	)

	if loan:
		query = query.where(loan_doc.name == loan)

	if loan_product:
		query = query.where(loan_doc.loan_product == loan_product)

	if company:
		query = query.where(loan_doc.company == company)

	if limit:
		query = query.limit(limit)

	open_loans = query.run(as_dict=1)
	if loan:
		process_interest_accrual_batch(
			open_loans,
			posting_date,
			process_loan_interest,
			accrual_type,
			accrual_date,
			from_demand=from_demand,
			loan_disbursement=loan_disbursement,
		)
	else:
		BATCH_SIZE = 3000
		batch_list = list(get_batches(open_loans, BATCH_SIZE))
		for batch in batch_list:
			frappe.enqueue(
				process_interest_accrual_batch,
				loans=batch,
				posting_date=posting_date,
				process_loan_interest=process_loan_interest,
				accrual_type=accrual_type,
				accrual_date=accrual_date,
				queue="long",
				enqueue_after_commit=True,
				loan_disbursement=loan_disbursement,
			)


def get_batches(open_loans, batch_size):
	for i in range(0, len(open_loans), batch_size):
		yield open_loans[i : i + batch_size]


def process_interest_accrual_batch(
	loans,
	posting_date,
	process_loan_interest,
	accrual_type,
	accrual_date,
	from_demand=False,
	loan_disbursement=None,
):
	accrual_frequency_map = {}

	for loan in loans:
		if loan.company not in accrual_frequency_map:
			accrual_frequency_map[loan.company] = get_loan_accrual_frequency(loan.company)
		loan_accrual_frequency = accrual_frequency_map[loan.company]

		try:
			if not from_demand:
				calculate_penal_interest_for_loans(
					loan,
					loan.freeze_date or posting_date,
					process_loan_interest=process_loan_interest,
					accrual_type=accrual_type,
					loan_disbursement=loan_disbursement,
				)
			calculate_accrual_amount_for_loans(
				loan,
				loan.freeze_date or posting_date,
				process_loan_interest=process_loan_interest,
				accrual_type=accrual_type,
				accrual_date=accrual_date,
				loan_accrual_frequency=loan_accrual_frequency,
				loan_disbursement=loan_disbursement,
			)

			if len(loans) > 1:
				frappe.db.commit()

		except Exception as e:
			if len(loans) > 1:
				frappe.log_error(
					title="Loan Interest Accrual Error",
					message=frappe.get_traceback(),
					reference_doctype="Loan",
					reference_name=loan.name,
				)
				frappe.db.rollback()
			else:
				raise e


def get_last_accrual_date(
	loan,
	posting_date,
	interest_type,
	demand=None,
	loan_repayment_schedule=None,
	is_future_accrual=0,
	repayment_schedule_detail=None,
	loan_disbursement=None,
):
	LoanInterestAccrual = DocType("Loan Interest Accrual")

	# Max taken in Python, not SQL, since PostgreSQL rejects FOR UPDATE with MAX().
	query = (
		frappe.qb.from_(LoanInterestAccrual)
		.select(LoanInterestAccrual.posting_date)
		.where(
			(LoanInterestAccrual.loan == loan)
			& (LoanInterestAccrual.docstatus == 1)
			& (LoanInterestAccrual.interest_type == interest_type)
		)
		.for_update()
	)

	if demand:
		query = query.where(LoanInterestAccrual.loan_demand == demand)

	if repayment_schedule_detail:
		query = query.where(
			LoanInterestAccrual.loan_repayment_schedule_detail == repayment_schedule_detail
		)

	if is_future_accrual:
		query = query.where(LoanInterestAccrual.posting_date <= posting_date)

	if loan_disbursement:
		query = query.where(LoanInterestAccrual.loan_disbursement == loan_disbursement)

	posting_dates = [row[0] for row in query.run()]
	last_interest_accrual_date = max(posting_dates) if posting_dates else None

	# Imported loans with no opening interest have no imported accrual, so use the migration date.
	if not last_interest_accrual_date and interest_type == "Normal Interest" and not (demand or repayment_schedule_detail):
		last_interest_accrual_date = get_migration_date(loan, loan_disbursement=loan_disbursement)

	if loan_repayment_schedule:
		if last_interest_accrual_date:
			return add_days(last_interest_accrual_date, 1)
		else:
			dates = frappe.db.get_value(
				"Loan Repayment Schedule",
				loan_repayment_schedule,
				["moratorium_end_date", "posting_date", "moratorium_type"],
				as_dict=1,
			)

			if dates.moratorium_type == "EMI" and dates.moratorium_end_date:
				final_date = dates.moratorium_end_date
			else:
				final_date = dates.posting_date

			no_interest_till_month_end = frappe.db.get_value(
				"Loan", loan, "no_interest_till_month_end", cache=True
			)
			if no_interest_till_month_end:
				final_date = add_days(get_last_day(final_date), 1)

			return final_date

	last_disbursement_date = get_last_disbursement_date(
		loan, posting_date, loan_disbursement=loan_disbursement
	)

	if interest_type == "Penal Interest":
		return last_interest_accrual_date

	if last_interest_accrual_date:
		if last_disbursement_date and getdate(last_disbursement_date) > getdate(
			last_interest_accrual_date
		):
			last_interest_accrual_date = add_days(last_disbursement_date, -1)

		return last_interest_accrual_date
	else:
		moratorium_details = frappe.db.get_value(
			"Loan Repayment Schedule",
			{"loan": loan, "docstatus": 1, "status": "Active"},
			["moratorium_end_date", "moratorium_type"],
			as_dict=1,
		)

		if (
			moratorium_details
			and moratorium_details.moratorium_end_date
			and moratorium_details.moratorium_type == "EMI"
			and getdate(moratorium_details.moratorium_end_date) > getdate(last_disbursement_date)
		):
			last_interest_accrual_date = add_days(moratorium_details.moratorium_end_date, 1)
		else:
			last_interest_accrual_date = add_days(last_disbursement_date, -1)

		return last_interest_accrual_date


def get_migration_date(loan, loan_disbursement=None):
	if not frappe.db.get_value("Loan", loan, "is_imported", cache=True):
		return None

	if loan_disbursement and not frappe.db.get_value("Loan Disbursement", loan_disbursement, "is_imported"):
		return None

	migration_date = frappe.db.get_value("Loan", loan, "migration_date", cache=True)
	return getdate(migration_date) if migration_date else None


def get_last_disbursement_date(loan, posting_date, loan_disbursement=None):
	LoanDisbursement = DocType("Loan Disbursement")

	schedule_type = frappe.db.get_value("Loan", loan, "repayment_schedule_type", cache=True)

	if schedule_type == "Line of Credit":
		field = fn.Min(LoanDisbursement.disbursement_date)
	else:
		field = fn.Max(LoanDisbursement.disbursement_date)

	query = (
		frappe.qb.from_(LoanDisbursement)
		.select(field)
		.where(
			(LoanDisbursement.docstatus == 1)
			& (LoanDisbursement.against_loan == loan)
			& (LoanDisbursement.disbursement_date <= posting_date)
		)
	)

	if loan_disbursement:
		query = query.where(LoanDisbursement.name == loan_disbursement)

	last_disbursement_date = query.run()[0][0]

	return last_disbursement_date


def days_in_year(year):
	days = 365

	if (year % 4 == 0) and (year % 100 != 0) or (year % 400 == 0):
		days = 366

	return days


def get_per_day_interest(
	principal_amount, rate_of_interest, company, posting_date=None, interest_day_count_convention=None
):
	if not posting_date:
		posting_date = getdate()

	if not interest_day_count_convention:
		interest_day_count_convention = frappe.get_cached_value(
			"Company", company, "interest_day_count_convention"
		)

	year_divisor = get_year_divisor(interest_day_count_convention, posting_date)

	return flt((principal_amount * rate_of_interest) / (year_divisor * 100))


def get_year_divisor(interest_day_count_convention, posting_date):
	if interest_day_count_convention in ("Actual/365", "30/365"):
		return 365
	if interest_day_count_convention in ("Actual/360", "30/360"):
		return 360

	# Default is Actual/Actual
	return days_in_year(get_datetime(posting_date).year)


def is_thirty_day_convention(company):
	return (
		frappe.get_cached_value("Company", company, "interest_day_count_convention")
		in THIRTY_DAY_CONVENTIONS
	)


def is_schedule_disbursement_date(loan_repayment_schedule, from_date):
	"""True when from_date is the 31st and the schedule starts on it with only this disbursement."""
	if getdate(from_date).day != 31:
		return False

	schedule = frappe.db.get_value(
		"Loan Repayment Schedule",
		loan_repayment_schedule,
		["posting_date", "restructure_type", "disbursed_amount", "current_principal_amount"],
		as_dict=True,
		cache=True,
	)
	return starts_on_schedule_disbursement_date(schedule, from_date)


def starts_on_schedule_disbursement_date(schedule, from_date):
	return bool(
		schedule
		and getdate(schedule.posting_date) == getdate(from_date)
		and not schedule.restructure_type
		and flt(schedule.current_principal_amount) == flt(schedule.disbursed_amount)
	)


def is_first_disbursement_date(loan, from_date):
	if getdate(from_date).day != 31:
		return False

	first_disbursement_date = frappe.db.get_value(
		"Loan Disbursement",
		{"against_loan": loan, "docstatus": 1},
		"disbursement_date",
		order_by="disbursement_date asc",
	)
	return bool(first_disbursement_date and getdate(first_disbursement_date) == getdate(from_date))


def get_interest_days(no_of_days, posting_date, convention, starts_on_disbursement_date=False):
	"""Count interest days in a calendar interval ending on posting_date (inclusive)."""
	if no_of_days <= 0:
		return 0
	if convention not in THIRTY_DAY_CONVENTIONS:
		return no_of_days

	def days_through(date):
		# The 31st adds no interest. February's last day completes the 30-day month.
		day = 30 if date == get_last_day(date) else date.day
		return date.year * 360 + (date.month - 1) * 30 + day

	end = getdate(posting_date)
	start = add_days(end, 1 - no_of_days)
	# Money lent on the 31st starts on day 30, so it still earns its first day.
	# A running balance gets nothing for the 31st.
	if starts_on_disbursement_date and start.day == 31:
		start = add_days(start, -1)

	return days_through(end) - days_through(add_days(start, -1))


def get_interest_amount(
	no_of_days,
	principal_amount=None,
	rate_of_interest=None,
	company=None,
	posting_date=None,
	interest_per_day=None,
	starts_on_disbursement_date=False,
):
	interest_day_count_convention = frappe.get_cached_value(
		"Company", company, "interest_day_count_convention"
	)

	no_of_days, year_divisor = get_interest_days_and_year_divisor(
		no_of_days,
		posting_date,
		interest_day_count_convention,
		starts_on_disbursement_date=starts_on_disbursement_date,
	)

	if not interest_per_day:
		interest_per_day = flt((principal_amount * rate_of_interest) / (year_divisor * 100))

	return interest_per_day * no_of_days


def get_interest_days_and_year_divisor(
	no_of_days, posting_date, convention, starts_on_disbursement_date=False
):
	"""Interest days and year divisor for a calendar interval ending on posting_date (inclusive)."""
	interest_days = get_interest_days(no_of_days, posting_date, convention, starts_on_disbursement_date)
	year_divisor = get_year_divisor(convention, posting_date)

	end_date = getdate(posting_date)
	start_date = add_days(end_date, 1 - no_of_days)
	if convention == "Actual/Actual" and interest_days and start_date.year != end_date.year:
		# A period across a year end counts each year's days over that year's length
		year_fraction = sum(
			(date_diff(min(end_date, getdate(f"{year}-12-31")), max(start_date, getdate(f"{year}-01-01"))) + 1)
			/ days_in_year(year)
			for year in range(start_date.year, end_date.year + 1)
		)
		year_divisor = interest_days / year_fraction

	return interest_days, year_divisor


def reverse_loan_interest_accruals(
	loan,
	posting_date,
	interest_type=None,
	loan_repayment_schedule=None,
	loan_disbursement=None,
	future_accruals=False,
	in_background=False,
):
	# Datetimes are a pain. Reverse any accruals made that day irrespective of time
	posting_date = get_datetime(getdate(posting_date))
	filters = {
		"loan": loan,
		"posting_date": (">=", posting_date),
		"docstatus": 1,
	}

	or_filters = {}

	if interest_type:
		filters["interest_type"] = interest_type

	if interest_type == "Penal Interest":
		filters["interest_type"] = ("in", ["Penal Interest", "Additional Interest"])

	if loan_repayment_schedule and not future_accruals:
		filters["loan_repayment_schedule"] = loan_repayment_schedule
	elif future_accruals:
		if loan_repayment_schedule:
			or_filters["loan_repayment_schedule"] = loan_repayment_schedule
		or_filters["posting_date"] = (">", posting_date)
		del filters["posting_date"]

	if loan_disbursement:
		filters["loan_disbursement"] = loan_disbursement

	if in_background:
		frappe.enqueue(
			cancel_accruals,
			filters=filters,
			or_filters=or_filters,
			queue="long",
			enqueue_after_commit=True,
		)
	else:
		accruals = cancel_accruals(filters, or_filters)
		return accruals


def cancel_accruals(filters, or_filters):
	accruals = (
		frappe.get_all(
			"Loan Interest Accrual", filters=filters, fields=["name", "posting_date"], or_filters=or_filters
		)
		or []
	)
	for accrual in accruals:
		accrual_doc = frappe.get_doc("Loan Interest Accrual", accrual.name, for_update=True)
		if accrual_doc.docstatus == 1:
			accrual_doc.flags.ignore_links = True
			if frappe.flags.on_repost:
				accrual_doc.flags.notify_update = False
			accrual_doc.cancel()

	return accruals


def get_loan_accrual_frequency(company):
	company_doc = frappe.qb.DocType("Company")
	query = (
		frappe.qb.from_(company_doc)
		.select(company_doc.loan_accrual_frequency)
		.where(company_doc.name == company)
	)
	loan_accrual_frequency = query.run(as_dict=True)[0]["loan_accrual_frequency"]

	if not loan_accrual_frequency:
		frappe.throw(_("Loan Accrual Frequency not set for company {0}").format(frappe.bold(company)))

	return loan_accrual_frequency


def get_parent_wise_dates(loan, posting_date, loan_accrual_frequency, loan_disbursement=None):
	filters = {"loan": loan, "docstatus": 1, "status": "Active", "posting_date": ("<=", posting_date)}

	if loan_disbursement:
		filters["loan_disbursement"] = loan_disbursement

	schedules_details = frappe.db.get_all(
		"Loan Repayment Schedule", filters=filters, fields=["name", "maturity_date"], order_by=None
	)

	schedules = [d.name for d in schedules_details]
	schedule_dates = []

	accrual_schedule_map = {}
	parent_wise_schedules = frappe._dict()

	freeze_date = frappe.db.get_value("Loan", loan, "freeze_date")
	if freeze_date and getdate(freeze_date) < getdate(posting_date):
		posting_date = freeze_date

	maturity_map = add_maturity_breaks(parent_wise_schedules, schedules_details, posting_date)

	for schedule in schedules:
		maturity_date = maturity_map.get(schedule)

		last_accrual_date = get_last_accrual_date(
			loan,
			posting_date,
			"Normal Interest",
			loan_repayment_schedule=schedule,
			loan_disbursement=loan_disbursement,
		)

		accrual_schedule_map[schedule] = last_accrual_date

		parent_wise_schedules.setdefault(schedule, [])
		if (
			getdate(last_accrual_date) < getdate(maturity_date)
			and getdate(last_accrual_date) <= posting_date
			and loan_accrual_frequency == "Daily"
		):
			parent_wise_schedules[schedule].append(getdate(last_accrual_date))

		schedule_filters = {
			"parent": schedule,
			"payment_date": ("between", [last_accrual_date, posting_date]),
		}

		schedule_dates.extend(
			frappe.db.get_all(
				"Repayment Schedule",
				filters=schedule_filters,
				fields=["payment_date", "parent"],
				order_by="payment_date",
			)
			or []
		)

	for schedule_date in schedule_dates:
		parent_wise_schedules.setdefault(schedule_date.parent, [])
		accrual_date = add_days(schedule_date.payment_date, -1)
		parent_wise_schedules[schedule_date.parent].append(accrual_date)

	if (
		schedules
		and freeze_date
		and last_accrual_date
		and getdate(last_accrual_date) < getdate(freeze_date)
	):
		freeze_accrual_date = freeze_date
		parent_wise_schedules.setdefault(schedules[0], [])
		if freeze_accrual_date not in parent_wise_schedules[schedules[0]]:
			parent_wise_schedules[schedules[0]].append(freeze_accrual_date)

	return parent_wise_schedules, maturity_map, accrual_schedule_map


def add_maturity_breaks(parent_wise_schedules, schedules_details, posting_date):
	maturity_map = {}
	for schedule in schedules_details:
		parent_wise_schedules.setdefault(schedule.name, [])
		maturity_date = schedule.get("maturity_date")
		maturity_map[schedule.name] = maturity_date
		if maturity_date and getdate(maturity_date) <= getdate(posting_date):
			to_accrual_date = add_days(maturity_date, -1)
			parent_wise_schedules[schedule.name].append(getdate(to_accrual_date))

	return maturity_map


def on_doctype_update():
	frappe.db.add_index(
		"Loan Interest Accrual",
		["loan", "docstatus", "interest_type", "posting_date"],
	)

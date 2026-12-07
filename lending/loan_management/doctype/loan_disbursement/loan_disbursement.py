# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.query_builder import functions as fn
from frappe.utils import (
	add_days,
	add_months,
	cint,
	date_diff,
	flt,
	get_datetime,
	get_last_day,
	getdate,
	nowdate,
)

import erpnext
from erpnext.accounts.general_ledger import process_gl_map
from erpnext.controllers.sales_and_purchase_return import make_return_doc

from lending.loan_management.controllers.loan_controller import LoanController
from lending.loan_management.doctype.loan.loan import get_cyclic_date
from lending.loan_management.doctype.loan_demand.loan_demand import create_loan_demand
from lending.loan_management.doctype.loan_limit_change_log.loan_limit_change_log import (
	create_loan_limit_change_log,
)
from lending.loan_management.doctype.loan_repayment.loan_repayment import (
	get_pending_principal_amount,
)
from lending.loan_management.doctype.loan_repayment_schedule.utils import get_loan_partner_details
from lending.loan_management.doctype.loan_security_assignment.loan_security_assignment import (
	update_loan_securities_values,
)
from lending.loan_management.doctype.loan_security_release.loan_security_release import (
	get_pledged_security_qty,
)
from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
	process_loan_interest_accrual_for_loans,
)
from lending.loan_management.utils import loan_accounting_enabled
from lending.vehicle_finance.loan_hooks import (
	create_post_disbursal_documents,
	create_subvention_invoice,
	delete_post_disbursal_documents,
	get_fixed_securities,
	remove_subvention_invoice,
	validate_disbursement,
)


# nosemgrep
class LoanDisbursement(LoanController):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from lending.loan_management.doctype.loan_disbursement_charge.loan_disbursement_charge import (
			LoanDisbursementCharge,
		)

		against_loan: DF.Link
		amended_from: DF.Link | None
		applicant: DF.DynamicLink
		applicant_type: DF.Literal["Employee", "Member", "Customer"]
		bank_account: DF.Link | None
		bpi_amount_difference: DF.Currency
		bpi_difference_date: DF.Date | None
		broken_period_interest: DF.Currency
		broken_period_interest_days: DF.Int
		clearance_date: DF.Date | None
		company: DF.Link
		cost_center: DF.Link | None
		current_disbursed_amount: DF.Currency
		days_past_due: DF.Int
		delivery_order: DF.Link | None
		disbursed_amount: DF.Currency
		disbursement_account: DF.Link | None
		disbursement_date: DF.Date
		is_imported: DF.Check
		is_term_loan: DF.Check
		loan_account: DF.Link | None
		loan_disbursement_charges: DF.Table[LoanDisbursementCharge]
		loan_partner: DF.Link | None
		loan_product: DF.Link | None
		margin_money_amount: DF.Currency
		mode_of_payment: DF.Link | None
		monthly_repayment_amount: DF.Currency
		payee: DF.Link | None
		payee_type: DF.Literal["", "Applicant", "Dealer"]
		posting_date: DF.Date | None
		principal_amount_paid: DF.Currency
		reference_date: DF.Date | None
		reference_number: DF.Data | None
		refund_account: DF.Link | None
		repayment_frequency: DF.Literal["Monthly", "Daily", "Weekly", "Bi-Weekly", "Quarterly", "One Time"]
		repayment_method: DF.Literal["", "Repay Over Number of Periods", "Repay Fixed Amount per Period"]
		repayment_schedule_type: DF.Data | None
		repayment_start_date: DF.Date | None
		sanctioned_loan_amount: DF.Currency
		status: DF.Literal["", "Draft", "Submitted", "Cancelled", "Closed"]
		subvention_amount: DF.Currency
		subvention_invoice: DF.Link | None
		subvention_source: DF.Data | None
		tenure: DF.Int
		total_emi_charges: DF.Currency
		tranche_number: DF.Int
		withhold_security_deposit: DF.Check
	# end: auto-generated types

	def autoname(self):
		if self.is_imported and self.loan_disbursement_id:
			self.name = self.loan_disbursement_id
			return

	def validate(self):
		self.set_status()
		self.set_missing_values()
		self.validate_disbursal_amount()
		if self.repayment_schedule_type == "Line of Credit":
			self.set_cyclic_date()

		self.validate_repayment_start_date()
		self.calculate_total_emi_charges()
		validate_disbursement(self)
		self.validate_payee()
		self.assign_tranche_number()

	def validate_payee(self):
		if not self.delivery_order:
			# Margin money and subvention come only from a delivery order, set in validate_delivery_order
			self.margin_money_amount = 0
			self.subvention_amount = 0
			self.subvention_source = None
		if not self.payee_type:
			self.payee_type = "Applicant"
		if self.payee_type == "Applicant":
			self.payee = None
			return

		if not self.payee:
			frappe.throw(_("Select the dealer to pay"))
		# The money leaves the bank later, in the Payment Entry to the dealer. Without a disbursement
		# account, bank clearance and reconciliation do not list this disbursement as a bank payment.
		self.disbursement_account = None
		self.bank_account = None
		self.mode_of_payment = None
		if not loan_accounting_enabled(self.company):
			return

		account = frappe.db.get_value("Loan Product", self.loan_product, "dealer_payable_account")
		if not account:
			frappe.throw(
				_("Set the Dealer Payable Account on Loan Product {0} to pay a dealer").format(
					frappe.bold(self.loan_product)
				)
			)
		# The dealer is the party on this account, and ERPNext allows a party only on a payable one
		if frappe.db.get_value("Account", account, "account_type") != "Payable":
			frappe.throw(
				_("Dealer Payable Account {0} on Loan Product {1} must be of type Payable").format(
					frappe.bold(account), frappe.bold(self.loan_product)
				)
			)

	def get_payout(self, cancel=0):
		# (account, party_type, party) that the disbursed amount, net of deductions, is credited to
		if self.get("refund_account") and cancel:
			return self.refund_account, None, None
		if self.payee_type == "Dealer":
			account = frappe.db.get_value("Loan Product", self.loan_product, "dealer_payable_account")
			return account, "Supplier", self.payee
		return self.disbursement_account, None, None

	def on_update(self):
		if self.is_term_loan:
			self.make_update_draft_schedule()

	def on_trash(self):
		if self.docstatus == 0 and self.is_term_loan:
			draft_schedule = self.get_draft_schedule()
			frappe.delete_doc("Loan Repayment Schedule", draft_schedule)

	def get_schedule_details(self):
		return {
			"doctype": "Loan Repayment Schedule",
			"loan": self.against_loan,
			"repayment_method": self.repayment_method,
			"repayment_start_date": self.repayment_start_date,
			"repayment_periods": self.tenure,
			"posting_date": self.disbursement_date,
			"repayment_frequency": self.repayment_frequency,
			"disbursed_amount": self.disbursed_amount,
			"current_principal_amount": self.disbursed_amount,
			"monthly_repayment_amount": self.monthly_repayment_amount
			if self.repayment_method == "Repay Fixed Amount per Period"
			else 0,
			"loan_disbursement": self.name,
			"disbursement_charges": self.total_emi_charges,
		}

	def get_draft_schedule(self):
		draft_schedule = frappe.db.get_value(
			"Loan Repayment Schedule",
			{"loan": self.against_loan, "docstatus": 0, "loan_disbursement": self.name},
			"name",
		)
		return draft_schedule

	def make_update_draft_schedule(self):
		precision = cint(frappe.db.get_default("currency_precision")) or 2
		draft_schedule = self.get_draft_schedule()
		loan_product = frappe.db.get_value("Loan", self.against_loan, "loan_product")
		loan_details = frappe.db.get_value(
			"Loan", self.against_loan, ["repayment_periods", "moratorium_tenure", "status"], as_dict=1
		)

		if self.repayment_frequency == "Monthly" and not self.repayment_start_date:
			self.repayment_start_date = get_cyclic_date(loan_product, self.posting_date)

			if loan_details.status == "Sanctioned" and loan_details.moratorium_tenure:
				self.repayment_start_date = add_months(
					self.repayment_start_date, loan_details.moratorium_tenure
				)

		if draft_schedule:
			schedule = frappe.get_doc("Loan Repayment Schedule", draft_schedule)
			schedule.update(self.get_schedule_details())
		else:
			schedule = frappe.get_doc(self.get_schedule_details())

		schedule.flags.ignore_permissions = self.flags.ignore_permissions
		schedule.save()

		self.db_set("monthly_repayment_amount", schedule.monthly_repayment_amount)
		if loan_details.status == "Sanctioned":
			self.db_set("broken_period_interest", flt(schedule.broken_period_interest, precision))
			self.db_set("broken_period_interest_days", flt(schedule.broken_period_interest_days, precision))

	def on_submit(self):
		create_post_disbursal_documents(self)
		create_subvention_invoice(self)

		if self.is_term_loan:
			loan_status = frappe.db.get_value("Loan", self.against_loan, "status")
			if loan_status == "Partially Disbursed":
				process_loan_interest_accrual_for_loans(
					posting_date=self.disbursement_date, loan=self.against_loan, accrual_type="Disbursement"
				)

			self.submit_repayment_schedule()
			self.update_future_disbursements(cancel=0)
			self.update_repayment_schedule_status()
			self.update_current_repayment_schedule()
		self.set_status_and_amounts()

		update_loan_securities_values(self.against_loan, self.disbursed_amount, self.doctype)
		self.create_loan_limit_change_log()
		self.withheld_security_deposit()
		self.make_demand_for_disbursement_charges()
		self.make_gl_entries()

	def set_status(self):
		if self.docstatus == 0:
			self.status = "Draft"
		elif self.docstatus == 1:
			self.db_set("status", "Submitted")
		elif self.docstatus == 2:
			self.db_set("status", "Cancelled")

	def add_bpi_difference_entry(self, gle_map, payout_account, payout_party):
		if flt(self.bpi_amount_difference) > 0:
			broken_period_interest_account = frappe.db.get_value(
				"Loan Product", self.loan_product, "broken_period_interest_recovery_account"
			)
			if not broken_period_interest_account:
				frappe.throw(
					_("Please set Broken Period Interest Recovery Account for the Loan Product {0}").format(
						frappe.bold(self.loan_product)
					)
				)
			self.add_gl_entry(
				gle_map,
				broken_period_interest_account,
				payout_account,
				-1 * self.bpi_amount_difference,
				_("BPI difference entry"),
				against_party=payout_party,
			)

	def submit_repayment_schedule(self):
		filters = {
			"loan": self.against_loan,
			"docstatus": 0,
			"status": "Initiated",
			"loan_disbursement": self.name,
		}
		schedule = frappe.get_doc("Loan Repayment Schedule", filters)
		schedule.submit()

	def cancel_and_delete_repayment_schedule(self):
		filters = {
			"loan": self.against_loan,
			"docstatus": 1,
			"loan_disbursement": self.name,
		}
		schedule_name = frappe.db.get_value("Loan Repayment Schedule", filters, "name")
		if not schedule_name:
			return

		schedule = frappe.get_doc("Loan Repayment Schedule", schedule_name)
		schedule.reverse_interest_accruals = self.get("reverse_interest_accruals")
		schedule.flags.ignore_links = True
		schedule.cancel()

	def make_credit_note(self):
		filters = {
			"loan": self.against_loan,
			"loan_disbursement": self.name,
			"docstatus": 1,
		}

		for si in frappe.get_all("Sales Invoice", filters, pluck="name"):
			doc = make_return_doc("Sales Invoice", si)
			doc.update_outstanding_for_self = 0
			doc.loan_disbursement = ""

			items_to_remove = []
			if self.get("reverse_charges"):
				for item in doc.get("items"):
					if item.item_code not in self.get("reverse_charges"):
						items_to_remove.append(item)

			if items_to_remove:
				for item in items_to_remove:
					doc.remove(item)

			doc.save()
			doc.submit()
			doc.set_status(update=True)

	def update_current_repayment_schedule(self):
		if self.repayment_schedule_type == "Line of Credit":
			return

		filters = {
			"against_loan": self.against_loan,
			"docstatus": 1,
			"repayment_schedule_type": ["!=", "Line of Credit"]
		}

		latest_disbursement = frappe.db.get_value(
			"Loan Disbursement",
			filters,
			"name",
			order_by="tranche_number desc"
		)

		if not latest_disbursement:
			return

		schedules = frappe.get_all(
			"Loan Repayment Schedule",
			filters={"loan": self.against_loan, "docstatus": 1},
			fields=["name", "loan_disbursement"]
		)

		for schedule in schedules:
			status = "Active" if schedule.loan_disbursement == latest_disbursement else "Outdated"
			frappe.db.set_value("Loan Repayment Schedule", schedule.name, "status", status, update_modified=False)


	def update_repayment_schedule_status(self, cancel=0):
		if cancel:
			status = "Initiated"
			current_status = "Active"
		else:
			status = "Active"
			current_status = "Initiated"

		filters = {"loan": self.against_loan, "docstatus": 1, "status": current_status}
		schedule = frappe.db.get_value(
			"Loan Repayment Schedule",
			filters,
			"name",
		)
		frappe.db.set_value("Loan Repayment Schedule", schedule, "status", status)

	def on_cancel(self):
		self.flags.ignore_links = ["GL Entry", "Loan Repayment Schedule", "Sales Invoice", "Loan Demand"]
		remove_subvention_invoice(self)
		delete_post_disbursal_documents(self)

		self.set_status_and_amounts(cancel=1)

		if self.is_term_loan:
			self.cancel_and_delete_repayment_schedule()
			self.update_future_disbursements(cancel=1)
			self.update_current_repayment_schedule()

		self.make_credit_note()
		self.delete_security_deposit()

		update_loan_securities_values(
			self.against_loan,
			self.disbursed_amount,
			self.doctype,
			on_trigger_doc_cancel=1,
		)

		self.make_gl_entries(cancel=1)
		self.ignore_linked_doctypes = ["GL Entry", "Payment Ledger Entry"]
		self.set_status()

	def set_missing_values(self):
		if not self.disbursement_date:
			self.disbursement_date = nowdate()

		self.posting_date = nowdate()

		if not self.cost_center:
			self.cost_center = erpnext.get_default_cost_center(self.company)

		if not self.disbursement_account and self.bank_account:
			self.disbursement_account = frappe.db.get_value("Bank Account", self.bank_account, "account")

		if self.mode_of_payment:
			self.disbursement_account = frappe.db.get_value(
				"Mode of Payment Account",
				{"parent": self.mode_of_payment, "company": self.company},
				"default_account",
			)

		loan_schedule_type, loan_frequency, loan_start_date = frappe.db.get_value(
			"Loan", self.against_loan, ["repayment_schedule_type", "repayment_frequency", "repayment_start_date"]
		)
		if loan_schedule_type != "Line of Credit":
			self.repayment_frequency = loan_frequency
			if (
				not self.repayment_start_date
				and loan_start_date
				and getdate(loan_start_date) >= getdate(self.disbursement_date)
			):
				self.repayment_start_date = loan_start_date

		if self.repayment_method == "Repay Fixed Amount per Period":
			self.monthly_repayment_amount = frappe.db.get_value(
				"Loan", self.against_loan, "monthly_repayment_amount"
			)

	def withheld_security_deposit(self):
		if self.withhold_security_deposit:
			sd = frappe.get_doc(
				{
					"doctype": "Loan Security Deposit",
					"loan": self.against_loan,
					"loan_disbursement": self.name,
					"deposit_amount": self.monthly_repayment_amount,
					"available_amount": self.monthly_repayment_amount,
				}
			).insert()
			sd.submit()

	def set_cyclic_date(self):
		if self.repayment_frequency == "Monthly" and not self.repayment_start_date:
			cycle_day, min_days_bw_disbursement_first_repayment = frappe.db.get_value(
				"Loan Product",
				self.loan_product,
				["cyclic_day_of_the_month", "min_days_bw_disbursement_first_repayment"],
			)
			cycle_day = cint(cycle_day)

			last_day_of_month = get_last_day(self.posting_date)
			cyclic_date = add_days(last_day_of_month, cycle_day)

			broken_period_days = date_diff(cyclic_date, self.posting_date)
			if broken_period_days < min_days_bw_disbursement_first_repayment:
				cyclic_date = add_days(get_last_day(cyclic_date), cycle_day)

			self.repayment_start_date = cyclic_date

	def delete_security_deposit(self):
		if self.withhold_security_deposit:
			sd = frappe.get_doc("Loan Security Deposit", {"loan_disbursement": self.name})
			sd.flags.ignore_links = True
			sd.cancel()
			sd.delete()

	def validate_repayment_start_date(self):
		if self.repayment_start_date and getdate(self.repayment_start_date) < getdate(
			self.disbursement_date
		):
			frappe.throw(_("Repayment Start Date {0} cannot be before Disbursement Date {1}").format(self.repayment_start_date, self.disbursement_date))

	def calculate_total_emi_charges(self):
		total_charges = 0
		for charge in self.get("loan_disbursement_charges"):
			if charge.treatment_of_charge == "Add to first repayment":
				total_charges += charge.amount

		self.total_emi_charges = total_charges

	def assign_tranche_number(self):
		if self.repayment_schedule_type == "Line of Credit":
			return

		if cint(self.tranche_number) != 0:
			return

		LoanDisbursement = frappe.qb.DocType("Loan Disbursement")

		count = (
			frappe.qb.from_(LoanDisbursement)
			.select(fn.Count(LoanDisbursement.name))
			.where(
				(LoanDisbursement.against_loan == self.against_loan)
				& (LoanDisbursement.docstatus == 1)
				& (LoanDisbursement.repayment_schedule_type != "Line of Credit")
				& (
					(LoanDisbursement.disbursement_date < self.disbursement_date)
					| (
						(LoanDisbursement.disbursement_date == self.disbursement_date)
						& (LoanDisbursement.creation < self.creation)
					)
				)
			)
		).run()[0][0] or 0

		self.tranche_number = count + 1

	def update_future_disbursements(self, cancel=0):
		if self.repayment_schedule_type == "Line of Credit":
			return

		current_tranche = cint(self.tranche_number)

		LoanDisbursement = frappe.qb.DocType("Loan Disbursement")

		future_disbursements = (
			frappe.qb.from_(LoanDisbursement)
			.select(LoanDisbursement.name)
			.where(
				(LoanDisbursement.against_loan == self.against_loan)
				& (LoanDisbursement.docstatus == 1)
				& (LoanDisbursement.repayment_schedule_type != "Line of Credit")
				& (
					(LoanDisbursement.disbursement_date > self.disbursement_date)
					| (
						(LoanDisbursement.disbursement_date == self.disbursement_date)
						& (LoanDisbursement.creation > self.creation)
					)
				)
			)
			.orderby(LoanDisbursement.disbursement_date, order=frappe.qb.asc)
			.orderby(LoanDisbursement.creation, order=frappe.qb.asc)
		).run(as_dict=True)

		if cancel:
			self.db_set("tranche_number", 0)
			next_tranche = current_tranche
		else:
			if not future_disbursements:
				return

			next_tranche = current_tranche + 1

		for disbursement in future_disbursements:
			frappe.db.set_value(
				"Loan Disbursement", disbursement.name, "tranche_number", next_tranche, update_modified=False
			)
			next_tranche += 1

	def validate_disbursal_amount(self):
		shortfall = get_open_shortfall(self.against_loan)
		if shortfall:
			frappe.throw(
				_("Loan {0} has an open Loan Security Shortfall {1}. Cure it before a new drawdown").format(
					frappe.bold(self.against_loan), frappe.bold(shortfall)
				)
			)

		possible_disbursal_amount, pending_principal_amount = calculate_disbursal_amount(self.against_loan)
		limit_details = frappe.db.get_value(
			"Loan",
			self.against_loan,
			[
				"limit_applicable_start",
				"limit_applicable_end",
				"available_limit_amount",
				"is_secured_loan"
			],
			as_dict=1,
		)

		if not self.disbursed_amount:
			frappe.throw(_("Disbursed amount cannot be zero"))
		elif (
			self.disbursed_amount > possible_disbursal_amount
			and (self.repayment_schedule_type != "Line of Credit" or limit_details.is_secured_loan)
		):
			frappe.throw(_("Disbursed Amount cannot be more than {0} as per loan limit or assigned security value").format(possible_disbursal_amount))
		elif self.repayment_schedule_type == "Line of Credit":
			if not (
				getdate(limit_details.limit_applicable_start)
				<= getdate(self.disbursement_date)
				<= getdate(limit_details.limit_applicable_end)
			):
				frappe.throw(_("Disbursement date is out of approved limit dates"))

		if limit_details.available_limit_amount and self.disbursed_amount > flt(
			limit_details.available_limit_amount
		):
			frappe.throw(_("Disbursement amount cannot be greater than available limit amount"))

	def create_loan_limit_change_log(self):
		if self.repayment_schedule_type == "Line of Credit":
			create_loan_limit_change_log(
				loan=self.against_loan,
				event="Disbursement",
				change_date=self.disbursement_date,
				value_type="Utilized Limit Amount",
				value_change=self.disbursed_amount,
			)

	def set_status_and_amounts(self, cancel=0):
		loan_details = frappe.get_all(
			"Loan",
			fields=[
				"loan_amount",
				"disbursed_amount",
				"total_payment",
				"total_principal_paid",
				"total_interest_payable",
				"repayment_schedule_type",
				"status",
				"is_term_loan",
				"is_secured_loan",
				"maximum_limit_amount",
				"available_limit_amount",
				"utilized_limit_amount",
			],
			filters={"name": self.against_loan},
		)[0]

		if cancel:
			(
				disbursed_amount,
				status,
				total_payment,
				total_interest_payable,
				new_available_limit_amount,
				new_utilized_limit_amount,
			) = self.get_values_on_cancel(loan_details)
		else:
			(
				disbursed_amount,
				status,
				total_payment,
				total_interest_payable,
				new_available_limit_amount,
				new_utilized_limit_amount,
			) = self.get_values_on_submit(loan_details)

		frappe.db.set_value(
			"Loan",
			self.against_loan,
			{
				"disbursement_date": self.disbursement_date,
				"disbursed_amount": disbursed_amount,
				"status": status,
				"total_payment": total_payment,
				"total_interest_payable": total_interest_payable,
				"available_limit_amount": new_available_limit_amount,
				"utilized_limit_amount": new_utilized_limit_amount,
			},
		)

	def get_values_on_cancel(self, loan_details):
		disbursed_amount = loan_details.disbursed_amount - self.disbursed_amount
		total_payment = loan_details.total_payment
		total_interest_payable = loan_details.total_interest_payable

		if self.is_term_loan:
			schedule_name = frappe.db.get_value(
				"Loan Repayment Schedule", {"loan_disbursement": self.name, "docstatus": 1}, "name"
			)
			if schedule_name:
				schedule = frappe.get_doc("Loan Repayment Schedule", schedule_name)
				for data in schedule.repayment_schedule:
					total_payment -= data.total_payment
					total_interest_payable -= data.interest_amount
			else:
				RepaymentSchedule = frappe.qb.DocType("Repayment Schedule")
				LoanRepaymentSchedule = frappe.qb.DocType("Loan Repayment Schedule")
				total_payment, total_interest_payable = (
					frappe.qb.from_(RepaymentSchedule)
					.join(LoanRepaymentSchedule)
					.on(RepaymentSchedule.parent == LoanRepaymentSchedule.name)
					.select(fn.Sum(RepaymentSchedule.total_payment), fn.Sum(RepaymentSchedule.interest_amount))
					.where(
						(LoanRepaymentSchedule.loan == self.against_loan)
						& (LoanRepaymentSchedule.docstatus == 1)
						& (LoanRepaymentSchedule.loan_disbursement != self.name)
					)
					.run()[0]
				)
				total_payment = flt(total_payment)
				total_interest_payable = flt(total_interest_payable)
		else:
			total_payment -= self.disbursed_amount

		if (
			loan_details.disbursed_amount > loan_details.loan_amount
			and loan_details.repayment_schedule_type != "Line of Credit"
		):
			topup_amount = loan_details.disbursed_amount - loan_details.loan_amount
			if topup_amount > self.disbursed_amount:
				topup_amount = self.disbursed_amount

			total_payment = total_payment - topup_amount

		if loan_details.repayment_schedule_type == "Line of Credit":
			status = "Active"
		elif disbursed_amount <= 0:
			status = "Sanctioned"
		elif disbursed_amount >= loan_details.loan_amount:
			status = "Disbursed"
		else:
			status = "Partially Disbursed"

		new_available_limit_amount = loan_details.available_limit_amount + self.disbursed_amount

		new_utilized_limit_amount = loan_details.utilized_limit_amount - self.disbursed_amount

		return (
			disbursed_amount,
			status,
			total_payment,
			total_interest_payable,
			new_available_limit_amount,
			new_utilized_limit_amount,
		)

	def get_values_on_submit(self, loan_details):
		precision = cint(frappe.db.get_default("currency_precision")) or 2
		disbursed_amount = self.disbursed_amount + loan_details.disbursed_amount

		if loan_details.repayment_schedule_type == "Line of Credit":
			total_payment = loan_details.total_payment
			total_interest_payable = loan_details.total_interest_payable
		else:
			total_payment = 0
			total_interest_payable = 0

		if loan_details.status in ("Disbursed", "Partially Disbursed") and not loan_details.is_term_loan:
			process_loan_interest_accrual_for_loans(
				posting_date=add_days(self.disbursement_date, -1),
				loan=self.against_loan,
				accrual_type="Disbursement",
			)

		if self.is_term_loan:
			schedule = frappe.get_doc("Loan Repayment Schedule", {"loan_disbursement": self.name})
			for data in schedule.repayment_schedule:
				if getdate(data.payment_date) >= getdate(self.repayment_start_date):
					total_payment += flt(data.total_payment, precision)
					total_interest_payable += flt(data.interest_amount, precision)
		else:
			total_payment = self.disbursed_amount

		if disbursed_amount > loan_details.loan_amount:
			topup_amount = disbursed_amount - loan_details.loan_amount

			if topup_amount < 0:
				topup_amount = 0

			if topup_amount > self.disbursed_amount:
				topup_amount = self.disbursed_amount

		if self.repayment_schedule_type == "Line of Credit":
			status = "Active"
		elif flt(disbursed_amount) >= loan_details.loan_amount:
			status = "Disbursed"
		else:
			status = "Partially Disbursed"

		new_available_limit_amount = (
			loan_details.available_limit_amount - self.disbursed_amount
			if loan_details.maximum_limit_amount
			else 0.0
		)
		new_utilized_limit_amount = (
			loan_details.utilized_limit_amount + self.disbursed_amount
			if loan_details.maximum_limit_amount
			else 0.0
		)

		return (
			disbursed_amount,
			status,
			total_payment,
			total_interest_payable,
			new_available_limit_amount,
			new_utilized_limit_amount,
		)

	def add_gl_entry(
		self,
		gl_entries,
		account,
		against_account,
		amount,
		remarks=None,
		against_voucher_type=None,
		against_voucher=None,
		against_party=None,
	):
		account_type = frappe.db.get_value("Account", account, "account_type")
		gl_entries.append(
			self.get_gl_dict(
				{
					"account": account,
					"against": against_account,
					"debit": amount,
					"debit_in_account_currency": amount,
					"against_voucher_type": against_voucher_type or "Loan",
					"against_voucher": against_voucher or self.against_loan,
					"remarks": remarks,
					"cost_center": self.cost_center,
					"party_type": self.applicant_type if account_type in ("Receivable", "Payable") else None,
					"party": self.applicant if account_type in ("Receivable", "Payable") else None,
					"posting_date": self.posting_date if self.docstatus == 1 else getdate(),
				}
			)
		)
		account_type = frappe.db.get_value("Account", against_account, "account_type")
		if against_party and against_party[1]:
			party_type, party = against_party
		elif account_type in ("Receivable", "Payable"):
			party_type, party = self.applicant_type, self.applicant
		else:
			party_type, party = None, None
		gl_entries.append(
			self.get_gl_dict(
				{
					"account": against_account,
					"against": account,
					"debit": -1 * amount,
					"debit_in_account_currency": -1 * amount,
					"against_voucher_type": "Loan",
					"against_voucher": self.against_loan,
					"remarks": remarks,
					"party_type": party_type,
					"party": party,
					"cost_center": self.cost_center,
					"posting_date": self.posting_date if self.docstatus == 1 else getdate(),
				}
			)
		)

	def make_demand_for_disbursement_charges(self, cancel=0, repost=0):
		if not loan_accounting_enabled(self.company) and not cancel and not repost:
			for charge in self.get("loan_disbursement_charges"):
				create_loan_demand(
					self.against_loan,
					self.disbursement_date,
					"Charges",
					charge.charge,
					charge.amount
				)

	def make_gl_entries(self, cancel=0, adv_adj=0, repost=0):
		if not loan_accounting_enabled(self.company):
			return

		gle_map = []
		remarks = _("Disbursement against loan:") + self.against_loan

		precision = cint(frappe.db.get_default("currency_precision")) or 2

		# Paid to a dealer, the amount net of deductions is owed to the dealer until a Payment Entry pays it
		payout_account, *payout_party = self.get_payout(cancel)

		self.add_gl_entry(
			gle_map,
			self.loan_account,
			payout_account,
			self.disbursed_amount,
			remarks,
			against_party=payout_party,
		)

		if flt(self.margin_money_amount):
			# The borrower's margin money, held in the margin account, goes to the dealer with the loan
			self.add_gl_entry(
				gle_map,
				frappe.db.get_value("Loan Product", self.loan_product, "margin_money_account"),
				payout_account,
				self.margin_money_amount,
				_("Margin money paid to the dealer"),
				against_party=payout_party,
			)

		if flt(self.subvention_amount) and self.subvention_source == "Dealer":
			# The dealer's subvention is kept from its payment and waits as unearned income
			self.add_gl_entry(
				gle_map,
				frappe.db.get_value("Loan Product", self.loan_product, "subvention_account"),
				payout_account,
				-1 * flt(self.subvention_amount),
				_("Dealer subvention deducted from the payment"),
				against_party=payout_party,
			)

		if self.withhold_security_deposit:
			security_deposit_account = frappe.db.get_value(
				"Loan Product", self.loan_product, "security_deposit_account"
			)

			self.add_gl_entry(
				gle_map,
				security_deposit_account,
				payout_account,
				-1 * self.monthly_repayment_amount,
				remarks,
				against_party=payout_party,
			)

		bpi_recovery_method = frappe.db.get_value(
			"Loan Product", self.loan_product, "bpi_recovery_method"
		)

		if bpi_recovery_method == "Upfront Deduction":
			if self.broken_period_interest:
				broken_period_interest_account = frappe.db.get_value(
					"Loan Product", self.loan_product, "broken_period_interest_recovery_account"
				)

				if not broken_period_interest_account:
					frappe.throw(
						_("Please set Broken Period Interest Recovery Account for the Loan Product {0}").format(
							frappe.bold(self.loan_product)
						)
					)

				self.add_gl_entry(
					gle_map,
					broken_period_interest_account,
					payout_account,
					flt(-1 * self.broken_period_interest, precision),
					remarks,
					against_party=payout_party,
				)

			self.add_bpi_difference_entry(gle_map, payout_account, payout_party)

		if self.get("loan_disbursement_charges") and not cancel and not repost:
			make_sales_invoice_for_charge(
				self.against_loan,
				"loan_disbursement",
				self.name,
				self.applicant if self.applicant_type == "Customer" else None,
				self.disbursement_date,
				self.company,
				self.get("loan_disbursement_charges"),
			)

		filters = {"loan": self.against_loan, "docstatus": 1, "is_return": 0}
		if cancel:
			filters["is_return"] = 1
		else:
			filters["loan_disbursement"] = self.name

		sales_invoices = frappe.db.get_all(
			"Sales Invoice",
			filters=filters,
			fields=["name", "debit_to", "grand_total"],
		)

		for invoice in sales_invoices:
			self.add_gl_entry(
				gle_map,
				invoice.debit_to,
				payout_account,
				-1 * abs(invoice.grand_total),
				remarks,
				"Sales Invoice",
				invoice.name,
				against_party=payout_party,
			)

		if self.loan_partner:
			loan_partner_details = get_loan_partner_details(self.loan_partner)
			if loan_partner_details.enable_partner_accounting:
				self.add_gl_entry(
					gle_map,
					loan_partner_details.receivable_account,
					loan_partner_details.credit_account,
					(self.disbursed_amount * loan_partner_details.partner_loan_share_percentage) / 100,
					remarks,
				)

		if gle_map:
			if cancel:
				gle_map = process_gl_map(gle_map)

			super().make_gl_entries(gle_map, cancel=cancel, adv_adj=adv_adj)


def make_sales_invoice_for_charge(
	loan, reference_fieldname, reference_doctype, applicant, disbursement_date, company, charges
):
	if not charges:
		return

	si = frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"customer": applicant,
			"loan": loan,
			reference_fieldname: reference_doctype,
			"posting_date": nowdate(),
			"value_date": disbursement_date,
			"due_date": disbursement_date,
			"company": company,
			"conversion_rate": 1,
		}
	)

	si.against_voucher_type = "Loan"
	si.against_voucher = loan

	loan_product = frappe.db.get_value("Loan", loan, "loan_product")

	for charge in charges:
		account = frappe.db.get_value(
			"Loan Charges", {"parent": loan_product, "charge_type": charge.charge}, "income_account"
		)
		receivable_account = charge.get("account")
		if not account:
			account = frappe.db.get_value(
				"Item Default", {"parent": charge.charge, "company": company}, "income_account"
			)

		si.append(
			"items",
			{"item_code": charge.charge, "rate": charge.amount, "qty": 1, "income_account": account},
		)

	if reference_doctype == "Loan Disbursement":
		si.debit_to = receivable_account
	si.ignore_default_payment_terms_template = 1

	si.save()
	si.submit()

	return si


def get_total_pledged_security_value(loan=None, applicant=None, on_shortfall_check=False):
	update_time = get_datetime()

	loan_security_price_map = frappe._dict(
		frappe.get_all(
			"Loan Security Price",
			fields=["loan_security", "loan_security_price"],
			filters={"valid_from": ("<=", update_time), "valid_upto": (">=", update_time)},
			as_list=1,
		)
	)

	if on_shortfall_check:
		from lending.loan_management.doctype.loan_security_shortfall.loan_security_shortfall import (
			get_ltv_ratio_map,
		)

		detail_map = get_ltv_ratio_map()
	else:
		detail_map = frappe._dict(
			frappe.get_all("Loan Security", fields=["name", "haircut"], as_list=1)
		)

	security_value = 0.0
	pledged_securities = get_pledged_security_qty(loan=loan, applicant=applicant)
	fixed_securities = get_fixed_securities(pledged_securities, loan=loan, applicant=applicant)

	for security, qty in pledged_securities.items():
		if fixed := fixed_securities.get(security):
			security_value += fixed.eligible * qty
		elif on_shortfall_check:
			loan_to_value_ratio = detail_map.get(security, 0)
			security_value += (loan_security_price_map.get(security, 0) * qty * loan_to_value_ratio) / 100
		else:
			hair_cut = detail_map.get(security, 0)
			after_haircut_percentage = 100 - hair_cut
			security_value += (
				loan_security_price_map.get(security, 0) * qty * after_haircut_percentage
			) / 100

	return security_value


def get_open_shortfall(loan):
	from lending.loan_management.doctype.loan_security_shortfall.loan_security_shortfall import (
		OPEN_STATUSES,
	)

	return frappe.db.get_value(
		"Loan Security Shortfall", {"loan": loan, "status": ("in", OPEN_STATUSES)}, "name"
	)


@frappe.whitelist()
def get_disbursal_amount(loan: str, on_current_security_price: int = 0):
	frappe.has_permission("Loan", "read", doc=loan, throw=True)

	return calculate_disbursal_amount(loan, on_current_security_price)


def calculate_disbursal_amount(loan: str, on_current_security_price: int = 0):
	"""Checks no permissions; the caller must."""
	loan_details = frappe.get_value(
		"Loan",
		loan,
		[
			"loan_amount",
			"disbursed_amount",
			"total_payment",
			"debit_adjustment_amount",
			"credit_adjustment_amount",
			"refund_amount",
			"total_principal_paid",
			"total_interest_payable",
			"status",
			"is_term_loan",
			"is_secured_loan",
			"maximum_loan_amount",
			"written_off_amount",
			"repayment_schedule_type",
			"available_limit_amount"
		],
		as_dict=1,
		for_update=True,
	)

	if loan_details.is_secured_loan and get_open_shortfall(loan):
		return 0

	if loan_details.get("repayment_schedule_type") == "Line of Credit":
		pending_principal_amount = loan_details.get("available_limit_amount")
	else:
		pending_principal_amount = get_pending_principal_amount(loan_details)

	security_value = 0.0
	if loan_details.is_secured_loan and on_current_security_price:
		security_value = get_total_pledged_security_value(loan)

	if loan_details.is_secured_loan and not on_current_security_price:
		security_value = get_maximum_amount_as_per_pledged_security(loan) or flt(
			loan_details.maximum_loan_amount
		)
		security_value = max(security_value - get_sold_security_value(loan), 0)

	if not security_value and not loan_details.is_secured_loan:
		security_value = flt(loan_details.loan_amount)

	disbursal_amount = flt(security_value) - flt(pending_principal_amount)

	if loan_details.get("repayment_schedule_type") == "Line of Credit" and loan_details.get("is_secured_loan"):
		if flt(pending_principal_amount) > flt(security_value):
			disbursal_amount = flt(security_value)

	if (
		loan_details.get("is_term_loan") and loan_details.get("repayment_schedule_type") != "Line of Credit"
		and (disbursal_amount + loan_details.loan_amount) > loan_details.loan_amount
	):
		disbursal_amount = loan_details.loan_amount - loan_details.disbursed_amount

	return disbursal_amount, pending_principal_amount


def get_maximum_amount_as_per_pledged_security(loan):
	LoanSecurityAssignment = DocType("Loan Security Assignment")

	maximum_amount = (
		frappe.qb.from_(LoanSecurityAssignment)
		.select(fn.Sum(LoanSecurityAssignment.maximum_loan_value))
		.where(LoanSecurityAssignment.loan == loan)
	).run()[0][0] or 0

	return flt(maximum_amount)


def get_sold_security_value(loan):
	pledge = DocType("Pledge")
	assignment = DocType("Loan Security Assignment")
	pledged = (
		frappe.qb.from_(pledge)
		.inner_join(assignment)
		.on(pledge.parent == assignment.name)
		.select(pledge.loan_security, fn.Sum(pledge.post_haircut_amount), fn.Sum(pledge.qty))
		.where(assignment.loan == loan)
		.where(assignment.docstatus == 1)
		.where(assignment.status.isin(["Pledged", "Repossessed"]))
		.groupby(pledge.loan_security)
	).run()
	value_per_unit = {security: flt(value) / flt(qty) for security, value, qty in pledged if flt(qty)}

	sale = DocType("Loan Security Sale")
	sale_item = DocType("Loan Security Sale Item")
	sold = (
		frappe.qb.from_(sale_item)
		.inner_join(sale)
		.on(sale_item.parent == sale.name)
		.select(sale_item.loan_security, fn.Sum(sale_item.sold_qty))
		.where(sale.loan == loan)
		.where(sale.docstatus == 1)
		.groupby(sale_item.loan_security)
	).run()
	return sum(flt(qty) * value_per_unit.get(security, 0) for security, qty in sold)

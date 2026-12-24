# Copyright (c) 2023, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.query_builder import functions as fn
from frappe.utils import add_days, cint, flt, getdate

from erpnext.controllers.accounts_controller import AccountsController

from lending.loan_management.doctype.loan.loan import (
	update_all_linked_loan_customer_npa_status,
	update_watch_period_date_for_all_loans,
)
from lending.loan_management.doctype.loan_installment_skip_request.loan_installment_skip_request import (
	InstallmentSkip,
)
from lending.loan_management.doctype.loan_repayment.loan_repayment import calculate_amounts
from lending.loan_management.doctype.loan_repayment_schedule.loan_repayment_schedule import (
	get_monthly_repayment_amount,
)


class LoanRestructure(AccountsController):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from lending.loan_management.doctype.loan_restructure_charges.loan_restructure_charges import (
			LoanRestructureCharges,
		)
		from lending.loan_management.doctype.loan_skipped_installment.loan_skipped_installment import (
			LoanSkippedInstallment,
		)

		adjusted_interest_amount: DF.Currency
		adjusted_unaccrued_interest: DF.Currency
		amended_from: DF.Link | None
		applicant: DF.DynamicLink | None
		applicant_type: DF.Literal["Employee", "Member", "Customer"]
		available_security_deposit: DF.Currency
		balance_interest_amount: DF.Currency
		balance_penalty_amount: DF.Currency
		balance_principal: DF.Currency
		balance_unaccrued_interest: DF.Currency
		company: DF.Link | None
		completed_tenure: DF.Int
		current_restructure_count: DF.Int
		disbursed_amount: DF.Currency
		interest_overdue: DF.Currency
		interest_waiver_amount: DF.Currency
		is_npa: DF.Check
		loan: DF.Link
		loan_disbursement: DF.Link | None
		loan_product: DF.Link | None
		loan_repayment: DF.Link | None
		loan_restructure_charges: DF.Table[LoanRestructureCharges]
		skipped_installments: DF.Table[LoanSkippedInstallment]
		moratorium_end_date: DF.Date | None
		new_loan_amount: DF.Currency
		new_monthly_repayment_amount: DF.Currency
		new_rate_of_interest: DF.Percent
		new_repayment_method: DF.Literal["", "Repay Fixed Amount per Period", "Repay Over Number of Periods"]
		new_repayment_period_in_months: DF.Int
		old_emi: DF.Currency
		old_loan_amount: DF.Currency
		old_rate_of_interest: DF.Percent
		old_repayment_frequency: DF.Data | None
		old_tenure: DF.Int
		penal_interest_waiver: DF.Currency
		penalty_overdue: DF.Currency
		pending_principal_amount: DF.Currency
		pre_restructure_dpd: DF.Int
		principal_adjusted: DF.Currency
		principal_overdue: DF.Currency
		reason_for_restructure: DF.SmallText | None
		repayment_method: DF.Data | None
		repayment_start_date: DF.Date | None
		restructure_charges: DF.Currency
		restructure_date: DF.Datetime
		restructure_type: DF.Literal["Normal Restructure", "Pre Payment", "Advance Payment", "Installment Skip"]
		status: DF.Literal["", "Initiated", "Approved", "Rejected"]
		total_amount_paid: DF.Currency
		total_overdue_amount: DF.Currency
		total_principal_paid: DF.Currency
		treatment_of_normal_interest: DF.Literal["Capitalize", "Add To First EMI"]
		treatment_of_penal_interest: DF.Literal["Capitalize", "Carry Forward"]
		unaccrued_interest: DF.Currency
		unaccrued_interest_treatment: DF.Literal["Capitalize", "Add To First EMI"]
		unaccrued_interest_waiver: DF.Currency
		waive_off_restructure_charges: DF.Check
	# end: auto-generated types

	def validate(self):
		self.validate_against_initiated_restructure()
		self.validate_restructure_date()
		self.set_completed_tenure()
		self.update_overdue_amounts()
		self.allocate_security_deposit()
		self.validate_waiver_amount()
		self.fetch_charges_details()
		self.calculate_balance_amounts()
		self.prepare_installment_skip()
		self.set_missing_values()
		self.validate_repayment_start_date()
		self.calculate_new_loan_amount()
		self.update_restructured_loan_details()
		if not self.is_new():
			self.make_update_draft_loan_repayment_schedule()

	def validate_against_initiated_restructure(self):
		if frappe.db.exists(
			"Loan Restructure", {"loan": self.loan, "docstatus": 1, "status": "Initiated"}
		):
			frappe.throw(_("Another Loan Restructure is already initiated for this Loan"))

	def prepare_installment_skip(self):
		if self.restructure_type == "Installment Skip":
			InstallmentSkip(self).prepare()

	def validate_restructure_date(self):
		if self.restructure_type in ("Normal Restructure", "Installment Skip"):
			LoanInterestAccrual = DocType("Loan Interest Accrual")

			max_due_date = (
				frappe.qb.from_(LoanInterestAccrual)
				.select(fn.Max(LoanInterestAccrual.posting_date))
				.where((LoanInterestAccrual.loan == self.loan) & (LoanInterestAccrual.docstatus == 1))
			).run()[0][0]

			if max_due_date and getdate(self.restructure_date) < getdate(max_due_date):
				frappe.throw(_("Restructure Date cannot be before last due date {0}").format(max_due_date))

	def after_insert(self):
		self.make_update_draft_loan_repayment_schedule()

	def set_status(self, status=None):
		if self.restructure_type == "Pre Payment":
			self.db_set("status", "Approved")

		if self.docstatus == 1 and self.status not in ("Approved", "Rejected"):
			self.db_set("status", "Initiated")
		elif status:
			self.status = status
			self.db_set("status", status)

	def allocate_security_deposit(self):
		if self.restructure_type == "Normal Restructure":
			deposit_amount = flt(self.available_security_deposit)
			self.principal_adjusted = 0
			self.adjusted_interest_amount = 0
			self.adjusted_other_charges = 0
			self.adjusted_unaccrued_interest = 0

			if deposit_amount > 0:
				# Adjust Principal
				deposit_amount = self.adjust_component(
					deposit_amount, "principal_overdue", "principal_adjusted"
				)

			if deposit_amount > 0:
				# Adjust Interest
				deposit_amount = self.adjust_component(
					deposit_amount, "interest_overdue", "adjusted_interest_amount"
				)

			if deposit_amount > 0:
				# Adjust Penalty
				deposit_amount = self.adjust_component(
					deposit_amount, "penalty_overdue", "adjusted_penalty_amount"
				)

	def calculate_balance_amounts(self):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		self.balance_principal = flt(
			flt(self.principal_overdue, precision) - flt(self.principal_adjusted, precision), precision
		)

		self.balance_interest_amount = flt(
			flt(self.interest_overdue, precision)
			- flt(self.adjusted_interest_amount, precision)
			- flt(self.interest_waiver_amount, precision),
			precision,
		)

		self.balance_unaccrued_interest = flt(
			flt(self.unaccrued_interest, precision)
			- flt(self.adjusted_unaccrued_interest, precision)
			- flt(self.unaccrued_interest_waiver, precision),
			precision,
		)

		self.balance_penalty_amount = flt(
			flt(self.penalty_overdue) - flt(self.penal_interest_waiver), precision
		)

	def validate_repayment_start_date(self):
		if getdate(self.repayment_start_date) < getdate(self.restructure_date):
			frappe.throw(
				_("Restructure Date {0} cannot be after Repayment Start Date {1}").format(
					self.restructure_date, self.repayment_start_date
				)
			)

	def set_missing_values(self):
		if not self.repayment_start_date:
			self.repayment_start_date = self.restructure_date

		if not self.new_rate_of_interest:
			self.new_rate_of_interest = self.old_rate_of_interest

		if not self.new_repayment_method:
			self.new_repayment_method = self.repayment_method

		if not self.new_repayment_period_in_months:
			self.new_repayment_period_in_months = self.old_tenure

	@frappe.whitelist()
	def set_completed_tenure(self):
		filters = {"loan": self.loan, "docstatus": 1, "status": "Active"}

		if self.loan_disbursement:
			filters["loan_disbursement"] = self.loan_disbursement

		previous_repayment_schedule = frappe.db.get_value("Loan Repayment Schedule", filters, "name")

		self.completed_tenure = frappe.db.count(
			"Repayment Schedule", filters={"parent": previous_repayment_schedule, "demand_generated": 1}
		)

		return self.completed_tenure

	def calculate_new_loan_amount(self):
		self.new_loan_amount = flt(self.pending_principal_amount) - flt(self.principal_adjusted)

		if self.restructure_type == "Normal Restructure":
			if self.treatment_of_normal_interest == "Capitalize":
				self.new_loan_amount += flt(self.balance_interest_amount)

			if self.unaccrued_interest_treatment == "Capitalize":
				self.new_loan_amount += flt(self.balance_unaccrued_interest)

			if (
				self.treatment_of_penal_interest == "Capitalize"
				and self.restructure_type == "Normal Restructure"
			):
				self.new_loan_amount += flt(self.balance_penalty_amount)

			for charge in self.get("loan_restructure_charges"):
				if charge.treatment_of_other_charges == "Capitalize" and charge.balance_charges > 0:
					self.new_loan_amount += flt(charge.balance_charges)

		self.new_loan_amount = flt(self.new_loan_amount, 2)

	def adjust_component(self, amount_to_adjust, component, update_field):
		if amount_to_adjust > 0:
			if amount_to_adjust >= self.get(component):
				old_value = flt(self.get(update_field))
				self.set(update_field, flt(self.get(component)) + old_value)
				amount_to_adjust -= flt(self.get(component))
			else:
				old_value = flt(self.get(update_field))
				self.set(update_field, amount_to_adjust + old_value)
				amount_to_adjust = 0

		return amount_to_adjust

	def before_update_after_submit(self):
		self.validate_status_change()

	def validate_status_change(self):
		doc_before_save = self.get_doc_before_save()
		if not doc_before_save or doc_before_save.status not in ("Approved", "Rejected"):
			return

		if self.status != doc_before_save.status:
			frappe.throw(
				_("Cannot change the status of a Loan Restructure that is already {0}. Cancel it instead.").format(
					_(doc_before_save.status)
				)
			)

	def on_update_after_submit(self):
		doc_before_save = self.get_doc_before_save()

		if doc_before_save.status != "Initiated":
			return

		self.apply_workflow()

	def apply_workflow(self):
		if self.status == "Approved" and self.docstatus.is_submitted():
			if self.restructure_type == "Installment Skip":
				InstallmentSkip(self).validate_demand_not_generated_since_request()

			if self.unaccrued_interest and self.restructure_type == "Normal Restructure":
				self.make_waiver_and_capitalization_for_interest()
				self.make_waiver_and_capitalization_for_penalty()
				self.make_waiver_and_capitalization_for_charges()
				self.set_principal_adjustment_on_restructure()
				self.make_loan_repayment_for_adjustment()

			self.restructure_loan()

			if self.restructure_type == "Normal Restructure":
				self.make_post_restructure_charge_demands()
				self.update_totals()
				self.update_security_deposit_amount()
				self.update_restructure_count()

			self.update_repayment_schedule_status(status="Active")

			if self.restructure_type == "Installment Skip":
				InstallmentSkip(self).update_loan_terms()
		elif self.status == "Rejected":
			self.update_repayment_schedule_status(status="Rejected")

	def update_security_deposit_amount(self, cancel=0):
		allocated_amount_details = frappe.db.get_value(
			"Loan Security Deposit",
			{
				"loan": self.loan,
			},
			["name", "allocated_amount"],
			as_dict=1,
		)

		if allocated_amount_details:
			current_allocated_amount = (
				flt(self.principal_adjusted)
				+ flt(self.adjusted_interest_amount)
				+ flt(self.adjusted_unaccrued_interest)
			)

			if cancel:
				current_allocated_amount = -1 * current_allocated_amount

			final_allocated_amount = current_allocated_amount + flt(
				allocated_amount_details.allocated_amount
			)
			frappe.db.set_value(
				"Loan Security Deposit",
				allocated_amount_details.name,
				"allocated_amount",
				final_allocated_amount,
			)

	def update_restructure_count(self, cancel=0):
		if self.restructure_type == "Normal Restructure":
			increment_count = 1
			if cancel:
				increment_count = 0

			frappe.db.set_value(
				"Loan", self.loan, "loan_restructure_count", self.current_restructure_count + increment_count
			)

	def update_repayment_schedule_status(self, status):
		if status == "Initiated":
			draft_schedule = frappe.db.get_value(
				"Loan Repayment Schedule", {"loan_restructure": self.name, "docstatus": 0}, "name"
			)
			schedule = frappe.get_doc("Loan Repayment Schedule", draft_schedule)
			schedule.flags.ignore_permissions = self.flags.ignore_permissions
			schedule.status = "Initiated"
			schedule.save()
			schedule.submit()
		else:
			frappe.db.set_value(
				"Loan Repayment Schedule", {"loan_restructure": self.name}, "status", status
			)

	def on_submit(self):
		self.set_status()
		self.update_repayment_schedule_status(status="Initiated")
		self.apply_workflow()

	def before_cancel(self):
		if self.restructure_type == "Installment Skip" and self.status == "Approved":
			InstallmentSkip(self).validate_latest_installment_skip()

	def on_cancel(self):
		self.cancel_repayment_schedule()
		if self.status == "Approved":
			self.update_totals_and_status()
			self.cancel_loan_adjustments()
			self.update_restructure_count(cancel=1)

			if self.restructure_type == "Normal Restructure":
				self.update_security_deposit_amount(cancel=1)

			if self.restructure_type == "Installment Skip":
				InstallmentSkip(self).update_loan_terms(cancel=1)

	def update_overdue_amounts(self):
		precision = cint(frappe.db.get_default("currency_precision")) or 2
		amounts = calculate_amounts(
			self.loan, self.restructure_date, loan_disbursement=self.loan_disbursement
		)

		self.pending_principal_amount = flt(amounts.get("pending_principal_amount"), precision)
		self.total_overdue_amount = flt(amounts.get("payable_amount"), precision)
		self.principal_overdue = flt(amounts.get("payable_principal_amount"), precision)
		self.interest_overdue = flt(amounts.get("interest_amount"), precision)
		self.penalty_overdue = flt(amounts.get("penalty_amount"), precision)
		self.unaccrued_interest = flt(
			flt(amounts.get("unaccrued_interest"), precision)
			+ flt(amounts.get("unbooked_interest"), precision),
			precision,
		)

		if self.unaccrued_interest < 0:
			self.unaccrued_interest = 0

		self.available_security_deposit = flt(amounts.get("available_security_deposit"), precision)

		self.fetch_charges_details(amounts.get("unpaid_demands", []))

	def cancel_repayment_schedule(self):
		from lending.loan_management.doctype.loan_demand.loan_demand import reverse_demands
		from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
			reverse_loan_interest_accruals,
		)

		filters = {"loan_restructure": self.name, "docstatus": ("!=", 0)}
		if self.loan_disbursement:
			filters["loan_disbursement"] = self.loan_disbursement

		schedule = frappe.db.get_value(
			"Loan Repayment Schedule",
			filters,
			["name", "docstatus", "posting_date"],
			as_dict=1,
			order_by="docstatus asc",
		)
		if not schedule:
			return

		if schedule.docstatus == 2:
			reverse_loan_interest_accruals(
				self.loan, schedule.posting_date, loan_repayment_schedule=schedule.name
			)
			reverse_demands(self.loan, schedule.posting_date, loan_repayment_schedule=schedule.name)
			return

		doc = frappe.get_doc("Loan Repayment Schedule", schedule.name)
		doc.flags.ignore_permissions = self.flags.ignore_permissions
		doc.flags.ignore_links = True
		doc.reverse_interest_accruals = 1
		doc.cancel()

	def update_totals_and_status(self):
		filters = {"docstatus": 1, "loan": self.loan}

		if self.loan_disbursement:
			filters["loan_disbursement"] = self.loan_disbursement

		active_filters = {**filters, "status": "Active"}
		# Only a Line of Credit loan has an Active schedule for each disbursement
		if frappe.db.get_value("Loan", self.loan, "repayment_schedule_type") != "Line of Credit":
			active_filters.pop("loan_disbursement", None)

		# A later disbursement already replaced the schedule of this restructure
		if frappe.db.exists("Loan Repayment Schedule", active_filters):
			return

		schedule = frappe.db.get_value(
			"Loan Repayment Schedule",
			filters,
			["name", "repayment_frequency"],
			as_dict=1,
			order_by="posting_date desc, creation desc",
			for_update=True,
		)
		# Cancelling the disbursement already cancelled all its schedules
		if not schedule:
			return

		frappe.db.set_value("Loan Repayment Schedule", schedule.name, "status", "Active")
		frappe.db.set_value("Loan", self.loan, "repayment_frequency", schedule.repayment_frequency)

	def validate_waiver_amount(self):
		if flt(self.interest_waiver_amount) > flt(self.interest_overdue) - flt(
			self.adjusted_interest_amount
		):
			frappe.throw(_("Interest Waiver Amount cannot be greater than overdue interest"))

		for charge in self.get("loan_restructure_charges"):
			if flt(charge.charges_waiver_amount) > flt(charge.charges_overdue):
				frappe.throw(_("Waiver amount for charge {0} cannot exceed overdue amount {1}").format(
					charge.charge, charge.charges_overdue
				))

		if flt(self.penal_interest_waiver) > flt(self.penalty_overdue):
			frappe.throw(_("Penalty Waiver cannot be greater than overdue penalty interest"))

		if self.unaccrued_interest_waiver and flt(self.unaccrued_interest_waiver) > flt(
			self.unaccrued_interest
		) - flt(self.adjusted_unaccrued_interest):
			frappe.throw(_("Unaccrued Interest Waiver cannot be greater than overdue amount"))

	def get_charges_details(self, unpaid_demands):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		charges_demands = [d for d in unpaid_demands if d.get("demand_type") == "Charges"]

		merged_charges = {}
		for demand in charges_demands:
			charge_type = demand.get("demand_subtype")
			if charge_type not in merged_charges:
				merged_charges[charge_type] = {
					"charge": charge_type,
					"charges_overdue": 0,
					"capitalize_amount": 0,
					"charges_waiver_amount": 0,
					"balance_charges": 0,
					"treatment_of_other_charges": "Capitalize" if self.restructure_type == "Normal Restructure" else "Carry Forward",
				}
			merged_charges[charge_type]["charges_overdue"] += flt(demand.get("outstanding_amount"), precision)
			merged_charges[charge_type]["balance_charges"] += flt(demand.get("outstanding_amount"), precision)

		charges_details = []
		for charge_data in merged_charges.values():
			charges_details.append(charge_data)

		return charges_details

	def fetch_charges_details(self, unpaid_demands=None):
		if self.restructure_type != "Normal Restructure":
			return

		if unpaid_demands is None:
			return

		current_charges = self.get_charges_details(unpaid_demands)

		existing_charges_map = {}
		for charge_row in self.get("loan_restructure_charges"):
			if not charge_row.is_post_restructure_charge:
				existing_charges_map[charge_row.charge] = charge_row

		processed_charges = set()

		for charge_detail in current_charges:
			charge_type = charge_detail.get("charge")
			processed_charges.add(charge_type)

			if charge_type in existing_charges_map:
				existing_row = existing_charges_map[charge_type]

				if existing_row.get("charges_overdue") != charge_detail.get("charges_overdue"):
					existing_row.charges_overdue = charge_detail.get("charges_overdue")
			else:
				self.append("loan_restructure_charges", charge_detail)

		charges_to_remove = []
		for charge_row in self.get("loan_restructure_charges"):
			if charge_row.is_post_restructure_charge:
				continue
			if charge_row.get("charge") not in processed_charges:
				charges_to_remove.append(charge_row)

		for charge_row in charges_to_remove:
			self.remove(charge_row)

		self.validate_charges_total(unpaid_demands)
		self.calculate_balance_charges()

	def validate_charges_total(self, unpaid_demands):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		charges_demands = [d for d in unpaid_demands if d.get("demand_type") == "Charges"]

		actual_map = {}
		for demand in charges_demands:
			charge_type = demand.get("demand_subtype")
			if charge_type not in actual_map:
				actual_map[charge_type] = 0
			actual_map[charge_type] += flt(demand.get("outstanding_amount"), precision)

		table_map = {}
		for charge_row in self.get("loan_restructure_charges"):
			if charge_row.is_post_restructure_charge:
				continue
			charge_type = charge_row.get("charge")
			if not charge_type:
				continue

			charges_overdue = flt(charge_row.get("charges_overdue"), precision)
			table_map[charge_type] = table_map.get(charge_type, 0) + charges_overdue

		for charge_type, table_total in table_map.items():
			if charge_type not in actual_map:
				frappe.throw(_("Charge {0} does not exist in unpaid demands").format(charge_type))

			actual_total = actual_map.get(charge_type)

			if flt(table_total, precision) != flt(actual_total, precision):
				frappe.throw(_(
					"Total overdue amount for charge {0} is {1}, but table shows {2}. "
					"Please remove the duplicate charges and refresh the page."
				).format(charge_type, actual_total, table_total))

		for charge_type, actual_total in actual_map.items():
			if charge_type not in table_map:
				frappe.throw(_(
					"Charge {0} with overdue amount {1} is missing from the charges table. "
					"Please refresh the page to get latest charges."
				).format(charge_type, actual_total))

	def calculate_balance_charges(self):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		for charge in self.get("loan_restructure_charges"):
			if charge.is_post_restructure_charge:
				charge.charges_overdue = 0
				charge.charges_waiver_amount = 0
				charge.balance_charges = flt(charge.restructure_charge_amount, precision)
				continue

			overdue = flt(charge.get("charges_overdue"), precision)
			capitalize_amount = flt(charge.get("capitalize_amount"), precision)

			if capitalize_amount < 0:
				frappe.throw(_("Capitalize amount for charge {0} cannot be negative").format(charge.charge))

			if capitalize_amount > overdue:
				frappe.throw(_("Capitalize amount for charge {0} cannot exceed overdue amount {1}").format(
					charge.charge, overdue
				))

			charge.charges_waiver_amount = flt(overdue - capitalize_amount, precision)
			charge.balance_charges = flt(capitalize_amount, precision)

	def update_restructured_loan_details(self):
		if not self.new_rate_of_interest:
			self.new_rate_of_interest = self.old_rate_of_interest

		if not self.new_repayment_method:
			self.new_repayment_method = frappe.db.get_value("Loan", self.loan, "repayment_method")

		if not self.new_repayment_period_in_months:
			self.new_repayment_period_in_months = frappe.db.get_value(
				"Loan", self.loan, "repayment_periods"
			)

		if self.new_repayment_method == "Repay Over Number of Periods":
			emi_rounding_method = (
				frappe.db.get_value("Loan Product", self.loan_product, "emi_rounding_method")
				or "Round to Nearest"
			)
			self.new_monthly_repayment_amount = get_monthly_repayment_amount(
				self.new_loan_amount,
				self.new_rate_of_interest,
				self.get_periods_for_emi(),
				self.get_frequency_for_emi(),
				emi_rounding_method,
			)

	def get_frequency_for_emi(self):
		if self.restructure_type == "Installment Skip":
			return InstallmentSkip(self).repayment_frequency()

		return "Monthly"

	def get_periods_for_emi(self):
		if self.restructure_type == "Installment Skip":
			return InstallmentSkip(self).emi_periods()

		return self.new_repayment_period_in_months

	def restructure_loan(self):
		if self.restructure_type == "Normal Restructure":
			# Mark Loan as NPA
			if self.is_npa:
				update_all_linked_loan_customer_npa_status(
					1, self.applicant_type, self.applicant, self.restructure_date, loan=self.loan
				)
				watch_period_days = frappe.db.get_value(
					"Company", self.company, "watch_period_post_loan_restructure_in_days"
				)
				watch_period_end_date = add_days(self.restructure_date, watch_period_days)
				update_watch_period_date_for_all_loans(
					watch_period_end_date, self.applicant_type, self.applicant
				)

			frappe.db.set_value("Loan", self.loan, "days_past_due", 0)
			status = "Restructured"
		else:
			status = "Rescheduled"
		# Mark Old Repayment Schedule as Restructured
		loan_schedule = frappe.qb.DocType("Loan Repayment Schedule")

		query = (
			frappe.qb.update(loan_schedule)
			.set(loan_schedule.status, status)
			.where(
				(loan_schedule.docstatus == 1)
				& (loan_schedule.loan == self.loan)
				& (loan_schedule.status == "Active")
				& (
					(loan_schedule.loan_restructure.isnull())
					| (loan_schedule.loan_restructure == "")
					| (loan_schedule.loan_restructure != self.name)
				)
			)
		)

		if self.loan_disbursement:
			query = query.where(loan_schedule.loan_disbursement == self.loan_disbursement)

		query.run()

	def make_update_draft_loan_repayment_schedule(self):
		adjusted_interest = 0

		if self.treatment_of_normal_interest == "Add To First EMI":
			adjusted_interest += self.balance_interest_amount

		if self.unaccrued_interest_treatment == "Add To First EMI":
			adjusted_interest += self.balance_unaccrued_interest

		filters = {"loan_restructure": self.name, "docstatus": 0}

		if self.loan_disbursement:
			filters["loan_disbursement"] = self.loan_disbursement

		draft_schedule = frappe.db.get_value("Loan Repayment Schedule", filters, "name")
		if draft_schedule:
			schedule = frappe.get_doc("Loan Repayment Schedule", draft_schedule, for_update=True)
			schedule.flags.ignore_permissions = self.flags.ignore_permissions
			schedule.update(self.get_schedule_details(adjusted_interest))
			schedule.save()
		else:
			schedule = frappe.new_doc("Loan Repayment Schedule")
			schedule.flags.ignore_permissions = self.flags.ignore_permissions
			schedule_details = self.get_schedule_details(adjusted_interest)
			schedule.update(schedule_details)
			schedule.insert()

	def get_new_repayment_frequency(self):
		old_repayment_frequency = self.old_repayment_frequency or self.get_active_schedule_frequency()

		if old_repayment_frequency == "One Time" and self.new_repayment_period_in_months > 1:
			return "Monthly"

		return old_repayment_frequency

	def get_active_schedule_frequency(self):
		filters = {"loan": self.loan, "docstatus": 1, "status": "Active"}
		if self.loan_disbursement:
			filters["loan_disbursement"] = self.loan_disbursement

		return frappe.db.get_value("Loan Repayment Schedule", filters, "repayment_frequency")

	def get_schedule_details(self, adjusted_interest=0):
		return {
			"loan": self.loan,
			"loan_restructure": self.name,
			"repayment_method": self.new_repayment_method,
			"repayment_start_date": self.repayment_start_date,
			"moratorium_end_date": self.moratorium_end_date,
			"repayment_periods": self.new_repayment_period_in_months,
			"monthly_repayment_amount": self.new_monthly_repayment_amount,
			"rate_of_interest": self.new_rate_of_interest,
			"loan_amount": self.new_loan_amount,
			"current_principal_amount": self.new_loan_amount,
			"posting_date": self.restructure_date,
			"repayment_frequency": self.get_new_repayment_frequency(),
			"adjusted_interest": adjusted_interest
			if self.restructure_type in ("Normal Restructure", "Installment Skip")
			else 0,
			"restructure_type": self.restructure_type,
			"loan_disbursement": self.loan_disbursement,
		}

	def update_totals(self, cancel=0):
		total_payment = 0
		total_interest_payable = 0

		if not cancel:
			filters = {"loan_restructure": self.name, "docstatus": 1, "status": "Initiated"}
		else:
			filters = {"docstatus": 1, "status": "Active"}

		schedule = frappe.get_doc("Loan Repayment Schedule", filters)

		for data in schedule.repayment_schedule:
			total_payment += data.total_payment
			total_interest_payable += data.interest_amount

		total_principal_paid = 0
		total_amount_paid = 0
		loan_amount = self.new_loan_amount
		monthly_repayment_amount = schedule.monthly_repayment_amount
		repayment_frequency = schedule.repayment_frequency

		if cancel:
			total_principal_paid = self.total_principal_paid
			total_amount_paid = self.total_amount_paid
			loan_amount = self.disbursed_amount
			monthly_repayment_amount = self.old_emi
			repayment_frequency = self.old_repayment_frequency

		frappe.db.set_value(
			"Loan",
			self.loan,
			{
				"loan_amount": loan_amount,
				"rate_of_interest": self.new_rate_of_interest,
				"monthly_repayment_amount": monthly_repayment_amount,
				"repayment_frequency": repayment_frequency,
				"total_payment": total_payment,
				"total_interest_payable": total_interest_payable,
				"total_principal_paid": total_principal_paid,
				"total_amount_paid": total_amount_paid,
				"repayment_periods": self.new_repayment_period_in_months,
				"tenure_post_restructure": self.new_repayment_period_in_months + self.completed_tenure,
			},
		)

	def make_waiver_and_capitalization_for_interest(self):
		from lending.loan_management.doctype.loan_demand.loan_demand import create_loan_demand

		if self.balance_interest_amount and self.treatment_of_normal_interest == "Capitalize":
			create_loan_repayment(
				self.loan,
				self.restructure_date,
				"Interest Capitalization",
				self.balance_interest_amount,
				restructure_name=self.name,
			)

		if self.interest_waiver_amount:
			create_loan_repayment(
				self.loan,
				self.restructure_date,
				"Interest Waiver",
				self.interest_waiver_amount,
				restructure_name=self.name,
			)

		if self.balance_unaccrued_interest and self.unaccrued_interest_treatment == "Capitalize":
			create_loan_repayment(
				self.loan,
				self.restructure_date,
				"Interest Capitalization",
				self.balance_unaccrued_interest,
				restructure_name=self.name,
			)

		if self.unaccrued_interest_waiver:
			create_loan_demand(
				self.loan,
				self.restructure_date,
				"EMI",
				"Interest",
				self.unaccrued_interest_waiver,
			)

			create_loan_repayment(
				self.loan,
				self.restructure_date,
				"Interest Waiver",
				self.unaccrued_interest_waiver,
				restructure_name=self.name,
			)

	def make_waiver_and_capitalization_for_penalty(self):
		if self.penal_interest_waiver:
			create_loan_repayment(
				self.loan,
				self.restructure_date,
				"Penalty Waiver",
				self.penal_interest_waiver,
				restructure_name=self.name,
			)

		if self.balance_penalty_amount and self.treatment_of_penal_interest == "Capitalize":
			create_loan_repayment(
				self.loan,
				self.restructure_date,
				"Penalty Capitalization",
				self.balance_penalty_amount,
				restructure_name=self.name,
			)

	def make_waiver_and_capitalization_for_charges(self):
		for charge in self.get("loan_restructure_charges"):
			if charge.is_post_restructure_charge:
				continue
			if flt(charge.charges_waiver_amount) > 0:
				create_loan_repayment(
					self.loan,
					self.restructure_date,
					"Charges Waiver",
					charge.charges_waiver_amount,
					restructure_name=self.name,
					charge_code=charge.charge
				)

			if flt(charge.capitalize_amount) > 0 and charge.treatment_of_other_charges == "Capitalize":
				create_loan_repayment(
					self.loan,
					self.restructure_date,
					"Charges Capitalization",
					charge.capitalize_amount,
					restructure_name=self.name,
					charge_code=charge.charge
				)

	def set_principal_adjustment_on_restructure(self):
		if flt(self.principal_overdue) > 0 and flt(self.principal_adjusted) == 0:
			self.principal_adjusted = flt(self.principal_overdue)

	def make_post_restructure_charge_demands(self):
		from lending.loan_management.doctype.loan_disbursement.loan_disbursement import (
			make_sales_invoice_for_charge,
		)

		post_restructure_charges = [
			frappe._dict(charge=charge.charge, amount=flt(charge.restructure_charge_amount))
			for charge in self.get("loan_restructure_charges")
			if charge.is_post_restructure_charge and flt(charge.restructure_charge_amount) > 0
		]

		if post_restructure_charges:
			sales_invoice = make_sales_invoice_for_charge(
				self.loan,
				"loan_restructure",
				self.name,
				self.applicant if self.applicant_type == "Customer" else None,
				self.restructure_date,
				self.company,
				post_restructure_charges,
			)
			if sales_invoice:
				create_loan_repayment(
					self.loan,
					self.restructure_date,
					"Charges Capitalization",
					sales_invoice.grand_total,
					restructure_name=self.name,
					charge_code=post_restructure_charges
				)

	def make_loan_repayment_for_adjustment(self):
		if self.principal_adjusted:
			create_loan_repayment(
				self.loan,
				self.restructure_date,
				"Principal Capitalization",
				self.principal_adjusted,
				restructure_name=self.name,
			)

		if self.adjusted_interest_amount:
			create_loan_repayment(
				self.loan,
				self.restructure_date,
				"Interest Adjustment",
				self.adjusted_interest_amount,
				restructure_name=self.name,
			)

	def cancel_loan_adjustments(self):
		for d in frappe.get_all("Loan Repayment", {"loan_restructure": self.name}):
			doc = frappe.get_doc("Loan Repayment", d.name)
			doc.cancel()


def create_loan_repayment(
	loan,
	posting_date,
	repayment_type,
	waiver_amount,
	restructure_name=None,
	adjustment_name=None,
	is_write_off_waiver=0,
	payment_account=None,
	loan_disbursement=None,
	charge_code=None,
):
	repayment = frappe.new_doc("Loan Repayment")
	repayment.offset_based_on_npa = 1
	repayment.against_loan = loan
	repayment.value_date = posting_date
	repayment.repayment_type = repayment_type
	repayment.amount_paid = waiver_amount
	repayment.loan_adjustment = adjustment_name
	repayment.loan_restructure = restructure_name
	repayment.is_write_off_waiver = is_write_off_waiver
	repayment.payment_account = payment_account
	repayment.loan_disbursement = loan_disbursement

	if charge_code and waiver_amount > 0:
		if isinstance(charge_code, list):
			for charge in charge_code:
				repayment.append("payable_charges", {
					"charge_code": charge.get("charge"),
					"amount": charge.get("amount")
				})
		else:
			repayment.append("payable_charges", {
				"charge_code": charge_code,
				"amount": waiver_amount
			})

	# submit in one step, save() then submit() runs validate and writes the rows twice
	repayment.docstatus = 1
	repayment.insert()
	return repayment


def create_update_loan_reschedule(
	loan,
	posting_date,
	loan_repayment,
	repayment_type,
	principal_adjusted,
	allocated_interest,
	loan_disbursement=None,
):
	if frappe.db.get_value("Loan Restructure", {"loan_repayment": loan_repayment, "docstatus": 0}):
		loan_restructure = frappe.get_doc("Loan Restructure", {"loan_repayment": loan_repayment})
	else:
		loan_restructure = frappe.new_doc("Loan Restructure")
		loan_restructure.loan_repayment = loan_repayment

	loan_restructure.update(
		get_restructure_details(
			loan,
			posting_date,
			repayment_type,
			principal_adjusted,
			allocated_interest,
			loan_disbursement=loan_disbursement,
		)
	)

	loan_restructure.save()


def get_restructure_details(
	loan, posting_date, repayment_type, principal_adjusted, allocated_interest, loan_disbursement=None
):
	(
		pending_tenure,
		monthly_repayment_amount,
		repayment_start_date,
		moratorium_end_date,
	) = get_pending_tenure_and_start_date(
		loan, posting_date, repayment_type, loan_disbursement=loan_disbursement
	)

	loan_restructure = {
		"loan": loan,
		"restructure_type": repayment_type,
		"restructure_date": posting_date,
		"repayment_start_date": repayment_start_date,
		"moratorium_end_date": moratorium_end_date,
		"principal_adjusted": principal_adjusted,
		"adjusted_unaccrued_interest": allocated_interest,
		"loan_disbursement": loan_disbursement,
	}

	amount_paid = flt(principal_adjusted) + flt(allocated_interest)

	if (
		repayment_type == "Advance Payment"
		and get_advance_payment_handling(loan) == "Reduce EMI"
		and flt(amount_paid) >= flt(monthly_repayment_amount)
	):
		loan_restructure["new_repayment_method"] = "Repay Over Number of Periods"
		loan_restructure["new_repayment_period_in_months"] = pending_tenure
	else:
		loan_restructure["new_repayment_method"] = "Repay Fixed Amount per Period"
		loan_restructure["new_monthly_repayment_amount"] = monthly_repayment_amount
		loan_restructure["new_repayment_period_in_months"] = pending_tenure

	return loan_restructure


def get_advance_payment_handling(loan):
	loan_product = frappe.db.get_value("Loan", loan, "loan_product")
	return (
		frappe.db.get_value("Loan Product", loan_product, "advance_payment_handling") or "Reduce Tenure"
	)


def get_pending_tenure_and_start_date(loan, posting_date, repayment_type, loan_disbursement=None):
	filters = {"loan": loan, "docstatus": 1, "status": "Active"}
	if loan_disbursement:
		filters["loan_disbursement"] = loan_disbursement

	(
		schedule,
		prev_tenure,
		monthly_repayment_amount,
		repayment_frequency,
		prev_repayment_start_date,
		moratorium_end_date,
	) = frappe.db.get_value(
		"Loan Repayment Schedule",
		filters,
		[
			"name",
			"repayment_periods",
			"monthly_repayment_amount",
			"repayment_frequency",
			"repayment_start_date",
			"moratorium_end_date",
		],
	)

	if repayment_frequency == "One Time":
		repayment_start_date = prev_repayment_start_date
	else:
		if getdate(posting_date) <= getdate(prev_repayment_start_date):
			repayment_start_date = prev_repayment_start_date
		else:
			repayment_start_date = frappe.db.get_value(
				"Repayment Schedule",
				{"parent": schedule, "payment_date": (">=", posting_date)},
				["payment_date"],
				order_by="payment_date asc",
			)

	if moratorium_end_date and getdate(posting_date) > getdate(moratorium_end_date):
		moratorium_end_date = None

	return prev_tenure, monthly_repayment_amount, repayment_start_date, moratorium_end_date

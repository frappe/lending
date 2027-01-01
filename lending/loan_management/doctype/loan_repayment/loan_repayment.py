# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import traceback
from collections import defaultdict
from datetime import date, datetime

import frappe
from frappe import _
from frappe.query_builder import Case, DocType
from frappe.query_builder import functions as fn
from frappe.query_builder.functions import Coalesce, Max, Round, Sum
from frappe.utils import add_days, cint, flt, get_datetime, getdate, random_string

import erpnext
from erpnext.accounts.general_ledger import make_reverse_gl_entries, process_gl_map

from lending.loan_management.controllers.loan_controller import LoanController
from lending.loan_management.doctype.loan_limit_change_log.loan_limit_change_log import (
	create_loan_limit_change_log,
)
from lending.loan_management.doctype.loan_product.loan_product import (
	get_loan_product_account,
	get_loan_product_accounts,
)
from lending.loan_management.doctype.loan_security_assignment.loan_security_assignment import (
	update_loan_securities_values,
)
from lending.loan_management.doctype.loan_security_shortfall.loan_security_shortfall import (
	update_shortfall_status,
)
from lending.loan_management.utils import loan_accounting_enabled


class LoanRepayment(LoanController):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from lending.loan_management.doctype.loan_repayment_charges.loan_repayment_charges import (
			LoanRepaymentCharges,
		)
		from lending.loan_management.doctype.loan_repayment_detail.loan_repayment_detail import (
			LoanRepaymentDetail,
		)
		from lending.loan_management.doctype.prepayment_charges.prepayment_charges import (
			PrepaymentCharges,
		)

		against_loan: DF.Link
		amended_from: DF.Link | None
		amount_paid: DF.Currency
		applicant: DF.DynamicLink
		applicant_type: DF.Literal["Employee", "Member", "Customer"]
		bank_account: DF.Link | None
		bulk_repayment_log: DF.Link | None
		clearance_date: DF.Date | None
		company: DF.Link | None
		cost_center: DF.Link | None
		days_past_due: DF.Int
		due_date: DF.Date | None
		excess_amount: DF.Currency
		full_settlement_job: DF.Data | None
		interest_payable: DF.Currency
		is_backdated: DF.Check
		is_imported: DF.Check
		is_invoice_generated: DF.Check
		is_npa: DF.Check
		is_term_loan: DF.Check
		is_write_off_waiver: DF.Check
		loan_account: DF.Link | None
		loan_adjustment: DF.Link | None
		loan_disbursement: DF.Link | None
		loan_partner: DF.Link | None
		loan_partner_interest_rate: DF.Percent
		loan_partner_payment_ratio: DF.Percent
		loan_partner_repayment_schedule_type: DF.Data | None
		loan_partner_share_percentage: DF.Percent
		loan_product: DF.Link | None
		loan_restructure: DF.Link | None
		manual_remarks: DF.SmallText | None
		mode_of_payment: DF.Link | None
		payable_amount: DF.Currency
		payable_charges: DF.Table[LoanRepaymentCharges]
		payable_principal_amount: DF.Currency
		payment_account: DF.Link | None
		penalty_amount: DF.Currency
		penalty_income_account: DF.Link | None
		pending_principal_amount: DF.Currency
		posting_date: DF.Datetime
		prepayment_charges: DF.Table[PrepaymentCharges]
		principal_amount_paid: DF.Currency
		rate_of_interest: DF.Percent
		reference_date: DF.Date | None
		reference_number: DF.Data | None
		repayment_details: DF.Table[LoanRepaymentDetail]
		repayment_schedule_type: DF.Data | None
		repayment_type: DF.Literal["Normal Repayment", "Interest Waiver", "Penalty Waiver", "Charges Waiver", "Principal Adjustment", "Interest Carry Forward", "Write Off Recovery", "Security Deposit Adjustment", "Advance Payment", "Pre Payment", "Subsidy Adjustments", "Loan Closure", "Partial Settlement", "Full Settlement", "Write Off Settlement", "Charge Payment", "Penalty Capitalization", "Interest Capitalization", "Charges Capitalization", "Principal Capitalization"]
		shortfall_amount: DF.Currency
		total_charges_paid: DF.Currency
		total_charges_payable: DF.Currency
		total_interest_paid: DF.Currency
		total_partner_interest_share: DF.Currency
		total_partner_principal_share: DF.Currency
		total_penalty_paid: DF.Currency
		unbooked_interest_paid: DF.Currency
		unbooked_penalty_paid: DF.Currency
		value_date: DF.Datetime
	# end: auto-generated types

	def before_validate(self):
		self.set_repayment_account()

	def validate(self):
		if frappe.flags.in_import:
			self.is_imported = 1
			self.check_import_total_amount()
			return

		self.posting_date = get_datetime()

		if not self.value_date:
			self.value_date = get_datetime()

		charges = None
		if self.get("payable_charges"):
			if self.repayment_type == "Charge Payment" or (self.repayment_type in ("Charges Waiver", "Charges Capitalization") and self.loan_restructure):
				charges = [d.get("charge_code") for d in self.get("payable_charges")]
			else:
				frappe.throw(_("Payable Charges can only be added if Charge Payment, or for Charges Waiver/Capitalization during Loan Restructure"))

		self.validate_repayment_type()
		self.validate_disbursement_link()

		if self.loan_disbursement and self.repayment_type not in [
			"Interest Waiver",
			"Penalty Waiver",
			"Charges Waiver",
		]:
			self.validate_open_disbursement()
		self.no_repayments_during_moratorium()
		self.validate_value_date_after_restructure()
		self.validate_value_date_after_migrated_penalty()
		self.check_future_entries()
		self.set_partner_payment_ratio()

		amounts = calculate_amounts(
			self.against_loan,
			self.value_date,
			payment_type=self.repayment_type,
			charges=charges,
			loan_disbursement=self.loan_disbursement,
			for_update=True,
		)

		self.set_missing_values(amounts)
		self.validate_security_deposit_amount(amounts)
		self.validate_amount(amounts)
		self.allocate_amounts(amounts)

		if self.flags.from_bulk_payment:
			# demands are paid in the repost, which would reverse these rows first
			self.set("repayment_details", [])

	def on_update(self):
		if self.is_imported:
			return

		from lending.loan_management.doctype.loan_restructure.loan_restructure import (
			create_update_loan_reschedule,
		)

		precision = cint(frappe.db.get_default("currency_precision")) or 2

		excess_amount = flt(self.principal_amount_paid, precision) - flt(self.pending_principal_amount, precision)

		if self.repayment_type in ("Advance Payment", "Pre Payment") and excess_amount < 0:
			if flt(self.amount_paid, precision) > flt(self.payable_amount, precision):
				create_update_loan_reschedule(
					self.against_loan,
					self.value_date,
					self.name,
					self.repayment_type,
					self.principal_amount_paid,
					self.unbooked_interest_paid,
					loan_disbursement=self.loan_disbursement,
				)

	def on_submit(self):
		if self.is_imported:
			frappe.db.get_value("Loan", self.against_loan, "name", for_update=True)
			self.update_paid_amounts()
			return

		from lending.loan_management.doctype.loan_demand.loan_demand import reverse_demands
		from lending.loan_management.doctype.loan_disbursement.loan_disbursement import (
			make_sales_invoice_for_charge,
		)
		from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
			reverse_loan_interest_accruals,
		)
		from lending.loan_management.doctype.loan_restructure.loan_restructure import (
			create_update_loan_reschedule,
		)
		from lending.loan_management.doctype.process_loan_classification.process_loan_classification import (
			create_process_loan_classification,
		)
		from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
			process_daily_loan_demands,
		)
		from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
			process_loan_interest_accrual_for_loans,
		)

		if self.flags.from_bulk_payment:
			self.update_security_deposit_amount()
			return

		precision = cint(frappe.db.get_default("currency_precision")) or 2

		reversed_accruals = []

		if self.get("prepayment_charges") and loan_accounting_enabled(self.company):
			make_sales_invoice_for_charge(
				self.against_loan,
				"loan_repayment",
				self.name,
				self.applicant if self.applicant_type == "Customer" else None,
				self.value_date,
				self.company,
				self.get("prepayment_charges"),
			)

		on_settlement_or_closure = False

		if flt(self.principal_amount_paid, precision) > 0 and flt(self.principal_amount_paid, precision) >= flt(self.pending_principal_amount, precision):
			on_settlement_or_closure = True

		if self.repayment_type in ("Advance Payment", "Pre Payment"):
			reversed_accruals += self.reverse_future_accruals_and_demands(on_settlement_or_closure=on_settlement_or_closure)

		if flt(self.principal_amount_paid, precision) < flt(self.pending_principal_amount, precision):
			if (
				self.is_term_loan
				and self.repayment_type in ("Advance Payment", "Pre Payment")
				or self.get("prepayment_charges")
			):
				amounts = calculate_amounts(
					self.against_loan,
					self.value_date,
					payment_type=self.repayment_type,
					loan_disbursement=self.loan_disbursement,
					for_update=True,
				)
				self.allocate_amounts(amounts, on_submit=True)
				self.db_update_all()

				if self.repayment_type in ("Advance Payment", "Pre Payment"):
					create_update_loan_reschedule(
						self.against_loan,
						self.value_date,
						self.name,
						self.repayment_type,
						self.principal_amount_paid,
						self.unbooked_interest_paid,
						loan_disbursement=self.loan_disbursement,
					)

					self.process_reschedule()

		if self.repayment_type not in ("Advance Payment", "Pre Payment") or (
			flt(self.principal_amount_paid, precision) >= flt(self.pending_principal_amount, precision)
		):
			self.book_interest_accrued_not_demanded()
			if self.is_term_loan:
				self.book_pending_principal()

		self.update_paid_amounts()
		self.handle_auto_demand_write_off()
		self.update_demands()
		self.update_security_deposit_amount()

		if not self.is_write_off_waiver:
			self.enqueue_installment_count_update()

		if self.repayment_type == "Full Settlement":
			if not frappe.flags.in_test:
				job_name = frappe.enqueue(self.post_write_off_settlements, enqueue_after_commit=True)
				self.db_set("full_settlement_job", job_name)
			else:
				self.post_write_off_settlements()

		self.enqueue_shortfall_status_update()
		update_loan_securities_values(self.against_loan, self.principal_amount_paid, self.doctype)
		self.create_loan_limit_change_log()
		self.make_gl_entries()

		if (
			self.is_term_loan
			and self.repayment_type
			not in ("Interest Waiver", "Penalty Waiver", "Charges Waiver", "Write Off Recovery")
			and not self.flags.from_repost
		):
			max_date = None
			reversed_accruals += (
				reverse_loan_interest_accruals(
					self.against_loan,
					self.value_date,
					interest_type="Penal Interest",
					loan_disbursement=self.loan_disbursement,
					in_background=True if self.repayment_type == "Full Settlement" else False,
				)
				or []
			)

			if self.repayment_type in ("Full Settlement", "Write Off Settlement"):
				reversed_accruals += (
					reverse_loan_interest_accruals(
						self.against_loan,
						self.value_date,
						interest_type="Normal Interest",
						in_background=True,
					)
					or []
				)

			if not self.is_write_off_waiver:
				reverse_demands(
					self.against_loan,
					self.value_date,
					demand_type="Penalty",
					loan_disbursement=self.loan_disbursement,
					future_demands=True,
				)

			if reversed_accruals:
				create_process_loan_classification(
					posting_date=self.value_date,
					loan_product=self.loan_product,
					loan=self.against_loan,
					loan_disbursement=self.loan_disbursement,
					payment_reference=self.name,
					is_backdated=1,
				)
			else:
				if frappe.flags.in_test:
					create_process_loan_classification(
						posting_date=self.value_date,
						loan_product=self.loan_product,
						loan=self.against_loan,
						loan_disbursement=self.loan_disbursement,
						is_backdated=0,
					)
				else:
					frappe.enqueue(
						create_process_loan_classification,
						posting_date=self.value_date,
						loan_product=self.loan_product,
						loan=self.against_loan,
						loan_disbursement=self.loan_disbursement,
						is_backdated=0,
						enqueue_after_commit=True,
					)

			if reversed_accruals and not self.is_write_off_waiver:
				dates = [getdate(d.get("posting_date")) for d in reversed_accruals]
				max_date = max(dates)
				if getdate(max_date) > getdate(self.value_date):
					process_loan_interest_accrual_for_loans(
						posting_date=max_date,
						loan=self.against_loan,
						loan_product=self.loan_product,
						loan_disbursement=self.loan_disbursement,
						from_demand=True,
					)
					process_daily_loan_demands(posting_date=add_days(max_date, 1), loan=self.against_loan)

		if not self.is_term_loan:
			process_loan_interest_accrual_for_loans(
				posting_date=self.value_date,
				loan=self.against_loan,
				loan_product=self.loan_product,
				loan_disbursement=self.loan_disbursement,
			)
			process_daily_loan_demands(
				posting_date=self.value_date,
				loan_product=self.loan_product,
				loan=self.against_loan,
			)

		if self.is_backdated and not self.is_write_off_waiver:
			if frappe.flags.in_test:
				self.create_repost()
			else:
				frappe.enqueue(
					self.create_repost,
					enqueue_after_commit=True,
				)
			return

		self.create_auto_waiver()

	def create_repost(self):
		from lending.loan_management.doctype.loan_repayment_repost.loan_repayment_repost import (
			process_loan_repayment_repost,
		)

		repost = frappe.new_doc("Loan Repayment Repost")
		repost.loan = self.against_loan
		repost.loan_disbursement = self.loan_disbursement
		repost.repost_date = self.value_date
		repost.cancel_future_accruals_and_demands = True
		repost.cancel_future_emi_demands = True
		repost.insert()

		if frappe.flags.in_test:
			repost.submit()
		else:
			repost.db_set("status", "Queued")
			frappe.enqueue(
				process_loan_repayment_repost,
				queue="long",
				timeout=36000,
				enqueue_after_commit=True,
				job_id=f"loan_repayment_repost::{repost.name}",
				deduplicate=True,
				repost=repost.name,
			)

	def check_import_total_amount(self):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		total_amount = flt(self.principal_amount_paid, precision) + flt(self.total_interest_paid, precision) + flt(
			self.total_penalty_paid, precision
		) + flt(self.total_charges_paid, precision) + flt(self.unbooked_interest_paid, precision) + flt(
			self.unbooked_penalty_paid, precision
		)

		if flt(self.amount_paid, precision) != flt(total_amount, precision):
			frappe.throw(
				_("Amount Paid must equal the sum of Principal, Interest, Penalty, Charges, Unbooked Interest, and Unbooked Penalty.")
			)

	def post_suspense_entries(self, base_amount_map=None, cancel=0):
		from lending.loan_management.doctype.loan_write_off.loan_write_off import (
			write_off_suspense_entries,
		)

		if not base_amount_map:
			base_amount_map = self.make_credit_note_for_charge_waivers(cancel=cancel)

		foreclosure_type = ""
		if self.loan_adjustment:
			foreclosure_type = frappe.db.get_value(
				"Loan Adjustment", self.loan_adjustment, "foreclosure_type"
			)

		if self.is_npa and (
			self.repayment_type
			not in (
				"Interest Waiver",
				"Penalty Waiver",
				"Charges Waiver",
				"Principal Adjustment",
				"Write Off Recovery",
				"Write Off Settlement",
			)
			or foreclosure_type
		):
			additional_interest = sum(
				d.paid_amount for d in self.get("repayment_details") if d.demand_type == "Additional Interest"
			)
			total_penalty_paid = self.total_penalty_paid - additional_interest

			if foreclosure_type and self.repayment_type in (
				"Interest Waiver",
				"Penalty Waiver",
				"Charges Waiver",
			):
				is_write_off = 1
			else:
				is_write_off = 0

			if self.total_interest_paid > 0 or total_penalty_paid > 0:
				write_off_suspense_entries(
					self.against_loan,
					self.loan_product,
					self.posting_date,
					self.value_date,
					self.company,
					interest_amount=self.total_interest_paid,
					penalty_amount=total_penalty_paid,
					additional_interest_amount=additional_interest,
					on_payment_allocation=True,
					is_write_off=is_write_off,
					is_reverse=cancel,
				)

			if self.total_charges_paid > 0:
				self.write_off_charges(is_write_off, base_amount_map, is_reverse=cancel)

	def write_off_charges(self, is_write_off, base_amount_map, is_reverse=0):
		from lending.loan_management.doctype.loan_write_off.loan_write_off import write_off_charges

		charge_amount_map = {}
		charges = []

		for demand in self.get("repayment_details"):
			if demand.demand_type == "Charges":
				charge_amount_map[demand.demand_subtype] = demand.paid_amount
				charges.append(demand.demand_subtype)

		accounts = frappe._dict(
			frappe.db.get_all(
				"Loan Charges",
				{"parent": self.loan_product, "charge_type": ("in", charges)},
				[
					"charge_type",
					"suspense_account",
				],
				as_list=1,
			)
		)

		account_charge_map = {}
		for charge in charges:
			account_charge_map[accounts.get(charge)] = charge_amount_map.get(charge)

		write_off_charges(
			self.against_loan,
			self.posting_date,
			self.value_date,
			self.company,
			amount_details=account_charge_map,
			on_write_off=bool(is_write_off),
			base_amount_map=base_amount_map,
			is_reverse=is_reverse,
		)

	def book_pending_principal(self):
		from lending.loan_management.doctype.loan_demand.loan_demand import create_loan_demand

		overdue_principal_paid = 0
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		for d in self.get("repayment_details"):
			if d.demand_subtype == "Principal":
				overdue_principal_paid += d.paid_amount

		if (
			self.principal_amount_paid - overdue_principal_paid > 0
			and overdue_principal_paid >= self.payable_principal_amount
			# Partial Settlement doesn't auto-waive leftover interest/penalty like
			# Full Settlement/Write Off flows do, so only book ahead-of-schedule
			# principal once the full payable amount is actually covered.
			and not (
				self.repayment_type == "Partial Settlement"
				and flt(self.amount_paid, precision) < flt(self.payable_amount, precision)
			)
		):
			amount = self.principal_amount_paid - overdue_principal_paid
			create_loan_demand(
				self.against_loan,
				self.value_date,
				"EMI",
				"Principal",
				flt(amount, precision),
				paid_amount=flt(amount, precision),
				loan_disbursement=self.loan_disbursement,
				loan_repayment=self.name,
			)

	def process_reschedule(self):
		loan_restructure = frappe.get_doc("Loan Restructure", {"loan_repayment": self.name})
		loan_restructure.flags.ignore_links = True
		loan_restructure.status = "Approved"
		loan_restructure.submit()

	def reverse_future_accruals_and_demands(
		self, on_settlement_or_closure=False, loan_repayment=None
	):
		from lending.loan_management.doctype.loan_demand.loan_demand import reverse_demands
		from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
			reverse_loan_interest_accruals,
		)

		on_back_dated_prepayment = False

		loan_repayment_schedule = ""
		if self.repayment_type in ("Pre Payment", "Advance Payment"):
			loan_restructure = frappe.db.get_value("Loan Restructure", {"loan_repayment": self.name})
			if loan_restructure:
				loan_repayment_schedule = frappe.db.get_value(
					"Loan Repayment Schedule", {"loan_restructure": loan_restructure}, "name"
				)
				on_back_dated_prepayment = True

		accruals = reverse_loan_interest_accruals(
			self.against_loan,
			self.value_date,
			interest_type="Normal Interest",
			loan_disbursement=self.loan_disbursement,
			loan_repayment_schedule=loan_repayment_schedule,
			future_accruals=on_back_dated_prepayment,
		)

		reverse_demands(
			self.against_loan,
			self.value_date,
			demand_type="EMI",
			loan_disbursement=self.loan_disbursement,
			on_settlement_or_closure=on_settlement_or_closure,
			loan_repayment_schedule=loan_repayment_schedule,
			future_demands=on_back_dated_prepayment,
			loan_repayment=loan_repayment,
		)

		return accruals

	def set_repayment_account(self):
		if not self.payment_account and self.mode_of_payment:
			self.payment_account = frappe.db.get_value(
				"Mode of Payment Account",
				{"parent": self.mode_of_payment, "company": self.company},
				"default_account",
			)

		if not self.payment_account and self.bank_account:
			self.payment_account = frappe.db.get_value("Bank Account", self.bank_account, "account")

		repayment_account_map = {
			"Interest Waiver": "interest_waiver_account",
			"Penalty Waiver": "penalty_waiver_account",
			"Security Deposit Adjustment": "security_deposit_account",
		}

		if self.repayment_type in ("Write Off Recovery", "Write Off Settlement"):
			write_off_recovery_account = frappe.get_cached_value(
				"Loan Product", self.loan_product, "write_off_recovery_account"
			)
			if not write_off_recovery_account:
				frappe.throw(
					_("Please set Write Off Recovery Account in Loan Product {0}").format(self.loan_product)
				)

			self.loan_account = write_off_recovery_account

		if not self.payment_account and repayment_account_map.get(self.repayment_type):
			self.payment_account = frappe.get_cached_value(
				"Loan Product", self.loan_product, repayment_account_map.get(self.repayment_type)
			)

		if not self.payment_account:
			self.payment_account = frappe.get_cached_value("Loan Product", self.loan_product, "payment_account")

	def make_credit_note_for_charge_waivers(self, cancel=0):
		base_amount_details = {}
		from lending.loan_management.doctype.loan_demand.loan_demand import make_credit_note

		if self.repayment_type == "Charges Waiver":
			if cancel:
				credit_notes = frappe.get_all(
					"Sales Invoice",
					{"loan_repayment": self.name, "docstatus": 1, "is_return": 1},
					pluck="name",
				)

				for credit_note in credit_notes:
					credit_note_doc = frappe.get_doc("Sales Invoice", credit_note)
					for item in credit_note_doc.get("items"):
						waiver_account = item.get("income_account")
						base_amount_details.setdefault(waiver_account, 0)
						base_amount_details[waiver_account] += abs(item.base_net_amount)

					credit_note_doc.flags.ignore_links = True
					credit_note_doc.cancel()

				return base_amount_details

			loan_demand_names = [d.loan_demand for d in self.get("repayment_details") if d.loan_demand]
			demand_doc_map = {}
			if loan_demand_names:
				for row in frappe.db.get_all(
					"Loan Demand",
					filters={"name": ("in", loan_demand_names)},
					fields=["name", "company", "demand_subtype", "applicant", "loan", "sales_invoice"],
				):
					demand_doc_map[row.name] = row

			for demand in self.get("repayment_details"):
				demand_doc = demand_doc_map.get(demand.loan_demand)

				waiver_account = self.get_charges_waiver_account(self.loan_product, demand.demand_subtype)
				credit_note = make_credit_note(
					demand_doc.company,
					demand_doc.demand_subtype,
					demand_doc.applicant,
					demand_doc.loan,
					demand_doc.sales_invoice,
					self.posting_date,
					amount=demand.paid_amount,
					loan_repayment=self.name,
					waiver_account=waiver_account,
					posting_date=getdate(self.posting_date),
					value_date=self.value_date,
				)

				base_amount_details.setdefault(waiver_account, 0)
				base_amount_details[waiver_account] += abs(credit_note.base_net_total)

		return base_amount_details

	def create_loan_limit_change_log(self):
		if self.repayment_schedule_type == "Line of Credit":
			create_loan_limit_change_log(
				loan=self.against_loan,
				event="Repayment",
				change_date=self.value_date,
				value_type="Available Limit Amount",
				value_change=self.principal_amount_paid,
			)

	def before_cancel(self):
		self.validate_cancel_after_restructure()

	def validate_cancel_after_restructure(self):
		from lending.loan_management.doctype.loan_repayment_repost.loan_repayment_repost import (
			get_last_restructure,
		)

		if self.loan_restructure:
			return

		restructure = get_last_restructure(self.against_loan)
		if restructure and getdate(self.value_date) <= getdate(restructure.restructure_date):
			frappe.throw(
				_(
					"Cannot cancel a payment dated on or before {0}, the date of Normal Restructure {1}. Cancel the Loan Restructure first."
				).format(frappe.bold(getdate(restructure.restructure_date)), frappe.bold(restructure.name))
			)

	def on_cancel(self):
		from lending.loan_management.doctype.loan_demand.loan_demand import reverse_demands
		from lending.loan_management.doctype.loan_npa_log.loan_npa_log import delink_npa_logs
		from lending.loan_management.doctype.process_loan_classification.process_loan_classification import (
			create_process_loan_classification,
		)
		from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
			process_daily_loan_demands,
		)
		from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
			process_loan_interest_accrual_for_loans,
		)

		self.flags.ignore_links = True

		if self.repayment_type == "Full Settlement":
			if frappe.flags.in_test:
				self.cancel_linked_repayments_and_write_off()
			else:
				frappe.enqueue(self.cancel_linked_repayments_and_write_off, enqueue_after_commit=True)

		self.mark_as_unpaid()
		self.update_demands(cancel=1)
		# paid demands this entry booked on submit are not in repayment_details
		reverse_demands(self.against_loan, self.value_date, loan_repayment=self.name)
		self.update_security_deposit_amount(cancel=1)

		frappe.db.set_value("Loan", self.against_loan, "days_past_due", self.days_past_due)

		if self.repayment_type in ("Advance Payment", "Pre Payment"):
			self.cancel_loan_restructure()

		update_loan_securities_values(
			self.against_loan,
			self.principal_amount_paid,
			self.doctype,
			on_trigger_doc_cancel=1,
		)

		self.ignore_linked_doctypes = [
			"GL Entry",
			"Payment Ledger Entry",
			"Process Loan Classification",
			"Sales Invoice",
			"Loan Repayment Schedule",
			"Loan Repayment Repost",
			"Loan Adjustment",
		]
		self.make_gl_entries(cancel=1)
		self.post_suspense_entries(cancel=1)

		if not self.is_write_off_waiver:
			self.enqueue_installment_count_update()

		self.check_future_entries(cancel=1)

		if self.flags.from_bulk_payment:
			return

		if self.is_backdated:
			if frappe.flags.in_test:
				self.create_repost()
			else:
				frappe.enqueue(
					self.create_repost,
					enqueue_after_commit=True,
				)
			return
		else:
			# No need to do this in case of backdated prepayment as will be handled in repost
			LoanInterestAccrual = DocType("Loan Interest Accrual")

			max_demand_date = (
				frappe.qb.from_(LoanInterestAccrual)
				.select(fn.Max(LoanInterestAccrual.posting_date))
				.where(LoanInterestAccrual.loan == self.against_loan)
			).run()[0][0]

			if max_demand_date and getdate(max_demand_date) > getdate(self.value_date):
				delink_npa_logs(self.against_loan, self.value_date)

				frappe.enqueue(
					process_loan_interest_accrual_for_loans,
					posting_date=max_demand_date,
					loan=self.against_loan,
					loan_product=self.loan_product,
					loan_disbursement=self.loan_disbursement,
					enqueue_after_commit=True,
				)

				frappe.enqueue(
					process_daily_loan_demands,
					posting_date=max_demand_date,
					loan=self.against_loan,
					enqueue_after_commit=True,
				)

				frappe.enqueue(
					create_process_loan_classification,
					posting_date=max_demand_date,
					loan_product=self.loan_product,
					loan=self.against_loan,
					loan_disbursement=self.loan_disbursement,
					is_backdated=1,
					enqueue_after_commit=True,
				)

	def cancel_loan_restructure(self):
		loan_restructure = frappe.db.get_value(
			"Loan Restructure", {"loan_repayment": self.name, "docstatus": 1}
		)
		if loan_restructure:
			restructure = frappe.get_doc("Loan Restructure", {"loan_repayment": self.name})
			restructure.flags.ignore_links = True
			restructure.cancel()

	def set_missing_values(self, amounts):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		if not self.cost_center:
			self.cost_center = erpnext.get_default_cost_center(self.company)

		self.interest_payable = flt(amounts["interest_amount"], precision)
		self.penalty_amount = flt(amounts["penalty_amount"], precision)
		self.pending_principal_amount = flt(amounts["pending_principal_amount"], precision)
		self.payable_principal_amount = flt(amounts["payable_principal_amount"], precision)
		self.payable_amount = flt(amounts["payable_amount"], precision)
		self.total_charges_payable = flt(amounts["total_charges_payable"], precision)

		shortfall_amount = flt(
			frappe.db.get_value(
				"Loan Security Shortfall",
				{"loan": self.against_loan, "status": "Pending"},
				"shortfall_amount",
			)
		)

		if shortfall_amount:
			self.shortfall_amount = shortfall_amount

		if amounts.get("due_date"):
			self.due_date = amounts.get("due_date")

		if hasattr(self, "repay_from_salary") and hasattr(self, "payroll_payable_account"):
			if self.repay_from_salary and not self.payroll_payable_account:
				frappe.throw(_("Please set Payroll Payable Account in Loan Repayment"))
			elif not self.repay_from_salary and self.payroll_payable_account:
				self.repay_from_salary = 1

			if self.repay_from_salary and self.is_new():
				self.process_payroll_accounting_entry_based_on_employee = frappe.db.get_single_value(
					"Payroll Settings", "process_payroll_accounting_entry_based_on_employee"
				)

		if self.repayment_type in ("Full Settlement", "Write Off Settlement", "Charges Waiver"):
			self.total_charges_payable = amounts.get("total_charges_payable")

	def validate_disbursement_link(self):
		if (
			self.repayment_schedule_type == "Line of Credit"
			and not self.loan_disbursement
			and not self.is_write_off_waiver
		):
			frappe.throw(_("Please select Loan Disbursement for Line of Credit repayment"))

		if self.loan_disbursement:
			disbursements = frappe.get_all(
				"Loan Disbursement",
				{"against_loan": self.against_loan, "docstatus": 1},
				pluck="name",
			)
			if self.loan_disbursement not in disbursements:
				frappe.throw(_("Invalid Loan Disbursement linked for payment"))

	def validate_value_date_after_migrated_penalty(self):
		from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
			validate_date_after_migrated_penalty,
		)

		validate_date_after_migrated_penalty(self.against_loan, self.value_date, self.loan_disbursement)

	def validate_value_date_after_restructure(self):
		from lending.loan_management.doctype.loan_repayment_repost.loan_repayment_repost import (
			get_last_restructure,
		)

		if self.loan_restructure:
			return

		restructure = get_last_restructure(self.against_loan)
		if not restructure:
			return

		value_date = getdate(self.value_date)
		restructure_date = getdate(restructure.restructure_date)
		# A backdated payment starts a repost, and a repost cannot start on or before the restructure date.
		if value_date < restructure_date or (
			value_date == restructure_date
			and frappe.db.exists(
				"Loan Repayment",
				{"against_loan": self.against_loan, "docstatus": 1, "value_date": (">", self.value_date)},
			)
		):
			frappe.throw(
				_("Value Date must be after {0}, the date of Normal Restructure {1}.").format(
					frappe.bold(restructure_date), frappe.bold(restructure.name)
				)
			)

	def check_future_entries(self, cancel=0):
		if self.is_write_off_waiver:
			return

		filters = {
			"value_date": (">", self.value_date),
			"docstatus": 1,
			"against_loan": self.against_loan,
		}

		if cancel:
			filters["value_date"] = (">=", self.value_date)

		if self.loan_disbursement and self.repayment_schedule_type == "Line of Credit":
			filters["loan_disbursement"] = self.loan_disbursement

		future_repayment_date = frappe.db.get_value(
			"Loan Repayment",
			filters,
			"value_date",
		)

		if future_repayment_date:
			self.is_backdated = True
		else:
			self.is_backdated = False

		self.db_set("is_backdated", self.is_backdated)

	def validate_security_deposit_amount(self, amounts):
		if self.repayment_type == "Security Deposit Adjustment":
			precision = cint(frappe.db.get_default("currency_precision")) or 2

			available_deposit = frappe.db.get_value(
				"Loan Security Deposit",
				{"loan": self.against_loan, "docstatus": 1},
				"available_amount",
				for_update=True,
			)

			if flt(self.amount_paid, precision) > flt(available_deposit, precision):
				frappe.throw(
					_("Amount paid ({0}) cannot be greater than available security deposit ({1})").format(
						flt(self.amount_paid, precision), flt(available_deposit, precision)
					)
				)

			total_payable_amount = flt(
				flt(self.payable_amount, precision) + flt(amounts.get("unbooked_interest", 0), precision),
				precision,
			)

			if flt(self.amount_paid, precision) > total_payable_amount and not self.loan_adjustment:
				# amounts was built with for_update=True, under which unaccrued_interest
				# (interest projected after the latest accrual) is always 0. Fetch it
				# separately, only when needed, and write it back into amounts so
				# allocate_amounts() also books this portion as interest, not principal.
				amounts["unaccrued_interest"] = flt(
					calculate_amounts(
						self.against_loan, self.value_date, payment_type=self.repayment_type
					).get("unaccrued_interest", 0),
					precision,
				)
				total_payable_amount = flt(total_payable_amount + amounts["unaccrued_interest"], precision)

			if flt(self.amount_paid, precision) > total_payable_amount and not self.loan_adjustment:
				frappe.throw(
					_(
						"The amount paid ({0}) cannot be greater than the payable amount ({1}) for"
						" Security Deposit Adjustment repayments."
					).format(flt(self.amount_paid, precision), total_payable_amount)
				)

	def validate_repayment_type(self):
		loan_status = frappe.db.get_value("Loan", self.against_loan, "status")

		if loan_status == "Closed" and self.repayment_type not in [
			"Charges Waiver",
			"Penalty Waiver",
			"Interest Waiver",
			"Principal Adjustment",
		]:
			frappe.throw(_("Repayment cannot be made for closed loan"))

		if (
			self.repayment_type
			in (
				"Principal Capitalization",
				"Interest Capitalization",
				"Penalty Capitalization",
				"Charges Capitalization",
			)
			and not self.loan_restructure
		):
			frappe.throw(_("{0} can only be done through Loan Restructure").format(_(self.repayment_type)))

		if self.repayment_type == "Full Settlement":
			filters = {
				"against_loan": self.against_loan,
				"docstatus": 1,
			}

			if self.repayment_schedule_type == "Line of Credit" and self.loan_disbursement:
				filters["loan_disbursement"] = self.loan_disbursement

			last_repayment = frappe.db.get_value(
				"Loan Repayment",
				filters,
				["name", "value_date"],
				as_dict=True,
				order_by="value_date desc",
			)

			if last_repayment and get_datetime(self.value_date) < get_datetime(last_repayment.value_date):
				frappe.throw(
					_(
						"Full Settlement cannot be backdated. The value date {0} cannot be earlier than the last repayment value date {1} ({2})."
					).format(get_datetime(self.value_date), get_datetime(last_repayment.value_date), last_repayment.name)
				)

		elif self.repayment_type not in ("Interest Waiver", "Penalty Waiver", "Charges Waiver"):
			filters = {
				"against_loan": self.against_loan,
				"repayment_type": "Full Settlement",
				"docstatus": 1,
				"value_date": ("<=", get_datetime(self.value_date)),
			}

			if self.repayment_schedule_type == "Line of Credit" and self.loan_disbursement:
				filters["loan_disbursement"] = self.loan_disbursement

			existing_full_settlement = frappe.db.get_value(
				"Loan Repayment",
				filters,
				"name",
			)

			if existing_full_settlement:
				frappe.throw(
					_(
						"Loan {0}: Cannot post {1} after Full Settlement. Only Interest, Penalty, or Charges Waiver can be posted after a Full Settlement."
					).format(self.against_loan, self.repayment_type)
				)

		if loan_status == "Written Off":
			if (
				self.repayment_type not in ("Write Off Recovery", "Write Off Settlement")
				and not self.is_write_off_waiver
			):
				frappe.throw(_("Repayment type can only be Write Off Recovery or Write Off Settlement"))
		elif loan_status != "Settled":
			if self.repayment_type in ("Write Off Recovery", "Write Off Settlement"):
				frappe.throw(_("Incorrect repayment type, please write off the loan first"))

	def validate_amount(self, amounts):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		if not self.amount_paid:
			frappe.throw(_("Amount paid cannot be zero"))

		if self.repayment_type == "Normal Repayment":
			validate_repayment = frappe.get_cached_value(
				"Loan Product", self.loan_product, "validate_normal_repayment"
			)
			if validate_repayment and flt(self.amount_paid, precision) > flt(
				amounts.get("payable_amount"), precision
			):
				frappe.throw(_("Amount paid cannot be greater than payable amount"))

		if self.repayment_type == "Loan Closure":
			auto_write_off_amount = frappe.get_cached_value(
				"Loan Product", self.loan_product, "write_off_amount"
			)

			if flt(self.amount_paid) < (flt(amounts.get("payable_amount")) - flt(auto_write_off_amount)):
				frappe.throw(_("Amount paid cannot be less than payable amount for loan closure"))

		if self.repayment_type in ("Interest Waiver", "Penalty Waiver", "Charges Waiver"):
			payable_amount = self.get_waiver_amount(amounts)

			if flt(self.amount_paid, precision) > flt(payable_amount, precision):
				frappe.throw(
					_("Waived {0} amount {1} cannot be greater than overdue amount {2}").format(
						{
							"Interest Waiver": "interest",
							"Penalty Waiver": "penalty",
							"Charges Waiver": "charges",
						}.get(self.repayment_type),
						flt(self.amount_paid, precision),
						flt(payable_amount, precision),
					)
				)

	def validate_open_disbursement(self):
		loan_disbursement_status = frappe.get_value(
			"Loan Disbursement", self.loan_disbursement, "status"
		)
		if loan_disbursement_status == "Closed":
			frappe.throw(_("The Loan Disbursement {0} has been closed.").format(self.loan_disbursement))

	def get_waiver_amount(self, amounts):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		if self.repayment_type == "Interest Waiver":
			return flt(
				amounts.get("interest_amount", 0)
				+ amounts.get("unaccrued_interest", 0)
				+ amounts.get("unbooked_interest", 0),
				precision,
			)
		elif self.repayment_type == "Penalty Waiver":
			return flt(amounts.get("penalty_amount", 0) + amounts.get("unbooked_penalty", 0), precision)
		elif self.repayment_type == "Charges Waiver":
			return flt(amounts.get("payable_amount", 0), precision)

	def accrue_interest_till_closure(self):
		from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
			calculate_accrual_amount_for_loans,
		)

		calculate_accrual_amount_for_loans(
			frappe.get_doc("Loan", self.against_loan),
			posting_date=self.value_date,
			accrual_type="Regular",
			loan_disbursement=self.loan_disbursement,
			accrue_till_posting_date=True,
		)

	def book_interest_accrued_not_demanded(self):
		from lending.loan_management.doctype.loan_demand.loan_demand import create_loan_demand

		precision = cint(frappe.db.get_default("currency_precision")) or 2

		if flt(self.unbooked_interest_paid, precision) > 0:
			create_loan_demand(
				self.against_loan,
				self.value_date,
				"EMI" if self.is_term_loan else "Normal",
				"Interest",
				flt(self.unbooked_interest_paid, precision),
				paid_amount=self.unbooked_interest_paid,
				loan_disbursement=self.loan_disbursement,
				loan_repayment=self.name,
			)

		if flt(self.unbooked_penalty_paid, precision) > 0:
			create_loan_demand(
				self.against_loan,
				self.value_date,
				"Penalty",
				"Penalty",
				flt(self.unbooked_penalty_paid, precision),
				paid_amount=self.unbooked_penalty_paid,
				loan_disbursement=self.loan_disbursement,
				loan_repayment=self.name,
			)

	def update_paid_amounts(self):
		loan = frappe.qb.DocType("Loan")

		if self.loan_disbursement:
			loan_disbursement = frappe.qb.DocType("Loan Disbursement")
			frappe.qb.update(loan_disbursement).set(
				loan_disbursement.principal_amount_paid,
				loan_disbursement.principal_amount_paid + self.principal_amount_paid,
			).where(loan_disbursement.name == self.loan_disbursement).run()

		query = (
			frappe.qb.update(loan)
			.set(loan.total_amount_paid, loan.total_amount_paid + self.amount_paid)
			.set(loan.total_principal_paid, loan.total_principal_paid + self.principal_amount_paid)
			.where(loan.name == self.against_loan)
		)

		if flt(self.excess_amount) > 0:
			query = query.set(loan.excess_amount_paid, loan.excess_amount_paid + self.excess_amount)

		if self.is_imported:
			if self.repayment_type == "Write Off Settlement":
				if self.repayment_schedule_type != "Line of Credit":
					query = query.set(loan.status, "Closed")
					query = query.set(loan.closure_date, self.value_date)

			elif self.repayment_type == "Full Settlement":
				if self.repayment_schedule_type != "Line of Credit":
					query = query.set(loan.status, "Settled")
					query = query.set(loan.settlement_date, self.value_date)

			query.run()
			return

		if self.repayment_type == "Write Off Settlement":
			auto_write_off_amount = flt(
				frappe.get_cached_value("Loan Product", self.loan_product, "write_off_amount")
			)
			if self.amount_paid >= self.payable_amount - auto_write_off_amount and self.flags.auto_close:
				if self.repayment_schedule_type != "Line of Credit":
					query = query.set(loan.status, "Closed")
					query = query.set(loan.closure_date, self.value_date)
				self.update_repayment_schedule_status()
			else:
				if self.repayment_schedule_type != "Line of Credit":
					query = query.set(loan.status, "Active")
					query = query.set(loan.status, "Settled")
					query = query.set(loan.settlement_date, self.value_date)
				self.update_repayment_schedule_status()

		elif (
			self.flags.auto_close
			and self.repayment_type
			in (
				"Normal Repayment",
				"Pre Payment",
				"Advance Payment",
				"Security Deposit Adjustment",
				"Loan Closure",
				"Principal Adjustment",
				"Penalty Waiver",
				"Interest Waiver",
				"Charges Waiver",
			)
			and not self.is_write_off_waiver
		):
			if self.repayment_schedule_type != "Line of Credit" and not self.has_unpaid_demands():
				query = query.set(loan.status, "Closed")
				query = query.set(loan.closure_date, self.value_date)

			if not (self.flags.from_repost):
				self.reverse_future_accruals_and_demands(on_settlement_or_closure=True)
				if self.repayment_type == "Loan Closure" and self.is_term_loan:
					self.accrue_interest_till_closure()

		elif self.repayment_type == "Full Settlement":
			if self.repayment_schedule_type != "Line of Credit":
				query = query.set(loan.status, "Settled")
				query = query.set(loan.settlement_date, self.value_date)

			if not (self.flags.from_repost):
				self.reverse_future_accruals_and_demands(on_settlement_or_closure=True)

		if (
			self.pending_principal_amount > 0
			and self.principal_amount_paid >= self.pending_principal_amount
		):
			self.update_repayment_schedule_status()

		query = self.update_limits(query, loan)
		query.run()

	def has_unpaid_demands(self):
		# Advance Payment pays only EMI demands, so penalty and charges can still be unpaid
		if self.repayment_type != "Advance Payment":
			return False

		precision = cint(frappe.db.get_default("currency_precision")) or 2
		auto_write_off_amount = frappe.get_cached_value(
			"Loan Product", self.loan_product, "write_off_amount"
		)
		outstanding_amount = sum(
			d.outstanding_amount
			for d in get_unpaid_demands(self.against_loan, self.value_date)
			if d.demand_type != "EMI"
		)

		return flt(outstanding_amount, precision) > flt(auto_write_off_amount, precision)

	def enqueue_installment_count_update(self):
		if frappe.flags.in_test:
			update_installment_counts(self.against_loan, loan_disbursement=self.loan_disbursement)
		else:
			frappe.enqueue(
				update_installment_counts,
				against_loan=self.against_loan,
				loan_disbursement=self.loan_disbursement,
				enqueue_after_commit=True,
			)

	def enqueue_shortfall_status_update(self):
		if frappe.flags.in_test:
			update_shortfall_status(self.against_loan, self.principal_amount_paid)
		else:
			frappe.enqueue(
				update_shortfall_status,
				loan=self.against_loan,
				security_value=self.principal_amount_paid,
				enqueue_after_commit=True,
			)

	def handle_auto_demand_write_off(self):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		overdue_principal_paid = sum(
			d.paid_amount for d in self.get("repayment_details") if d.demand_subtype == "Principal"
		)
		if (
			self.flags.auto_close
			and overdue_principal_paid > 0
			and overdue_principal_paid < self.payable_principal_amount
			and self.principal_amount_paid - overdue_principal_paid > 0
		):
			# Get last principal demand
			principal_demands = [
				d for d in self.get("repayment_details") if d.demand_subtype == "Principal"
			]
			last_demand = principal_demands[-1] if principal_demands else []
			if last_demand:
				written_off_amount = flt(self.principal_amount_paid - overdue_principal_paid, precision)
				last_demand.paid_amount = last_demand.paid_amount + written_off_amount
				frappe.db.set_value(
					"Loan Repayment Detail",
					last_demand.name,
					"paid_amount",
					last_demand.paid_amount + written_off_amount,
				)

	def post_write_off_settlements(self):
		from lending.loan_management.doctype.loan_demand.loan_demand import create_loan_demand
		from lending.loan_management.doctype.loan_restructure.loan_restructure import (
			create_loan_repayment,
		)

		precision = cint(frappe.db.get_default("currency_precision")) or 2

		last_demand_date = get_last_demand_date(
			self.against_loan, self.value_date, loan_disbursement=self.loan_disbursement
		)

		unbooked_interest = get_unbooked_interest(
			self.against_loan,
			self.value_date,
			loan_disbursement=self.loan_disbursement,
			last_demand_date=last_demand_date,
		)

		unpaid_unbooked_interest = 0

		if flt(unbooked_interest - self.unbooked_interest_paid, precision) > 0:
			unpaid_unbooked_interest = flt(unbooked_interest - self.unbooked_interest_paid, precision)
			create_loan_demand(
				self.against_loan,
				self.value_date,
				"EMI" if self.is_term_loan else "Normal",
				"Interest",
				flt(unpaid_unbooked_interest, precision),
				loan_repayment=self.name,
			)

		if flt(self.interest_payable - self.total_interest_paid, precision) > 0:
			interest_amount = flt(self.interest_payable - self.total_interest_paid, precision)
			create_loan_repayment(
				self.against_loan,
				self.value_date,
				"Interest Waiver",
				interest_amount,
				is_write_off_waiver=1,
				loan_disbursement=self.loan_disbursement,
			)

		if flt(self.penalty_amount - self.total_penalty_paid, precision) > 0:
			penalty_amount = flt(self.penalty_amount - self.total_penalty_paid, precision)
			create_loan_repayment(
				self.against_loan,
				self.value_date,
				"Penalty Waiver",
				penalty_amount,
				is_write_off_waiver=1,
				loan_disbursement=self.loan_disbursement,
			)

		if flt(self.total_charges_payable - self.total_charges_paid, precision) > 0:
			charges_amount = flt(self.total_charges_payable - self.total_charges_paid, precision)
			create_loan_repayment(
				self.against_loan,
				self.value_date,
				"Charges Waiver",
				charges_amount,
				is_write_off_waiver=1,
				loan_disbursement=self.loan_disbursement,
			)

		if (
			flt(self.payable_principal_amount - self.principal_amount_paid, precision) > 0
			and self.repayment_type == "Full Settlement"
		):
			principal_amount = flt(self.payable_principal_amount - self.principal_amount_paid, precision)
			loan_write_off = frappe.new_doc("Loan Write Off")
			loan_write_off.loan = self.against_loan
			loan_write_off.posting_date = self.posting_date
			loan_write_off.value_date = self.value_date
			loan_write_off.write_off_amount = principal_amount
			loan_write_off.loan_disbursement = self.loan_disbursement
			loan_write_off.is_settlement_write_off = 1
			loan_write_off.save()
			loan_write_off.submit()

	def update_repayment_schedule_status(self, cancel=0):
		if cancel:
			status = "Active"
			current_status = "Closed"
		else:
			status = "Closed"
			current_status = "Active"

		filters = {"loan": self.against_loan, "docstatus": 1, "status": current_status}

		# For LoC loans
		if self.loan_disbursement:
			filters["loan_disbursement"] = self.loan_disbursement
			if cancel:
				frappe.db.set_value("Loan Disbursement", self.loan_disbursement, "status", "Submitted")
			if status == "Closed":
				frappe.db.set_value("Loan Disbursement", self.loan_disbursement, "status", status)

		repayment_schedule = frappe.get_value("Loan Repayment Schedule", filters, "name")
		if repayment_schedule:
			frappe.db.set_value("Loan Repayment Schedule", repayment_schedule, "status", status)

	def auto_close_loan(self):
		self.flags.auto_close = False

		precision = cint(frappe.db.get_default("currency_precision")) or 2

		auto_write_off_amount, excess_amount_limit = frappe.get_cached_value(
			"Loan Product",
			self.loan_product,
			["write_off_amount", "excess_amount_acceptance_limit"],
		)

		shortfall_amount = flt(self.pending_principal_amount, precision) - flt(
			self.principal_amount_paid, precision
		)

		LoanDemand = DocType("Loan Demand")

		if self.repayment_type in ("Interest Waiver", "Penalty Waiver", "Charges Waiver"):
			total_payable = (
				frappe.qb.from_(LoanDemand)
				.select(fn.Sum(LoanDemand.outstanding_amount))
				.where(
					(LoanDemand.loan == self.against_loan)
					& (LoanDemand.docstatus == 1)
					& (LoanDemand.outstanding_amount > 0)
					& (LoanDemand.demand_date <= self.value_date)
				)
			).run()[0][0] or 0
		else:
			total_payable = self.payable_amount

		if self.excess_amount > 0 and self.repayment_schedule_type == "Line of Credit":
			self.flags.auto_close = True

		shortfall_amount += flt(
			flt(self.total_charges_payable) - flt(self.total_charges_paid), precision
		)

		if (
			auto_write_off_amount
			and shortfall_amount > 0
			and shortfall_amount <= auto_write_off_amount
			and flt(total_payable - self.amount_paid, precision) <= flt(shortfall_amount, precision)
		):
			self.flags.auto_close = True

		excess_amount = flt(self.principal_amount_paid, precision) - flt(
			self.pending_principal_amount, precision
		)
		if excess_amount > 0 and excess_amount <= excess_amount_limit:
			self.flags.auto_close = True

		if (
			flt(self.principal_amount_paid, precision) >= flt(self.pending_principal_amount, precision)
			and not flt(shortfall_amount)
			and flt(self.excess_amount) <= flt(excess_amount_limit)
			and flt(total_payable - self.amount_paid, precision) <= flt(auto_write_off_amount, precision)
		):
			self.flags.auto_close = True

		return self.flags.auto_close

	def get_auto_waiver_type(self, amounts):
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		waiver_type = None

		if flt(amounts.get("interest_amount", 0), precision) > 0:
			waiver_type = "Interest Waiver"
		if flt(amounts.get("penalty_amount", 0), precision) > 0:
			waiver_type = "Penalty Waiver"
		if flt(amounts.get("total_charges_payable", 0), precision) > 0:
			waiver_type = "Charges Waiver"
		if flt(amounts.get("pending_principal_amount", 0), precision) > 0:
			waiver_type = "Principal Adjustment"

		return waiver_type

	def create_auto_waiver(self):
		if self.flags.auto_close:
			amounts = calculate_amounts(
				against_loan=self.against_loan,
				posting_date=self.value_date,
				loan_disbursement=self.loan_disbursement,
				payment_type=self.repayment_type,
				for_update=True,
			)

			waiver_type = self.get_auto_waiver_type(amounts)

			if not waiver_type:
				return

			precision = cint(frappe.db.get_default("currency_precision")) or 2

			key_map = {
				"Interest Waiver": "interest_amount",
				"Penalty Waiver": "penalty_amount",
				"Charges Waiver": "total_charges_payable",
				"Principal Adjustment": "pending_principal_amount",
			}
			amount_key = key_map.get(waiver_type)
			waiver_amount = flt(amounts.get(amount_key, 0), precision)

			if waiver_amount <= 0:
				return

			from lending.loan_management.doctype.loan_restructure.loan_restructure import (
				create_loan_repayment,
			)

			create_loan_repayment(
				self.against_loan, self.posting_date, waiver_type, waiver_amount, is_write_off_waiver=1
			)

	def mark_as_unpaid(self):
		if self.repayment_type in (
			"Normal Repayment",
			"Pre Payment",
			"Advance Payment",
			"Loan Closure",
			"Full Settlement",
			"Write Off Settlement",
			"Partial Settlement",
			"Write Off Recovery",
			"Principal Adjustment",
			"Security Deposit Adjustment",
			"Interest Waiver",
			"Penalty Waiver",
			"Charge Payment",
		):
			loan = frappe.qb.DocType("Loan")

			repayment_schedule_type = frappe.db.get_value(
				"Loan", self.against_loan, "repayment_schedule_type"
			)

			schedule_filters = {"loan": self.against_loan, "docstatus": 1, "status": "Closed"}
			if self.loan_disbursement:
				schedule_filters["loan_disbursement"] = self.loan_disbursement

			is_closed = frappe.db.exists("Loan Repayment Schedule", schedule_filters)

			if self.loan_disbursement:
				loan_disbursement = frappe.qb.DocType("Loan Disbursement")
				frappe.qb.update(loan_disbursement).set(
					loan_disbursement.principal_amount_paid,
					loan_disbursement.principal_amount_paid - self.principal_amount_paid,
				).where(loan_disbursement.name == self.loan_disbursement).run()

			query = (
				frappe.qb.update(loan)
				.set(loan.total_amount_paid, loan.total_amount_paid - self.amount_paid)
				.set(
					loan.total_principal_paid,
					loan.total_principal_paid - self.principal_amount_paid,
				)
				.where(loan.name == self.against_loan)
			)

			if self.repayment_type in ("Write Off Settlement", "Write Off Recovery"):
				query = query.set(loan.status, "Written Off")
				query = query.set(loan.closure_date, None)
				self.update_repayment_schedule_status(cancel=1)
				self.reverse_future_accruals_and_demands(loan_repayment=self.name)
			elif self.repayment_type == "Full Settlement":
				query = query.set(loan.status, "Disbursed")
				query = query.set(loan.closure_date, None)
				self.update_repayment_schedule_status(cancel=1)
				self.reverse_future_accruals_and_demands(loan_repayment=self.name)
			elif is_closed:
				query = query.set(loan.closure_date, None)
				if repayment_schedule_type == "Line of Credit":
					query = query.set(loan.status, "Active")
				else:
					query = query.set(loan.status, "Disbursed")
					if flt(self.principal_amount_paid) > 0:
						self.update_repayment_schedule_status(cancel=1)

				self.reverse_future_accruals_and_demands(loan_repayment=self.name)

			if self.repayment_schedule_type == "Line of Credit" and self.loan_disbursement:
				self.update_repayment_schedule_status(cancel=1)

			if flt(self.excess_amount) > 0:
				query = query.set(loan.excess_amount_paid, loan.excess_amount_paid - self.excess_amount)

			if (
				self.pending_principal_amount > 0
				and self.principal_amount_paid >= self.pending_principal_amount
			):
				self.update_repayment_schedule_status(cancel=1)

			query = self.update_limits(query, loan, cancel=1)
			query.run()

	def update_demands(self, cancel=0):
		from lending.loan_management.doctype.loan_demand.loan_demand import get_batches

		if self.repayment_type in ("Interest Waiver", "Penalty Waiver", "Charges Waiver"):
			paid_amount_field = "waived_amount"
		else:
			paid_amount_field = "paid_amount"

		paid_amount_by_demand = defaultdict(float)
		partner_share_by_demand = defaultdict(float)
		for payment in self.repayment_details:
			if not payment.loan_demand:
				continue

			paid_amount = flt(payment.paid_amount)
			partner_share = flt(payment.partner_share)
			if cancel:
				paid_amount = -1 * paid_amount
				partner_share = -1 * partner_share

			paid_amount_by_demand[payment.loan_demand] += paid_amount
			partner_share_by_demand[payment.loan_demand] += partner_share

		# a waiver can touch thousands of demands, so update them in batches instead of one query per row
		loan_demand = frappe.qb.DocType("Loan Demand")
		for demand_batch in get_batches(list(paid_amount_by_demand), 500):
			paid_amount_case = Case()
			partner_share_case = Case()
			for demand_name in demand_batch:
				paid_amount_case = paid_amount_case.when(
					loan_demand.name == demand_name, flt(paid_amount_by_demand[demand_name], 9)
				)
				partner_share_case = partner_share_case.when(
					loan_demand.name == demand_name, flt(partner_share_by_demand[demand_name], 9)
				)

			frappe.qb.update(loan_demand).set(
				loan_demand[paid_amount_field], loan_demand[paid_amount_field] + paid_amount_case
			).set(
				loan_demand.outstanding_amount, loan_demand.outstanding_amount - paid_amount_case
			).set(
				loan_demand.partner_share_allocated,
				loan_demand.partner_share_allocated + partner_share_case,
			).where(
				loan_demand.name.isin(demand_batch)
			).run()

	def update_limits(self, query, loan, cancel=0):
		principal_amount_paid = self.principal_amount_paid
		if cancel:
			principal_amount_paid = -1 * flt(self.principal_amount_paid)

		if self.repayment_schedule_type == "Line of Credit":
			query = (
				query.set(
					loan.available_limit_amount,
					loan.available_limit_amount + principal_amount_paid,
				)
				.set(loan.utilized_limit_amount, loan.utilized_limit_amount - principal_amount_paid)
				.where(loan.name == self.against_loan)
			)

		return query

	def update_security_deposit_amount(self, cancel=0):
		if self.repayment_type == "Security Deposit Adjustment":
			loan_security_deposit = frappe.qb.DocType("Loan Security Deposit")
			if cancel:
				amount = -1 * flt(self.amount_paid)
			else:
				amount = flt(self.amount_paid)

			frappe.qb.update(loan_security_deposit).set(
				loan_security_deposit.available_amount,
				loan_security_deposit.available_amount - amount,
			).set(
				loan_security_deposit.allocated_amount,
				loan_security_deposit.allocated_amount + amount,
			).where(
				loan_security_deposit.loan == self.against_loan
			).run()

	def allocate_amounts(self, amounts, on_submit=False):
		precision = cint(frappe.db.get_default("currency_precision")) or 2
		loan_status = frappe.db.get_value("Loan", self.against_loan, "status")

		if not on_submit:
			self.set("repayment_details", [])
		else:
			self.hard_clear_table()

		self.init_amounts()

		amounts = self.update_amounts_for_write_off_recovery(loan_status, amounts)
		amount_paid = self.amount_paid

		if self.repayment_type == "Charge Payment" or (self.repayment_type in ("Charges Waiver", "Charges Capitalization") and self.loan_restructure):
			amount_paid = self.allocate_charges(amount_paid, amounts.get("unpaid_demands"))
		else:
			amount_paid = self.allocate_amount_against_demands(loan_status, amounts, amount_paid)

		if flt(amount_paid, precision) > 0:
			pending_interest = flt(amounts.get("unaccrued_interest")) + flt(
				amounts.get("unbooked_interest")
			)

			if self.repayment_type not in ["Charges Waiver", "Penalty Waiver", "Penalty Capitalization"]:
				if pending_interest > 0:
					if pending_interest > amount_paid:
						self.total_interest_paid += amount_paid
						self.unbooked_interest_paid += amount_paid
						amount_paid = 0
					else:
						self.total_interest_paid += pending_interest
						self.unbooked_interest_paid += pending_interest
						amount_paid -= pending_interest

			unbooked_penalty = flt(amounts.get("unbooked_penalty"))
			if unbooked_penalty > 0 and self.repayment_type not in ("Interest Waiver", "Interest Carry Forward"):
				if unbooked_penalty > amount_paid:
					self.total_penalty_paid += amount_paid
					self.unbooked_penalty_paid += amount_paid
					amount_paid = 0
				else:
					self.total_penalty_paid += unbooked_penalty
					self.unbooked_penalty_paid += unbooked_penalty
					amount_paid -= unbooked_penalty

			if (
				flt(self.total_charges_payable) > 0
				and amount_paid > 0
				and self.repayment_type in ("Write Off Recovery", "Write Off Settlement")
			):
				if flt(self.total_charges_payable) > amount_paid:
					self.total_charges_paid += amount_paid
					amount_paid = 0
				else:
					self.total_charges_paid += self.total_charges_payable
					amount_paid -= self.total_charges_payable

			if self.repayment_type not in (
				"Interest Waiver", "Penalty Waiver", "Charges Waiver",
				"Penalty Capitalization", "Interest Capitalization", "Charges Capitalization",
				"Interest Carry Forward"
			) and not (
				# Partial Settlement doesn't auto-waive leftover interest/penalty like
				# Full Settlement/Write Off flows do, so any amount that couldn't be
				# matched to a real demand shouldn't be booked as principal paid
				# unless the full payable amount was actually covered.
				self.repayment_type == "Partial Settlement"
				and flt(self.amount_paid, precision) < flt(self.payable_amount, precision)
			):
				self.principal_amount_paid += flt(amount_paid, precision)
			elif self.repayment_type in ("Penalty Waiver", "Penalty Capitalization"):
				self.total_penalty_paid += amount_paid
				amount_paid = 0
			elif self.repayment_type in ("Interest Waiver", "Interest Capitalization", "Interest Carry Forward"):
				self.total_interest_paid += amount_paid
				amount_paid = 0

			# Rounding off amounts to avoid floating point issues
			self.total_interest_paid = flt(self.total_interest_paid, precision)
			self.principal_amount_paid = flt(self.principal_amount_paid, precision)

		self.handle_final_closure_payments(amounts)

	def hard_clear_table(self):
		records_to_delete = [d.name for d in self.get("repayment_details")]
		lr_detail = frappe.qb.DocType("Loan Repayment Detail")
		if records_to_delete:
			frappe.qb.from_(lr_detail).delete().where(lr_detail.name.isin(records_to_delete)).run()
			self.load_from_db()

	def init_amounts(self):
		self.principal_amount_paid = 0
		self.total_penalty_paid = 0
		self.total_interest_paid = 0
		self.total_charges_paid = 0
		self.unbooked_interest_paid = 0
		self.unbooked_penalty_paid = 0
		self.total_partner_principal_share = 0
		self.total_partner_interest_share = 0
		self.excess_amount = 0

	def update_amounts_for_write_off_recovery(self, loan_status, amounts):
		from lending.loan_management.doctype.loan_write_off.loan_write_off import (
			get_accrued_interest_for_write_off_recovery,
			get_write_off_recovery_details,
			get_write_off_waivers,
		)

		settlement_date = None
		if self.repayment_type in ("Write Off Recovery", "Write Off Settlement") or (
			loan_status == "Settled"
			and self.repayment_type not in ("Interest Waiver", "Penalty Waiver", "Charges Waiver")
		):
			if not self.total_charges_payable:
				self.total_charges_payable = 0

			if loan_status == "Settled":
				settlement_date = frappe.db.get_value("Loan", self.against_loan, "settlement_date")

			waiver_details = get_write_off_waivers(self.against_loan, self.value_date)
			recovery_details = get_write_off_recovery_details(
				self.against_loan, self.value_date, settlement_date=settlement_date
			)
			pending_interest = flt(waiver_details.get("Interest Waiver")) - flt(
				recovery_details.get("total_interest")
			)
			pending_penalty = flt(waiver_details.get("Penalty Waiver")) - flt(
				recovery_details.get("total_penalty")
			)

			pending_charges = flt(waiver_details.get("Charges Waiver")) - flt(
				recovery_details.get("total_charges")
			)

			accrued_interest, accrued_penalty = get_accrued_interest_for_write_off_recovery(
				self.against_loan, self.value_date
			)

			if pending_interest > 0:
				amounts["unbooked_interest"] = pending_interest

			if pending_penalty > 0:
				amounts["unbooked_penalty"] = pending_penalty

			if accrued_interest > 0:
				amounts["unbooked_interest"] += accrued_interest

			if accrued_penalty > 0:
				amounts["unbooked_penalty"] += accrued_penalty

			self.total_charges_payable += pending_charges

			self.interest_payable = amounts.get("unbooked_interest")
			self.penalty_amount = amounts.get("unbooked_penalty")

			self.payable_amount = (
				self.pending_principal_amount + self.interest_payable + self.penalty_amount
			)

		return amounts

	def handle_final_closure_payments(self, amounts):
		precision = cint(frappe.db.get_default("currency_precision")) or 2
		total_demanded_principal = 0
		for demand in amounts.get("unpaid_demands"):
			if demand.get("demand_subtype") == "Principal":
				total_demanded_principal += demand.get("outstanding_amount")

		if (
			self.auto_close_loan() or flt(self.principal_amount_paid - self.pending_principal_amount) > 0
		) and self.repayment_type not in (
			"Write Off Settlement",
			"Write Off Recovery",
			"Charges Waiver",
			"Interest Waiver",
			"Penalty Waiver",
		):
			self.excess_amount = self.principal_amount_paid - self.pending_principal_amount
			self.principal_amount_paid -= self.excess_amount
		elif self.repayment_type == "Write Off Settlement" and (
			self.auto_close_loan() or (self.principal_amount_paid - self.payable_principal_amount > 0)
		):
			self.excess_amount = self.principal_amount_paid - self.payable_principal_amount
			self.principal_amount_paid -= self.excess_amount

		elif self.repayment_type == "Write Off Recovery" and (
			self.auto_close_loan() or (self.principal_amount_paid - self.pending_principal_amount > 0)
		):
			self.excess_amount = self.principal_amount_paid - self.pending_principal_amount
			self.principal_amount_paid -= self.excess_amount

		total_paid_principal_demand = sum(
			d.paid_amount for d in self.get("repayment_details") if d.demand_subtype == "Principal"
		)
		if flt(self.excess_amount, precision) < 0 and (
			flt(total_demanded_principal, precision) - flt(total_paid_principal_demand, precision)
			== abs(flt(self.excess_amount, precision))
		):
			last_principal_demand = self.get("repayment_details")[-1]
			last_principal_demand.paid_amount += abs(self.excess_amount)


	def allocate_amount_against_demands(self, loan_status, amounts, amount_paid):
		precision = cint(frappe.db.get_default("currency_precision")) or 2
		# Settlement and Written Off flows waive or write off leftover interest, so they keep skipping it
		allocate_interest = self.repayment_type == "Partial Settlement"

		if loan_status == "Written Off":
			allocation_order = self.get_allocation_order(
				"Collection Offset Sequence for Written Off Asset"
			)
		elif self.repayment_type in (
			"Partial Settlement",
			"Full Settlement",
			"Principal Adjustment",
			"Principal Capitalization",
		) or (
			loan_status == "Settled"
			and self.repayment_type not in ("Interest Waiver", "Penalty Waiver", "Charges Waiver")
		):
			allocation_order = self.get_allocation_order(
				"Collection Offset Sequence for Settlement Collection"
			)
		elif self.is_npa:
			allocate_interest = True
			allocation_order = self.get_allocation_order(
				"Collection Offset Sequence for Sub Standard Asset"
			)
		else:
			allocate_interest = True
			allocation_order = self.get_allocation_order("Collection Offset Sequence for Standard Asset")

		if self.shortfall_amount:
			if self.amount_paid > self.shortfall_amount:
				self.principal_amount_paid = self.shortfall_amount
			else:
				self.principal_amount_paid = self.amount_paid

		amount_paid = self.apply_allocation_order(
			allocation_order,
			amount_paid,
			amounts.get("unpaid_demands"),
			status=loan_status,
			allocate_interest=allocate_interest,
		)

		for payment in self.repayment_details:
			if payment.demand_subtype == "Interest":
				self.total_interest_paid += flt(payment.paid_amount, precision)
				self.total_partner_interest_share += flt(payment.partner_share, precision)
			elif payment.demand_subtype == "Principal":
				self.principal_amount_paid += flt(payment.paid_amount, precision)
				self.total_partner_principal_share += flt(payment.partner_share, precision)
			elif payment.demand_type in ("Penalty", "Additional Interest"):
				self.total_penalty_paid += flt(payment.paid_amount, precision)
			elif payment.demand_type == "Charges":
				self.total_charges_paid += flt(payment.paid_amount, precision)

		return amount_paid

	def set_partner_payment_ratio(self):
		if self.get("loan_partner"):
			precision = cint(frappe.db.get_default("currency_precision")) or 2

			schedule_filters = {"loan": self.against_loan, "docstatus": 1, "status": "Active"}
			if not frappe.db.exists("Loan Repayment Schedule", schedule_filters):
				schedule_filters["status"] = "Closed"

			schedule_details = frappe.db.get_value(
				"Loan Repayment Schedule",
				schedule_filters,
				[
					"monthly_repayment_amount",
					"partner_monthly_repayment_amount",
					"partner_repayment_schedule_type",
					"partner_loan_share_percentage",
					"partner_base_interest_rate",
				],
				as_dict=1,
			)

			partner_details = frappe.db.get_value(
				"Loan Partner",
				self.loan_partner,
				[
					"repayment_schedule_type",
					"partner_loan_share_percentage",
					"partner_base_interest_rate",
				],
				as_dict=1,
			)

			self.loan_partner_share_percentage = schedule_details.partner_loan_share_percentage
			self.loan_partner_repayment_schedule_type = schedule_details.partner_repayment_schedule_type
			self.partner_base_interest_rate = partner_details.partner_base_interest_rate

			if partner_details.repayment_schedule_type == "Collection at partner's percentage":
				self.loan_partner_payment_ratio = partner_details.partner_loan_share_percentage / 100
			elif partner_details.repayment_schedule_type == "EMI (PMT) based":
				self.loan_partner_payment_ratio = (
					flt(
						(
							(
								schedule_details.partner_monthly_repayment_amount
								/ schedule_details.monthly_repayment_amount
							)
							* 100
						),
						precision,
					)
					/ 100
				)

			elif partner_details.repayment_schedule_type == "POS reduction plus interest at partner ROI":
				loan_repayment_schedule = frappe.db.get_value("Loan Repayment Schedule", schedule_filters)

				borrower_interest, payment_date = frappe.db.get_value(
					"Repayment Schedule",
					{"parent": loan_repayment_schedule},
					["interest_amount", "payment_date"],
				)

				colender_interest = frappe.db.get_value(
					"Co-Lender Schedule",
					{"parent": loan_repayment_schedule, "payment_date": payment_date},
					"interest_amount",
				)

				self.loan_partner_payment_ratio = flt(colender_interest / borrower_interest)

	def allocate_charges(self, amount_paid, demands):
		paid_charges = {}
		for charge in self.get("payable_charges"):
			paid_charges[charge.charge_code] = paid_charges.get(charge.charge_code, 0) + flt(charge.amount)

		for demand in demands:
			if amount_paid > 0 and paid_charges.get(demand.demand_subtype, 0) > 0:
				paid_amount = min(
					flt(amount_paid),
					flt(paid_charges.get(demand.demand_subtype, 0)),
					flt(demand.outstanding_amount),
				)

				if paid_amount <= 0:
					continue

				self.append(
					"repayment_details",
					{
						"loan_demand": demand.name,
						"paid_amount": paid_amount,
						"demand_type": "Charges",
						"demand_subtype": demand.demand_subtype,
						"sales_invoice": demand.sales_invoice,
					},
				)

				self.total_charges_paid += paid_amount
				paid_charges[demand.demand_subtype] = flt(
					paid_charges.get(demand.demand_subtype, 0) - paid_amount
				)
				amount_paid -= paid_amount

		return amount_paid

	def apply_allocation_order(
		self, allocation_order, pending_amount, demands, status=None, allocate_interest=False
	):
		"""Allocate amount based on allocation order"""
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		allocation_order_doc = frappe.get_doc("Loan Demand Offset Order", allocation_order)
		for d in allocation_order_doc.get("components"):
			if d.demand_type == "EMI (Principal + Interest)" and pending_amount > 0:
				pending_amount = self.adjust_component(pending_amount, "BPI", demands)
				if self.is_term_loan:
					pending_amount = self.adjust_component(pending_amount, "EMI", demands)
				else:
					pending_amount = self.adjust_component(
						pending_amount, "Normal", demands, demand_subtype="Interest"
					)
					if pending_amount > 0:
						pending_amount = self.adjust_component(
							pending_amount, "EMI", demands, demand_subtype="Interest"
						)
			if d.demand_type == "Principal" and pending_amount > 0:
				pending_amount = self.adjust_component(pending_amount, "Normal", demands)
				if self.is_term_loan:
					pending_amount = self.adjust_component(
						pending_amount, "EMI", demands, demand_subtype="Principal"
					)
				if (
					self.repayment_type
					in (
						"Partial Settlement",
						"Full Settlement",
						"Write Off Recovery",
						"Write Off Settlement",
						"Principal Adjustment",
					)
					or status == "Settled"
					and self.repayment_type not in ("Interest Waiver", "Penalty Waiver", "Charges Waiver")
					# Partial Settlement doesn't auto-waive leftover interest/penalty like
					# Full Settlement/Write Off flows do, so only pay principal ahead of
					# schedule once the full payable amount is actually covered.
				) and not (
					self.repayment_type == "Partial Settlement"
					and flt(self.amount_paid, precision) < flt(self.payable_amount, precision)
				):
					principal_amount_paid = sum(
						d.paid_amount for d in self.get("repayment_details") if d.demand_subtype == "Principal"
					)
					payable_principal_amount = self.pending_principal_amount - principal_amount_paid
					if flt(pending_amount) >= payable_principal_amount:
						self.principal_amount_paid += payable_principal_amount
						pending_amount -= payable_principal_amount
					else:
						self.principal_amount_paid += pending_amount
						pending_amount = 0

			if d.demand_type == "Normal" and pending_amount > 0:
				pending_amount = self.adjust_component(
					pending_amount, "Normal", demands, demand_subtype="Interest"
				)
				pending_amount = self.adjust_component(
					pending_amount, "EMI", demands, demand_subtype="Interest"
				)
			if d.demand_type == "Interest" and allocate_interest and pending_amount > 0:
				pending_amount = self.adjust_component(
					pending_amount, "EMI", demands, demand_subtype="Interest"
				)
			if d.demand_type == "Penalty" and pending_amount > 0:
				pending_amount = self.adjust_component(pending_amount, "Penalty", demands)
			if d.demand_type == "Additional Interest" and pending_amount > 0:
				pending_amount = self.adjust_component(pending_amount, "Additional Interest", demands)
			if d.demand_type == "Charges" and pending_amount > 0:
				pending_amount = self.adjust_component(pending_amount, "Charges", demands)

		return pending_amount

	def adjust_component(self, amount_to_adjust, demand_type, demands, demand_subtype=None):
		partner_share = 0
		precision = cint(frappe.db.get_default("currency_precision")) or 2

		if self.get("loan_partner"):
			# EMI interest and principal can be paid in separate steps, so share out the whole EMI amount once
			emi_rows = [d for d in self.get("repayment_details") if d.demand_type == "EMI"]
			partner_share = flt(
				self.get_overall_partner_share(amount_to_adjust + sum(flt(d.paid_amount) for d in emi_rows))
			) - sum(flt(d.partner_share) for d in emi_rows)

		# an offset order can reach the same demand twice, so keep what this entry already paid per demand
		paid_amount_by_demand = defaultdict(float)
		for row in self.get("repayment_details"):
			paid_amount_by_demand[row.loan_demand] += flt(row.paid_amount)

		for demand in demands:
			paid_amount = 0
			partner_share_paid = 0

			if demand.demand_type == demand_type:
				if not demand_subtype or demand.demand_subtype == demand_subtype:
					outstanding_amount = flt(
						flt(demand.outstanding_amount) - paid_amount_by_demand[demand.name], precision
					)
					if outstanding_amount <= 0:
						continue

					if amount_to_adjust >= outstanding_amount:
						paid_amount = flt(outstanding_amount)
						amount_to_adjust -= flt(outstanding_amount)

						if demand_type == "EMI" and self.get("loan_partner"):
							partner_share_paid = self.get_loan_partner_share_paid(0, paid_amount, demand) or 0
							partner_share -= partner_share_paid
					elif amount_to_adjust > 0:
						paid_amount = amount_to_adjust
						amount_to_adjust = 0

						if demand_type == "EMI" and self.get("loan_partner"):
							# an earlier full payment can use up more than the partner's ratio, so never go below 0
							partner_share_paid = max(
								flt(self.get_loan_partner_share_paid(partner_share, paid_amount, demand)), 0
							)
							if self.loan_partner_repayment_schedule_type == "EMI (PMT) based":
								partner_share_paid = min(partner_share_paid, flt(demand.partner_outstanding))
							partner_share -= partner_share_paid

					if flt(paid_amount, precision) > 0:
						paid_amount_by_demand[demand.name] += paid_amount
						self.append(
							"repayment_details",
							{
								"loan_demand": demand.name,
								"paid_amount": paid_amount,
								"demand_type": demand.demand_type,
								"demand_subtype": demand.demand_subtype,
								"sales_invoice": demand.sales_invoice,
								"partner_share": partner_share_paid,
							},
						)

		return amount_to_adjust

	def get_loan_partner_share_paid(self, amount_to_adjust, paid_amount, demand):
		if self.loan_partner_repayment_schedule_type == "EMI (PMT) based":
			return flt(amount_to_adjust) or flt(demand.partner_outstanding)
		elif self.loan_partner_repayment_schedule_type == "Collection at partner's percentage":
			return flt(self.loan_partner_payment_ratio * paid_amount)
		elif self.loan_partner_repayment_schedule_type == "POS reduction plus interest at partner ROI":
			if demand.demand_subtype == "Interest":
				return flt(self.loan_partner_payment_ratio * paid_amount)
			elif demand.demand_subtype == "Principal":
				return flt(self.loan_partner_share_percentage * paid_amount) / 100

	def get_overall_partner_share(self, paid_amount):
		if self.loan_partner_repayment_schedule_type == "EMI (PMT) based":
			return flt(self.loan_partner_payment_ratio * paid_amount)
		elif self.loan_partner_repayment_schedule_type == "Collection at partner's percentage":
			return flt(self.loan_partner_payment_ratio * paid_amount)
		elif self.loan_partner_repayment_schedule_type == "POS reduction plus interest at partner ROI":
			return flt(self.loan_partner_share_percentage * paid_amount)

	def make_gl_entries(self, cancel=0, adv_adj=0):
		from lending.loan_management.doctype.loan_restructure.loan_restructure import (
			create_loan_repayment,
		)

		if self.repayment_type == "Charges Waiver":
			payable_charges = self.total_charges_payable - self.total_charges_paid
			if self.excess_amount < 0 and payable_charges > 0:
				create_loan_repayment(
					self.against_loan, self.value_date, "Charges Waiver", payable_charges, is_write_off_waiver=1
				)
			return

		if self.repayment_type == "Principal Capitalization" and self.loan_restructure:
			return

		if cancel:
			make_reverse_gl_entries(
				voucher_type="Loan Repayment", voucher_no=self.name, posting_date=getdate()
			)
			return

		gle_map = self.get_gl_map()

		merge_entries = True

		if self.repayment_type in ("Interest Waiver", "Penalty Waiver", "Charges Waiver"):
			merge_entries = False

		if gle_map:
			previous_flag = frappe.flags.party_not_required
			if self.get("repay_from_salary") and not self.get("process_payroll_accounting_entry_based_on_employee"):
				frappe.flags.party_not_required = True

			super().make_gl_entries(gle_map, merge_entries=merge_entries, cancel=cancel, adv_adj=adv_adj)

			frappe.flags.party_not_required = previous_flag

	def get_gl_map(self):
		if not loan_accounting_enabled(self.company):
			return

		precision = cint(frappe.db.get_default("currency_precision")) or 2
		gle_map = []
		payment_account = self.get_payment_account()

		account_details = get_loan_product_accounts(
			self.loan_product,
			[
				"interest_receivable_account",
				"penalty_receivable_account",
				"additional_interest_receivable",
				"suspense_interest_income",
				"interest_income_account",
				"penalty_income_account",
				"additional_interest_income",
				"interest_waiver_account",
				"penalty_waiver_account",
				"additional_interest_waiver",
				"write_off_recovery_account",
				"customer_refund_account",
			],
		)

		if flt(self.principal_amount_paid, precision) > 0:
			self.add_gl_entry(payment_account, self.loan_account, self.principal_amount_paid, gle_map)

		if flt(self.total_interest_paid, precision) > 0:
			if self.repayment_type in ("Write Off Recovery", "Write Off Settlement"):
				against_account = self.loan_account
				if not against_account:
					frappe.throw(_("Loan Account is mandatory"))
			else:
				against_account = account_details.interest_receivable_account
				if not against_account:
					frappe.throw(_("Interest Receivable Account is mandatory"))
			self.add_gl_entry(payment_account, against_account, self.total_interest_paid, gle_map)

			if self.repayment_type == "Interest Waiver" and not self.is_npa:
				if not account_details.interest_income_account:
					frappe.throw(_("Interest Income Account is mandatory"))
				if not self.payment_account:
					frappe.throw(_("Payment Account is mandatory"))

				self.add_gl_entry(
					account_details.interest_income_account,
					self.payment_account,
					self.total_interest_paid,
					gle_map,
					is_waiver_entry=True,
				)

		additional_interest = sum(
			d.paid_amount for d in self.get("repayment_details") if d.demand_type == "Additional Interest"
		)
		total_penalty_paid = self.total_penalty_paid - additional_interest

		if flt(total_penalty_paid, precision) > 0:
			if self.repayment_type in ("Write Off Recovery", "Write Off Settlement"):
				against_account = self.loan_account
				if not against_account:
					frappe.throw(_("Loan Account is mandatory"))
			else:
				against_account = account_details.penalty_receivable_account
				if not against_account:
					frappe.throw(_("Penalty Receivable Account is mandatory"))

			self.add_gl_entry(payment_account, against_account, total_penalty_paid, gle_map)

			if self.repayment_type == "Penalty Waiver" and not self.is_npa:
				if not account_details.penalty_income_account:
					frappe.throw(_("Penalty Income Account is mandatory"))
				self.add_gl_entry(
					account_details.penalty_income_account,
					self.payment_account,
					total_penalty_paid,
					gle_map,
					is_waiver_entry=True,
				)

		if flt(additional_interest, precision) > 0:
			if self.repayment_type == "Penalty Waiver":
				payment_account = account_details.additional_interest_waiver
				if not payment_account:
					frappe.throw(_("Addition Interest Waiver Account is mandatory"))

			if self.repayment_type in ("Write Off Recovery", "Write Off Settlement"):
				against_account = self.loan_account
				if not against_account:
					frappe.throw(_("Loan Account is mandatory"))

			else:
				against_account = account_details.additional_interest_receivable
				if not against_account:
					frappe.throw(_("Additional Interest Receivable Account is mandatory"))

			self.add_gl_entry(payment_account, against_account, additional_interest, gle_map)

			if self.repayment_type == "Penalty Waiver" and not self.is_npa:
				if not account_details.additional_interest_income:
					frappe.throw(_("Additional Interest Income Account is mandatory"))

				if not account_details.additional_interest_waiver:
					frappe.throw(_("Additional Interest Waiver Account is mandatory"))

				self.add_gl_entry(
					account_details.additional_interest_income,
					account_details.additional_interest_waiver,
					additional_interest,
					gle_map,
					is_waiver_entry=True,
				)

		if flt(self.excess_amount, precision):
			if self.flags.auto_close and self.excess_amount < 0:
				against_account = account_details.interest_waiver_account
				if not against_account:
					frappe.throw(_("Interest Waiver Account is mandatory"))
				is_waiver_entry = True
			else:
				against_account = account_details.customer_refund_account
				if not against_account:
					frappe.throw(_("Customer Refund Account is mandatory"))
				is_waiver_entry = False
				if not against_account:
					frappe.throw(
						_("Please set Customer Refund Account in Loan Product {0}").format(self.loan_product)
					)

			self.add_gl_entry(
				payment_account,
				against_account,
				self.excess_amount,
				gle_map,
				is_waiver_entry=is_waiver_entry,
			)

		charges_paid_with_sales_invoice = sum(
			flt(r.paid_amount)
			for r in self.get("repayment_details")
			if r.demand_type == "Charges" and r.sales_invoice
		)
		charges_paid_without_sales_invoice = flt(self.total_charges_paid, precision) - flt(
			charges_paid_with_sales_invoice, precision
		)

		if charges_paid_without_sales_invoice > 0 and self.repayment_type in (
			"Write Off Recovery",
			"Write Off Settlement",
		):
			against_account = account_details.write_off_recovery_account
			if not against_account:
				frappe.throw(_("Write Off Recovery Account is mandatory"))

			self.add_gl_entry(self.payment_account, against_account, charges_paid_without_sales_invoice, gle_map)

		charge_invoices = [
			r.sales_invoice
			for r in self.get("repayment_details")
			if r.demand_type == "Charges" and r.sales_invoice
		]
		debit_to_map = {}
		if charge_invoices:
			for row in frappe.db.get_all(
				"Sales Invoice",
				filters={"name": ("in", charge_invoices)},
				fields=["name", "debit_to"],
			):
				debit_to_map[row.name] = row.debit_to

		for repayment in self.get("repayment_details"):
			if repayment.demand_type == "Charges":
				against_account = debit_to_map.get(repayment.sales_invoice)
				if not against_account:
					frappe.throw(_("Against Account is mandatory"))
				self.add_gl_entry(
					payment_account,
					against_account,
					repayment.paid_amount,
					gle_map,
					against_voucher_type="Sales Invoice",
					against_voucher=repayment.sales_invoice,
				)

		self.add_round_off_gl_entry(gle_map)

		self.add_loan_partner_gl_entries(gle_map)

		merge_entries = True

		if self.repayment_type in ("Interest Waiver", "Penalty Waiver", "Charges Waiver"):
			merge_entries = False

		gle_map = process_gl_map(gle_map, merge_entries=merge_entries)

		return gle_map

	def add_round_off_gl_entry(self, gle_map):
		if self.repayment_type == "Penalty Waiver":
			return

		precision = cint(frappe.db.get_default("currency_precision")) or 2

		payment_account = self.get_payment_account()
		total_payment_amount = sum(d.debit for d in gle_map if d.account == payment_account)

		diff = flt(total_payment_amount - self.amount_paid, precision)

		if 0 < abs(diff) < 1:
			round_off_account = frappe.db.get_value("Company", self.company, "round_off_account")
			if not payment_account:
				frappe.throw(_("Payment Account is mandatory"))
			if not round_off_account:
				frappe.throw(_("Round Off Account is mandatory"))
			self.add_gl_entry(payment_account, round_off_account, -1 * diff, gle_map, is_waiver_entry=True)

	def add_loan_partner_gl_entries(self, gle_map):
		precision = cint(frappe.db.get_default("currency_precision")) or 2
		partner_details = frappe.db.get_value(
			"Loan Partner",
			self.loan_partner,
			[
				"credit_account",
				"payable_account",
				"partner_interest_share",
				"enable_partner_accounting",
			],
			as_dict=1,
		)

		if self.get("loan_partner") and partner_details.enable_partner_accounting:
			if not partner_details.credit_account:
				frappe.throw(_("Credit Account is mandatory"))
			if not partner_details.payable_account:
				frappe.throw(_("Payable Account is mandatory"))
			if not partner_details.partner_interest_share:
				frappe.throw(_("Partner Interest Share is mandatory"))

			if flt(self.total_partner_principal_share, precision) > 0:
				self.add_gl_entry(
					partner_details.credit_account,
					partner_details.payable_account,
					self.total_partner_principal_share,
					gle_map,
				)

			if flt(self.total_partner_interest_share, precision) > 0:
				self.add_gl_entry(
					partner_details.partner_interest_share,
					partner_details.payable_account,
					self.total_partner_interest_share,
					gle_map,
				)

	def add_gl_entry(
		self,
		account,
		against_account,
		amount,
		gl_entries,
		against_voucher_type=None,
		against_voucher=None,
		is_waiver_entry=False,
	):
		remarks = self.get_remarks()

		payment_party_type = self.applicant_type
		payment_party = self.applicant

		if (
			hasattr(self, "process_payroll_accounting_entry_based_on_employee")
			and not self.process_payroll_accounting_entry_based_on_employee
		) or self.applicant_type == "Customer":
			payment_party_type = ""
			payment_party = ""

		gl_entries.append(
			self.get_gl_dict(
				{
					"account": account,
					"against": against_account,
					"debit": amount,
					"debit_in_account_currency": amount,
					"against_voucher_type": "Loan",
					"against_voucher": self.against_loan,
					"remarks": _(remarks),
					"cost_center": self.cost_center,
					"party": payment_party if not is_waiver_entry else "",
					"party_type": payment_party_type if not is_waiver_entry else "",
					"posting_date": getdate() if self.flags.from_repost else getdate(self.posting_date),
				}
			)
		)
		gl_entries.append(
			self.get_gl_dict(
				{
					"account": against_account,
					"party_type": self.applicant_type if not is_waiver_entry else "",
					"party": self.applicant if not is_waiver_entry else "",
					"against": account,
					"credit": amount,
					"credit_in_account_currency": amount,
					"against_voucher_type": against_voucher_type or "Loan",
					"against_voucher": against_voucher or self.against_loan,
					"remarks": _(remarks),
					"cost_center": self.cost_center,
					"posting_date": getdate() if self.flags.from_repost else getdate(self.posting_date),
				}
			)
		)

	def get_payment_account(self):
		if self.repayment_type == "Charges Waiver":
			return

		payment_account_field_map = {
			"Interest Waiver": "interest_waiver_account",
			"Penalty Waiver": "penalty_waiver_account",
			"Additional Interest Waiver": "additional_interest_waiver",
			"Loan Closure": "payment_account",
			"Principal Adjustment": "loan_account",
			"Interest Adjustment": "security_deposit_account",
			"Interest Carry Forward": "interest_income_account",
			"Security Deposit Adjustment": "security_deposit_account",
			"Subsidy Adjustments": "subsidy_adjustment_account",
			"Interest Capitalization": "loan_account",
			"Penalty Capitalization": "loan_account",
			"Charges Capitalization": "loan_account",
		}

		if self.repayment_type in (
			"Normal Repayment",
			"Loan Closure",
			"Pre Payment",
			"Advance Payment",
			"Write Off Recovery",
			"Write Off Settlement",
			"Charge Payment",
			"Full Settlement",
			"Partial Settlement",
			"Principal Adjustment",
		):
			if hasattr(self, "repay_from_salary") and self.repay_from_salary:
				payment_account = self.payroll_payable_account
			else:
				payment_account = self.payment_account
		else:
			payment_account = get_loan_product_account(
				self.loan_product, payment_account_field_map.get(self.repayment_type)
			)

		if not payment_account:
			frappe.throw(_("Payment Account is mandatory"))

		return payment_account

	def get_charges_waiver_account(self, loan_product, charge):
		waiver_account = frappe.db.get_value(
			"Loan Charges", {"parent": loan_product, "charge_type": charge}, "waiver_account", cache=True
		)

		if not waiver_account:
			frappe.throw(
				_("Waiver account not set for charge {0} in Loan Product {1}").format(
					frappe.bold(charge), frappe.bold(loan_product)
				)
			)

		return waiver_account

	def get_remarks(self):
		if self.manual_remarks:
			remarks = self.manual_remarks
		elif self.shortfall_amount and self.amount_paid > self.shortfall_amount:
			remarks = "Shortfall repayment of {0}.<br>Repayment against loan {1}".format(
				self.shortfall_amount, self.against_loan
			)
		elif self.shortfall_amount:
			remarks = "Shortfall repayment of {0} against loan {1}".format(
				self.shortfall_amount, self.against_loan
			)
		else:
			remarks = "Repayment against loan " + self.against_loan

		if self.reference_number:
			remarks += " with reference no. {}".format(self.reference_number)

		return remarks

	def get_allocation_order(self, offset_name):
		offset_mapping = {
			"Collection Offset Sequence for Standard Asset": "collection_offset_sequence_for_standard_asset",
			"Collection Offset Sequence for Sub Standard Asset": "collection_offset_sequence_for_sub_standard_asset",
			"Collection Offset Sequence for Written Off Asset": "collection_offset_sequence_for_written_off_asset",
			"Collection Offset Sequence for Settlement Collection": "collection_offset_sequence_for_settlement_collection",
		}
		offset_field = offset_mapping[offset_name]

		allocation_order = frappe.get_cached_value("Loan Product", self.loan_product, offset_field)
		if not allocation_order:
			allocation_order = frappe.db.get_value("Company", self.company, offset_field)

		if not allocation_order:
			frappe.throw(_("Please set {0} in either Company or Loan Product").format(offset_name))

		return allocation_order

	def cancel_linked_repayments_and_write_off(self):
		# Any repayment made after a Full Settlement is bound to be made
		# by the Full Settlement repayment itself because the Loan closes
		# after that. The fields posting_date and against_loan are indexed
		# This is an optimization of sorts.
		filters = {
			"value_date": (">=", (self.value_date)),
			"against_loan": self.against_loan,
			"docstatus": 1,
			"repayment_type": (
				"in",
				[
					"Interest Waiver",
					"Penalty Waiver",
					"Charges Waiver",
				],
			),
		}

		if self.repayment_schedule_type == "Line of Credit":
			filters["loan_disbursement"] = self.loan_disbursement

		repayment_names = frappe.db.get_all(
			"Loan Repayment",
			filters,
			"name",
			order_by="value_date",
		)
		for repayment_name in repayment_names:
			repayment = frappe.get_doc("Loan Repayment", repayment_name)
			repayment.cancel()

		loan_write_off = frappe.db.get_value(
			"Loan Write Off",
			{
				"is_settlement_write_off": 1,
				"docstatus": 1,
				"loan": self.against_loan,
				"value_date": (">=", self.value_date),
			},
		)

		if loan_write_off:
			loan_write_off_doc = frappe.get_doc("Loan Write Off", loan_write_off)
			loan_write_off_doc.cancel()

	def no_repayments_during_moratorium(self):
		if self.repayment_type in ("Pre Payment", "Advance Payment"):
			moratorium_end_date = get_moratorium_end_date(self.against_loan, self.value_date)
			if moratorium_end_date:
				frappe.throw(
					_(
						"Cannot make Advance or Pre Payments during moratorium period. (Moratorium End Date: {}, Posting Date: {})"
					).format(moratorium_end_date, self.value_date)
				)


def get_moratorium_end_date(loan, value_date):
	moratorium_end_date = frappe.db.get_value(
		"Loan Repayment Schedule",
		{"loan": loan, "docstatus": 1, "status": "Active"},
		"moratorium_end_date",
	)
	if moratorium_end_date and get_datetime(moratorium_end_date) >= get_datetime(value_date):
		return moratorium_end_date


def create_repayment_entry(
	loan,
	applicant,
	company,
	posting_date,
	loan_product,
	payment_type,
	interest_payable,
	payable_principal_amount,
	amount_paid,
	penalty_amount=None,
	payroll_payable_account=None,
	process_payroll_accounting_entry_based_on_employee=0,
	value_date=None,
):

	lr = frappe.get_doc(
		{
			"doctype": "Loan Repayment",
			"against_loan": loan,
			"payment_type": payment_type,
			"company": company,
			"posting_date": posting_date,
			"value_date": value_date or getdate(),
			"applicant": applicant,
			"penalty_amount": penalty_amount,
			"interest_payable": interest_payable,
			"payable_principal_amount": payable_principal_amount,
			"amount_paid": amount_paid,
			"loan_product": loan_product,
			"payroll_payable_account": payroll_payable_account,
			"process_payroll_accounting_entry_based_on_employee": process_payroll_accounting_entry_based_on_employee,
		}
	).insert()

	return lr


def get_unpaid_demands(
	against_loan,
	posting_date=None,
	loan_product=None,
	demand_type=None,
	demand_subtype=None,
	limit=0,
	charges=None,
	loan_disbursement=None,
	emi_wise=False,
	sales_invoice=None,
	for_update=False,
):
	if not posting_date:
		posting_date = getdate()

	precision = cint(frappe.db.get_default("currency_precision")) or 2

	loan_demand = frappe.qb.DocType("Loan Demand")
	query = get_demand_query()

	query = (
		query.where(
			(loan_demand.loan == against_loan)
			& (loan_demand.docstatus == 1)
			& (loan_demand.demand_date <= posting_date)
			& (Round(loan_demand.outstanding_amount, precision) > 0)
		)
		.orderby(loan_demand.demand_date)
		.orderby(loan_demand.disbursement_date)
		.orderby(loan_demand.repayment_schedule_detail)
		.orderby(loan_demand.demand_type)
		.orderby(loan_demand.creation)
	)

	if demand_subtype == "Charges":
		query = query.orderby(loan_demand.invoice_date)
	else:
		query = query.orderby(loan_demand.demand_subtype)

	if loan_product:
		query = query.where(loan_demand.loan_product == loan_product)

	if demand_type and demand_type != "Penalty":
		query = query.where(loan_demand.demand_type == demand_type)

	if charges:
		query = query.where(loan_demand.demand_subtype.isin(charges))

	if sales_invoice:
		query = query.where(loan_demand.sales_invoice == sales_invoice)

	if demand_subtype:
		if demand_subtype != "Penalty":
			query = query.where(loan_demand.demand_subtype == demand_subtype)
		else:
			query = query.where(loan_demand.demand_type.isin(["Penalty", "Additional Interest"]))
			query = query.where(loan_demand.demand_subtype.isin(["Penalty", "Additional Interest"]))

	if limit:
		query = query.limit(limit)

	if loan_disbursement:
		query = query.where(loan_demand.loan_disbursement == loan_disbursement)

	if emi_wise:
		query = query.where(loan_demand.demand_type == "EMI")
		query = query.where(loan_demand.repayment_schedule_detail.isnotnull())

		if for_update:
			# PostgreSQL rejects FOR UPDATE with SUM/GROUP BY, so sum in Python instead.
			query = query.select(
				loan_demand.repayment_schedule_detail, loan_demand.outstanding_amount
			).for_update()
			rows = query.run(as_dict=1)

			totals = {}
			for row in rows:
				detail = row.repayment_schedule_detail
				totals[detail] = totals.get(detail, 0) + row.outstanding_amount

			return [
				frappe._dict(repayment_schedule_detail=detail, pending_amount=pending_amount)
				for detail, pending_amount in totals.items()
			]

		query = query.select(Sum(loan_demand.outstanding_amount).as_("pending_amount"))
		query = query.select(loan_demand.repayment_schedule_detail)
		query = query.groupby(loan_demand.repayment_schedule_detail)

		return query.run(as_dict=1)

	if for_update:
		query = query.for_update()

	loan_demands = query.run(as_dict=1)

	return loan_demands


def get_demand_query():
	loan_demand = frappe.qb.DocType("Loan Demand")
	return frappe.qb.from_(loan_demand).select(
		loan_demand.name,
		loan_demand.loan,
		loan_demand.demand_date,
		loan_demand.sales_invoice,
		loan_demand.loan_repayment_schedule,
		loan_demand.loan_disbursement,
		loan_demand.loan_product,
		loan_demand.company,
		loan_demand.loan_partner,
		(loan_demand.outstanding_amount).as_("outstanding_amount"),
		(loan_demand.partner_share - loan_demand.partner_share_allocated).as_("partner_outstanding"),
		loan_demand.demand_subtype,
		loan_demand.demand_type,
	)


def get_pending_principal_amount(loan, loan_disbursement=None):
	precision = cint(frappe.db.get_default("currency_precision")) or 2

	LoanDisbursement = DocType("Loan Disbursement")

	if loan_disbursement and loan.repayment_schedule_type == "Line of Credit":
		pending_principal_amount = (
			frappe.qb.from_(LoanDisbursement)
			.select(fn.Sum(LoanDisbursement.disbursed_amount - LoanDisbursement.principal_amount_paid))
			.where(LoanDisbursement.name == loan_disbursement)
		).run()[0][0] or 0

	elif loan.status == "Cancelled":
		pending_principal_amount = 0
	elif (
		loan.status in ("Disbursed", "Closed", "Active", "Written Off", "Settled")
		and loan.repayment_schedule_type != "Line of Credit"
	):
		pending_principal_amount = flt(
			flt(loan.total_payment)
			+ flt(loan.debit_adjustment_amount)
			- flt(loan.credit_adjustment_amount)
			- flt(loan.total_principal_paid)
			- flt(loan.total_interest_payable),
			precision,
		)
	else:
		pending_principal_amount = flt(
			flt(loan.disbursed_amount)
			+ flt(loan.debit_adjustment_amount)
			- flt(loan.credit_adjustment_amount)
			- flt(loan.total_principal_paid),
			precision,
		)

	return pending_principal_amount


# This function returns the amounts that are payable at the time of loan repayment based on posting date
# So it pulls all the unpaid Loan Interest Accrual Entries and calculates the penalty if applicable


def get_demand_type(payment_type):
	demand_type = None
	demand_subtype = None

	if payment_type in ("Interest Waiver", "Interest Capitalization", "Interest Carry Forward"):
		demand_type = "EMI"
		demand_subtype = "Interest"
	elif payment_type in ("Penalty Waiver", "Penalty Capitalization"):
		demand_type = "Penalty"
		demand_subtype = "Penalty"
	elif payment_type in ("Charges Waiver", "Charge Payment", "Charges Capitalization"):
		demand_type = "Charges"
	elif payment_type == "Advance Payment":
		demand_type = "EMI"

	return demand_type, demand_subtype


def get_amounts(
	amounts,
	against_loan,
	posting_date,
	with_loan_details=False,
	payment_type=None,
	charges=None,
	loan_disbursement=None,
	for_update=False,
):
	demand_type, demand_subtype = get_demand_type(payment_type)

	against_loan_doc = frappe.get_doc("Loan", against_loan, for_update=for_update)
	if demand_subtype == "Interest" and not against_loan_doc.is_term_loan:
		# Interest of a demand loan is a Normal demand, or an EMI demand if it came from Data Import
		demand_type = None

	unpaid_demands = get_unpaid_demands(
		against_loan_doc.name,
		posting_date,
		demand_type=demand_type,
		demand_subtype=demand_subtype,
		charges=charges,
		loan_disbursement=loan_disbursement,
		for_update=for_update,
	)
	amounts = process_amount_for_loan(
		against_loan_doc,
		posting_date,
		unpaid_demands,
		amounts,
		loan_disbursement=loan_disbursement,
		status=against_loan_doc.status,
		payment_type=payment_type,
		for_update=for_update,
	)

	if with_loan_details:
		return amounts, against_loan_doc.as_dict()
	else:
		return amounts


def process_amount_for_loan(
	loan,
	posting_date,
	demands,
	amounts,
	loan_disbursement=None,
	status=None,
	payment_type=None,
	for_update=False,
):
	from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
		calculate_accrual_amount_for_loans,
		calculate_penal_interest_for_loans,
	)

	precision = cint(frappe.db.get_default("currency_precision")) or 2
	total_pending_interest = 0
	charges = 0
	penalty_amount = 0
	payable_principal_amount = 0
	unbooked_interest = 0

	last_demand_date = get_last_demand_date(
		loan.name, posting_date, loan_disbursement=loan_disbursement, status=status
	)
	latest_accrual_date = get_latest_accrual_date(
		loan.name, posting_date, loan_disbursement=loan_disbursement
	)

	for demand in demands:
		if demand.demand_subtype == "Interest":
			total_pending_interest += demand.outstanding_amount
		elif demand.demand_subtype == "Principal":
			payable_principal_amount += demand.outstanding_amount
		elif demand.demand_subtype in ("Penalty", "Additional Interest"):
			penalty_amount += demand.outstanding_amount
		elif demand.demand_type == "Charges":
			charges += demand.outstanding_amount

	pending_principal_amount = get_pending_principal_amount(loan, loan_disbursement=loan_disbursement)

	freeze_date = loan.freeze_date

	if loan.status not in ("Closed", "Settled"):
		unbooked_interest = get_unbooked_interest(
			loan.name,
			posting_date if not freeze_date else freeze_date,
			loan_disbursement=loan_disbursement,
			last_demand_date=last_demand_date,
		)

	if latest_accrual_date and getdate(posting_date) > getdate(latest_accrual_date):
		is_future_dated = True
	else:
		is_future_dated = False

	if is_future_dated and (not for_update or payment_type == "Loan Closure"):
		amounts["unaccrued_interest"] = flt(calculate_accrual_amount_for_loans(
			loan,
			posting_date=(posting_date if payment_type == "Loan Closure" else add_days(posting_date, -1))
			if not freeze_date
			else freeze_date,
			accrual_type="Regular",
			is_future_accrual=1,
			loan_disbursement=loan_disbursement,
			accrue_till_posting_date=payment_type == "Loan Closure",
		), precision)

		amounts["unbooked_penalty"] = calculate_penal_interest_for_loans(
			loan,
			posting_date=add_days(posting_date, -1)
			if not freeze_date
			else freeze_date,
			accrual_type="Regular",
			is_future_accrual=1,
			loan_disbursement=loan_disbursement,
		)

	amounts["total_charges_payable"] = flt(charges, precision)
	amounts["pending_principal_amount"] = flt(pending_principal_amount, precision)
	amounts["payable_principal_amount"] = flt(payable_principal_amount, precision)
	amounts["interest_amount"] = flt(total_pending_interest, precision)
	amounts["penalty_amount"] = flt(penalty_amount, precision)
	amounts["payable_amount"] = flt(
		payable_principal_amount + total_pending_interest + penalty_amount + charges, precision
	)
	amounts["unbooked_interest"] = flt(unbooked_interest, precision)
	amounts["written_off_amount"] = flt(loan.written_off_amount, precision)
	amounts["unpaid_demands"] = demands
	amounts["due_date"] = last_demand_date
	amounts["excess_amount_paid"] = flt(loan.excess_amount_paid, precision)

	return amounts


@frappe.whitelist()
def get_bulk_due_details(loans: list[str], posting_date: str | date | datetime, consolidated: bool = False):
	from lending.loan_management.doctype.loan_repayment.utils import (
		get_disbursement_map,
		get_last_demand_date_map,
		get_pending_principal_amount_for_loans,
		process_amount_for_bulk_loans,
	)

	if not loans:
		return []

	permitted_loans = set(frappe.get_list("Loan", filters={"name": ["in", loans]}, pluck="name"))
	if set(loans) - permitted_loans:
		frappe.throw(_("Not permitted to view one or more of the selected loans"), frappe.PermissionError)

	loan_details = frappe.db.get_all(
		"Loan",
		fields=[
			"name",
			"repayment_schedule_type",
			"company",
			"rate_of_interest",
			"is_term_loan",
			"written_off_amount",
			"status",
			"total_payment",
			"total_principal_paid",
			"total_interest_payable",
			"refund_amount",
			"debit_adjustment_amount",
			"credit_adjustment_amount",
			"disbursed_amount",
		],
		filters={"name": ("in", loans)},
	)

	disbursement_map = get_disbursement_map(loan_details)
	principal_amount_map = get_pending_principal_amount_for_loans(
		loan_details, disbursement_map, consolidated=consolidated
	)

	unbooked_interest_map = get_unbooked_interest_for_bulk_loans(
		loans=loans,
		posting_date=posting_date,
	)
	loan_demands = get_all_demands(loans, posting_date)
	last_demand_date_map = get_last_demand_date_map(loans, posting_date)

	demand_map = {}
	for loan in loan_demands:
		demand_map.setdefault(loan.loan, [])
		demand_map[loan.loan].append(loan)

	# Get unbooked interest for all loans
	loan_security_deposit_doc = frappe.qb.DocType("Loan Security Deposit")
	loan_doc = frappe.qb.DocType("Loan")
	query = (
		frappe.qb.from_(loan_doc)
		.select(loan_doc.name, Coalesce(Sum(loan_security_deposit_doc.available_amount), 0))
		.left_join(loan_security_deposit_doc)
		.on(loan_security_deposit_doc.loan == loan_doc.name)
		.where(loan_doc.name.isin(loans))
		.groupby(loan_doc.name)
	)
	available_security_deposit_list = query.run(as_list=1)
	available_security_deposit_map = {
		available_security_deposit_item[0]: available_security_deposit_item[1]
		for available_security_deposit_item in available_security_deposit_list
	}
	due_details = []
	for loan in loan_details:
		if loan.repayment_schedule_type == "Line of Credit" and not consolidated:
			demands = demand_map.get(loan.name, [])
			for disbursement in disbursement_map.get(loan.name, []):
				amounts = init_amounts()
				principal_amount = principal_amount_map.get((loan.name, disbursement), 0)
				unbooked_interest = unbooked_interest_map.get((loan.name, disbursement), 0)
				filtered_demands = list(d for d in demands if d.loan_disbursement == disbursement)
				amounts = process_amount_for_bulk_loans(
					loan,
					filtered_demands,
					disbursement,
					principal_amount,
					unbooked_interest,
					amounts,
					posting_date,
					available_security_deposit_map,
					last_demand_date=last_demand_date_map.get(loan.name),
				)
				due_details.append(amounts)
		else:
			amounts = init_amounts()
			principal_amount = principal_amount_map.get(loan.name, 0)
			unbooked_interest = unbooked_interest_map.get(loan.name, 0)
			demands = demand_map.get(loan.name, [])
			amounts = process_amount_for_bulk_loans(
				loan,
				demands,
				None,
				principal_amount,
				unbooked_interest,
				amounts,
				posting_date,
				available_security_deposit_map,
				last_demand_date=last_demand_date_map.get(loan.name),
			)
			due_details.append(amounts)

	return due_details


def get_all_demands(loans, posting_date):
	loan_demand = frappe.qb.DocType("Loan Demand")

	precision = cint(frappe.db.get_default("currency_precision")) or 2
	query = get_demand_query()
	query = (
		query.where(loan_demand.docstatus == 1)
		.where(loan_demand.loan.isin(loans))
		.where(loan_demand.demand_date <= posting_date)
		.where(Round(loan_demand.outstanding_amount, precision) > 0)
	)

	return query.run(as_dict=1)


@frappe.whitelist()
def calculate_amounts(
	against_loan: str,
	posting_date: str | date | datetime,
	payment_type: str | None = None,
	with_loan_details: bool = False,
	charges: list[str] | None = None,
	loan_disbursement: str | None = None,
	for_update: bool = False,
):
	frappe.has_permission("Loan", "read", doc=against_loan, throw=True)

	amounts = init_amounts()

	if with_loan_details:
		amounts, loan_details = get_amounts(
			amounts,
			against_loan,
			posting_date,
			with_loan_details,
			payment_type=payment_type,
			charges=charges,
			loan_disbursement=loan_disbursement,
			for_update=for_update,
		)
	else:
		amounts = get_amounts(
			amounts,
			against_loan,
			posting_date,
			payment_type=payment_type,
			charges=charges,
			loan_disbursement=loan_disbursement,
			for_update=for_update,
		)

	LoanSecurityDeposit = DocType("Loan Security Deposit")

	amounts["available_security_deposit"] = (
		frappe.qb.from_(LoanSecurityDeposit)
		.select(fn.Sum(LoanSecurityDeposit.available_amount))
		.where(LoanSecurityDeposit.loan == against_loan)
	).run()[0][0] or 0

	# update values for closure
	if payment_type in ("Loan Closure", "Full Settlement", "Write Off Settlement"):
		amounts["payable_principal_amount"] = amounts["pending_principal_amount"]

		if payment_type in ("Full Settlement", "Write Off Settlement"):
			amounts["interest_amount"] = amounts["interest_amount"]
		else:
			amounts["interest_amount"] = (
				amounts["interest_amount"] + amounts["unbooked_interest"] + amounts["unaccrued_interest"]
			)

		amounts["penalty_amount"] = amounts["penalty_amount"] + amounts["unbooked_penalty"]
		amounts["payable_amount"] = (
			amounts["payable_principal_amount"]
			+ amounts["interest_amount"]
			+ amounts["penalty_amount"]
			+ amounts.get("total_charges_payable", 0)
		)

	if with_loan_details:
		return {"amounts": amounts, "loan_details": loan_details}
	else:
		return amounts


def init_amounts():
	return {
		"penalty_amount": 0.0,
		"interest_amount": 0.0,
		"pending_principal_amount": 0.0,
		"payable_principal_amount": 0.0,
		"payable_amount": 0.0,
		"unaccrued_interest": 0.0,
		"unbooked_interest": 0.0,
		"unbooked_penalty": 0.0,
		"due_date": "",
		"total_charges_payable": 0.0,
		"available_security_deposit": 0.0,
	}


def update_installment_counts(against_loan, loan_disbursement=None):
	precision = cint(frappe.db.get_default("currency_precision")) or 2

	loan_demand = frappe.qb.DocType("Loan Demand")
	query = (
		frappe.qb.from_(loan_demand)
		.select(
			loan_demand.repayment_schedule_detail,
			Sum(loan_demand.outstanding_amount).as_("total_outstanding_amount"),
		)
		.where(
			(loan_demand.loan == against_loan)
			& (loan_demand.docstatus == 1)
			& (loan_demand.demand_type == "EMI")
			& (loan_demand.repayment_schedule_detail.isnotnull())
		)
		.groupby(
			loan_demand.repayment_schedule_detail,
			loan_demand.demand_date,
		)
	)

	if loan_disbursement:
		query = query.where(loan_demand.loan_disbursement == loan_disbursement)

	loan_demands = query.run(as_dict=1)

	total_installments_raised = 0
	total_installments_paid = 0
	total_installments_overdue = 0

	for demand in loan_demands:
		total_installments_raised += 1
		if flt(demand.total_outstanding_amount, precision) <= 0:
			total_installments_paid += 1
		else:
			total_installments_overdue += 1

	schedule_filters = {
		"loan": against_loan,
		"docstatus": 1,
		"status": "Active",
	}

	if loan_disbursement:
		schedule_filters["loan_disbursement"] = loan_disbursement

	schedule = frappe.db.get_value("Loan Repayment Schedule", schedule_filters, "name")

	if not schedule:
		return

	frappe.db.set_value(
		"Loan Repayment Schedule",
		schedule,
		{
			"total_installments_raised": total_installments_raised,
			"total_installments_paid": total_installments_paid,
			"total_installments_overdue": total_installments_overdue,
		},
	)


def get_last_demand_date(
	loan, posting_date, demand_subtype="Interest", loan_disbursement=None, status=None
):
	from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
		get_last_disbursement_date,
	)

	LoanDemand = DocType("Loan Demand")

	query = (
		frappe.qb.from_(LoanDemand)
		.select(fn.Max(LoanDemand.demand_date))
		.where(
			(LoanDemand.loan == loan)
			& (LoanDemand.docstatus == 1)
			& (LoanDemand.demand_subtype == demand_subtype)
			& (LoanDemand.demand_date <= posting_date)
			& (LoanDemand.is_partial_pre_paid_interest == 0)
		)
	)

	if loan_disbursement:
		query = query.where(LoanDemand.loan_disbursement == loan_disbursement)

	last_demand_date = query.run()[0][0]

	if not last_demand_date:
		last_demand_date = get_last_disbursement_date(
			loan, posting_date, loan_disbursement=loan_disbursement
		)

	return last_demand_date


def get_latest_accrual_date(
	loan, posting_date, interest_type="Normal Interest", loan_disbursement=None
):
	LoanInterestAccrual = DocType("Loan Interest Accrual")

	query = (
		frappe.qb.from_(LoanInterestAccrual)
		.select(fn.Max(LoanInterestAccrual.posting_date))
		.where(
			(LoanInterestAccrual.loan == loan)
			& (LoanInterestAccrual.docstatus == 1)
			& (LoanInterestAccrual.interest_type == interest_type)
			& (LoanInterestAccrual.posting_date < posting_date)
		)
	)

	if loan_disbursement:
		query = query.where(LoanInterestAccrual.loan_disbursement == loan_disbursement)

	latest_accrual_date = query.run()[0][0]

	return latest_accrual_date


def get_unbooked_interest(loan, posting_date, loan_disbursement=None, last_demand_date=None):
	precision = cint(frappe.db.get_default("currency_precision")) or 2

	accrued_interest = get_accrued_interest(
		loan, posting_date, loan_disbursement=loan_disbursement, last_demand_date=last_demand_date
	)

	partial_pre_paid_interest = get_partial_pre_paid_interest(loan, last_demand_date, loan_disbursement=loan_disbursement)

	unbooked_interest = flt(accrued_interest, precision) - partial_pre_paid_interest

	return unbooked_interest


def get_partial_pre_paid_interest(loan, last_demand_date, loan_disbursement=None):
	precision = cint(frappe.db.get_default("currency_precision")) or 2

	LoanDemand = DocType("Loan Demand")

	query = (
		frappe.qb.from_(LoanDemand)
		.select(fn.Sum(LoanDemand.paid_amount))
		.where(
			(LoanDemand.loan == loan)
			& (LoanDemand.docstatus == 1)
			& (LoanDemand.demand_type == "EMI")
			& (LoanDemand.demand_subtype == "Interest")
			& (LoanDemand.is_partial_pre_paid_interest == 1)
			& (LoanDemand.demand_date > last_demand_date)
		)
	)

	if loan_disbursement:
		query = query.where(LoanDemand.loan_disbursement == loan_disbursement)

	amount = query.run()[0][0] or 0

	return flt(amount, precision)


def get_accrued_interest(
	loan, posting_date, interest_type="Normal Interest", last_demand_date=None, loan_disbursement=None
):
	LoanInterestAccrual = DocType("Loan Interest Accrual")

	query = (
		frappe.qb.from_(LoanInterestAccrual)
		.select(fn.Sum(LoanInterestAccrual.interest_amount))
		.where(
			(LoanInterestAccrual.loan == loan)
			& (LoanInterestAccrual.docstatus == 1)
			& (LoanInterestAccrual.posting_date < posting_date)
			& (LoanInterestAccrual.interest_type == interest_type)
			# Imported accruals already have a matching imported demand.
			& (LoanInterestAccrual.is_imported == 0)
		)
	)

	if last_demand_date:
		query = query.where(LoanInterestAccrual.posting_date >= last_demand_date)

	if loan_disbursement:
		query = query.where(LoanInterestAccrual.loan_disbursement == loan_disbursement)

	accrued_interest = query.run()[0][0] or 0

	return flt(accrued_interest)


def get_unbooked_interest_for_bulk_loans(loans, posting_date):

	loan_demand_doc = frappe.qb.DocType("Loan Demand")
	query_get_last_demand_date_per_loan = (
		frappe.qb.from_(loan_demand_doc)
		.where(loan_demand_doc.docstatus == 1)
		.where(loan_demand_doc.demand_subtype == "Interest")
		.where(loan_demand_doc.demand_date <= posting_date)
		.where(loan_demand_doc.loan.isin(loans))
		.groupby(loan_demand_doc.loan)
		.select(
			loan_demand_doc.loan.as_("loan"), Max(loan_demand_doc.demand_date).as_("last_demand_date")
		)
	)

	loan_interest_accrual_doc = frappe.qb.DocType("Loan Interest Accrual")
	query_get_interest_amounts_for_all_loans = (
		frappe.qb.from_(loan_interest_accrual_doc)
		.join(query_get_last_demand_date_per_loan)
		.on(
			(loan_interest_accrual_doc.loan == query_get_last_demand_date_per_loan.loan)
			& (
				loan_interest_accrual_doc.posting_date >= query_get_last_demand_date_per_loan.last_demand_date
			)
		)
		.where(loan_interest_accrual_doc.interest_type == "Normal Interest")
		.where(loan_interest_accrual_doc.docstatus == 1)
		# Imported accruals already have a matching imported demand.
		.where(loan_interest_accrual_doc.is_imported == 0)
		.where(loan_interest_accrual_doc.posting_date < posting_date)
		.groupby(loan_interest_accrual_doc.loan)
		.select(
			loan_interest_accrual_doc.loan.as_("loan"),
			Sum(loan_interest_accrual_doc.interest_amount).as_("interest_amount"),
		)
	)
	result = query_get_interest_amounts_for_all_loans.run(as_dict=True)
	return {i.loan: i.interest_amount for i in result}


def get_net_paid_amount(loan):
	Loan = DocType("Loan")

	net_paid_amount = (
		frappe.qb.from_(Loan)
		.select(fn.Sum(Loan.total_amount_paid - Loan.refund_amount))
		.where(Loan.name == loan)
	).run()[0][0] or 0

	return net_paid_amount


BANK_RECONCILIATION_REPAYMENT_TYPES = (
	"Normal Repayment",
	"Advance Payment",
	"Pre Payment",
	"Loan Closure",
	"Partial Settlement",
	"Full Settlement",
	"Write Off Recovery",
	"Charge Payment",
)


@frappe.whitelist(methods=["POST"])
def create_loan_repayment_bts(
	bank_transaction_name: str,
	against_loan: str,
	repayment_type: str = "Normal Repayment",
	loan_disbursement: str | None = None,
	reference_number: str | None = None,
	reference_date: str | date | None = None,
	posting_date: str | date | datetime | None = None,
	mode_of_payment: str | None = None,
	cost_center: str | None = None,
	allow_edit: bool = False,
):
	"""Create a Loan Repayment for the unallocated amount of a Bank Transaction and reconcile it"""
	from erpnext.accounts.doctype.bank_reconciliation_tool.bank_reconciliation_tool import (
		reconcile_vouchers,
	)

	bank_transaction = frappe.get_doc("Bank Transaction", bank_transaction_name)
	bank_transaction.check_permission("write")

	if flt(bank_transaction.deposit) <= 0:
		frappe.throw(_("Loan Repayment can only be created against a deposit"))

	if flt(bank_transaction.unallocated_amount) <= 0:
		frappe.throw(_("Bank Transaction {0} is already fully reconciled").format(bank_transaction.name))

	bank_account = frappe.db.get_value(
		"Bank Account", bank_transaction.bank_account, ["account", "company"], as_dict=True
	)
	loan = frappe.db.get_value(
		"Loan",
		against_loan,
		["name", "company", "applicant_type", "applicant", "loan_product", "docstatus"],
		as_dict=True,
	)

	if not loan:
		frappe.throw(_("Loan {0} does not exist").format(against_loan), frappe.DoesNotExistError)

	if loan.docstatus != 1:
		frappe.throw(_("Loan {0} must be submitted").format(against_loan))

	if loan.company != bank_account.company:
		frappe.throw(
			_("Loan {0} does not belong to the company of Bank Account {1}").format(
				against_loan, bank_transaction.bank_account
			)
		)

	if bank_transaction.party_type and bank_transaction.party:
		if (bank_transaction.party_type, bank_transaction.party) != (loan.applicant_type, loan.applicant):
			frappe.throw(
				_("Bank Transaction {0} is from {1} {2}, not from the applicant of Loan {3}").format(
					bank_transaction.name, bank_transaction.party_type, bank_transaction.party, against_loan
				)
			)

	if repayment_type not in BANK_RECONCILIATION_REPAYMENT_TYPES:
		frappe.throw(_("Repayment Type {0} cannot be created from a Bank Transaction").format(repayment_type))

	if repayment_type == "Charge Payment" and not allow_edit:
		frappe.throw(
			_(
				"Charge Payment needs the charges to pay against. Use Edit in Full Page to select them before submitting."
			)
		)

	if loan_disbursement and not frappe.db.exists(
		"Loan Disbursement", {"name": loan_disbursement, "against_loan": against_loan, "docstatus": 1}
	):
		frappe.throw(
			_("Loan Disbursement {0} is not a submitted disbursement of Loan {1}").format(
				loan_disbursement, against_loan
			)
		)

	if mode_of_payment and not frappe.db.exists("Mode of Payment", mode_of_payment):
		frappe.throw(_("Mode of Payment {0} does not exist").format(mode_of_payment), frappe.DoesNotExistError)

	if cost_center and frappe.db.get_value("Cost Center", cost_center, "company") != loan.company:
		frappe.throw(_("Cost Center {0} does not belong to company {1}").format(cost_center, loan.company))

	if reference_number and len(reference_number) > 140:
		frappe.throw(_("Reference Number cannot be longer than 140 characters"))

	try:
		value_date = get_datetime(posting_date) if posting_date else get_datetime(bank_transaction.date)
		reference_date = getdate(reference_date) if reference_date else bank_transaction.date
	except (TypeError, ValueError):
		frappe.throw(_("Posting Date and Reference Date must be valid dates"))

	repayment = frappe.new_doc("Loan Repayment")
	repayment.update(
		{
			"against_loan": loan.name,
			"applicant_type": loan.applicant_type,
			"applicant": loan.applicant,
			"loan_product": loan.loan_product,
			"company": loan.company,
			"repayment_type": repayment_type,
			"loan_disbursement": loan_disbursement,
			"posting_date": get_datetime(),
			"value_date": value_date,
			"amount_paid": bank_transaction.unallocated_amount,
			"reference_number": reference_number or bank_transaction.reference_number,
			"reference_date": reference_date,
			"mode_of_payment": mode_of_payment,
			"bank_account": bank_transaction.bank_account,
			"payment_account": bank_account.account,
			"cost_center": cost_center,
		}
	)

	if allow_edit:
		return repayment

	repayment.insert()
	repayment.submit()

	if not bank_transaction.party:
		bank_transaction.party_type = loan.applicant_type
		bank_transaction.party = loan.applicant
		bank_transaction.save()

	return reconcile_vouchers(
		bank_transaction.name,
		[
			{
				"payment_doctype": "Loan Repayment",
				"payment_name": repayment.name,
				"amount": repayment.amount_paid,
			}
		],
		is_new_voucher=True,
	)


@frappe.whitelist(methods=["POST"])
def post_bulk_payments(data: str | list[dict]):
	frappe.has_permission("Loan Repayment", "create", throw=True)

	# sort data by loan and value date
	data = sorted(data, key=lambda x: (x["against_loan"], x["value_date"]))

	# check if the loans do exist in the system
	given_loans = {i["against_loan"] for i in data}
	existing_loans = frappe.db.get_all("Loan", {"name": ("in", given_loans)})

	existing_loans = {i.name for i in existing_loans}

	# if the loan does not exist, do not proceed further; just fail
	non_existent_loans = given_loans.difference(existing_loans)
	if non_existent_loans:
		frappe.local.response["http_status_code"] = 404
		return _("The following loans do not exist: {}").format(", ".join(non_existent_loans))

	# disbursements that are not submitted or do not exist should be not allowed
	# to go through
	given_disbursements = {i["loan_disbursement"] for i in data if "loan_disbursement" in i}
	submitted_disbursements = frappe.db.get_all(
		"Loan Disbursement", {"name": ("in", given_disbursements), "docstatus": 1}
	)
	submitted_disbursements = {i.name for i in submitted_disbursements}

	non_submitted_disbursements = given_disbursements.difference(submitted_disbursements)

	if non_submitted_disbursements:
		frappe.local.response["http_status_code"] = 404
		return _("The following disbursements do not exist or are not submitted: {}").format(
			", ".join(non_submitted_disbursements)
		)

	grouped_by_loan_and_loan_disbursement = group_by_loan_and_loan_disbursement(data)
	# custom hash best
	trace_id = random_string(10)

	if frappe.flags.in_test:
		bulk_repost(grouped_by_loan_and_loan_disbursement, trace_id)
	else:
		job = frappe.enqueue(
			bulk_repost,
			grouped_by_loan_and_loan_disbursement=grouped_by_loan_and_loan_disbursement,
			trace_id=trace_id,
		)
		return {"job_id": job.id, "trace_id": trace_id}


# grouping by disbursement because LoC loans exist
# and it is easier to rollback per disbursement
# than to rollback per loan
def group_by_loan_and_loan_disbursement(data):
	grouped_by_loan_and_dibsursement = {}
	for repayment in data:
		loan = repayment["against_loan"]
		disbursement = ""
		if "loan_disbursement" in repayment:
			disbursement = repayment["loan_disbursement"]

		grouped_by_loan_and_dibsursement.setdefault(loan, dict())
		grouped_by_loan_and_dibsursement[loan].setdefault(disbursement, [])
		grouped_by_loan_and_dibsursement[loan][disbursement].append(repayment)
	return grouped_by_loan_and_dibsursement


# Function that can be nicely enqueued
def bulk_repost(grouped_by_loan_and_loan_disbursement, trace_id):
	for loan, grouped_by_loan_disbursement in grouped_by_loan_and_loan_disbursement.items():
		# first and last dates for the overall loan for
		# demands and accrual processing and reposting
		from_date = None
		to_date = None
		for disbursement, rows in grouped_by_loan_disbursement.items():
			current_from_date = getdate(rows[0]["value_date"])
			current_to_date = getdate(rows[-1]["value_date"])

			if from_date:
				from_date = min(current_from_date, from_date)
			else:
				from_date = current_from_date

			if to_date:
				to_date = min(current_to_date, to_date)
			else:
				to_date = current_to_date

			bulk_repayment_log = frappe.new_doc("Bulk Repayment Log")
			bulk_repayment_log.loan = loan
			bulk_repayment_log.loan_disbursement = disbursement
			bulk_repayment_log.timestamp = frappe.utils.get_datetime()
			bulk_repayment_log.details = str(rows)
			bulk_repayment_log.trace_id = trace_id
			bulk_repayment_log.save()

			frappe.db.commit()  # nosemgrep

			try:
				# weird way to do things. Please suggest better ways
				payment, e = loan_and_loan_disbursement_wise_submit(
					loan, disbursement, rows, bulk_repayment_log.name
				)
				if e:
					raise e

				bulk_repayment_log.status = "Success"
			except Exception:
				frappe.db.rollback()
				traceback_per_loan = traceback.format_exc()

				bulk_repayment_log.traceback = traceback_per_loan
				bulk_repayment_log.status = "Failure"

				# track failing payment
				if payment:
					bulk_repayment_log.failed_repayment = str(payment)

			bulk_repayment_log.submit()
			# instant logging and save entire job being sabotaged by 1 failed repayment
			frappe.db.commit()  # nosemgrep

		post_bulk_submit_actions(loan, to_date, from_date)
		frappe.db.commit()  # nosemgrep


def loan_and_loan_disbursement_wise_submit(loan, disbursement, rows, bulk_repayment_log_name):
	rows = list(rows)
	for payment in rows:
		payment["doctype"] = "Loan Repayment"
		loan_repayment = frappe.get_doc(payment)
		loan_repayment.flags.from_bulk_payment = True
		loan_repayment.bulk_repayment_log = bulk_repayment_log_name

		try:
			loan_repayment.submit()

		# track failing payment
		except Exception as e:
			return payment, e
	return payment, None


def post_bulk_submit_actions(loan, to_date, from_date):
	from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
		process_daily_loan_demands,
	)
	from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
		process_loan_interest_accrual_for_loans,
	)

	process_daily_loan_demands(posting_date=to_date, loan=loan)
	process_loan_interest_accrual_for_loans(posting_date=to_date, loan=loan)

	repost = frappe.new_doc("Loan Repayment Repost")
	repost.loan = loan
	repost.repost_date = getdate(from_date)
	repost.cancel_future_accruals_and_demands = True
	repost.cancel_future_emi_demands = True
	repost.submit()


def process_pending_credit_notes():
	LR = frappe.qb.DocType("Loan Repayment")

	query = (
		frappe.qb.from_(LR)
		.select(LR.name)
		.where(
			(LR.repayment_type == "Charges Waiver")
			& (LR.docstatus == 1)
			& (LR.is_invoice_generated == 0)
		)
		.orderby(LR.creation)
		.limit(500)
	)

	pending_repayments = query.run(pluck=True)

	for name in pending_repayments:
		try:
			repayment = frappe.get_doc("Loan Repayment", name)

			base_amount_map = repayment.make_credit_note_for_charge_waivers()
			repayment.post_suspense_entries(base_amount_map=base_amount_map)

			frappe.db.set_value("Loan Repayment", name, "is_invoice_generated", 1, update_modified=False)

			frappe.db.commit()  # nosemgrep

		except Exception:
			frappe.log_error(
				frappe.get_traceback(),
				f"Credit Note Processing Failed for {name}"
			)

			frappe.db.rollback()

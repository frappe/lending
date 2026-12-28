# Copyright (c) 2024, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import DocType
from frappe.query_builder import functions as fn
from frappe.utils import add_days, add_months, cint, flt, get_first_day, get_last_day, getdate

from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
	validate_date_after_migrated_penalty,
)
from lending.loan_management.doctype.loan_repayment.loan_repayment import (
	calculate_amounts,
	get_pending_principal_amount,
)
from lending.loan_management.utils import update_repayment_schedule_demand_generated


class LoanRepaymentRepost(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from lending.loan_management.doctype.loan_repayment_repost_cancel_detail.loan_repayment_repost_cancel_detail import (
			LoanRepaymentRepostCancelDetail,
		)
		from lending.loan_management.doctype.loan_repayment_repost_detail.loan_repayment_repost_detail import (
			LoanRepaymentRepostDetail,
		)

		amended_from: DF.Link | None
		cancel_future_accruals_and_demands: DF.Check
		cancel_future_emi_demands: DF.Check
		clear_demand_allocation_before_repost: DF.Check
		delete_gl_entries: DF.Check
		entries_to_cancel: DF.Table[LoanRepaymentRepostCancelDetail]
		ignore_on_cancel_amount_update: DF.Check
		loan: DF.Link
		loan_disbursement: DF.Link | None
		repayment_entries: DF.Table[LoanRepaymentRepostDetail]
		repost_date: DF.Date
		status: DF.Literal["Draft", "Queued", "In Process", "Completed", "Cancelled"]
	# end: auto-generated types

	def validate(self):
		self.get_repayment_entries()
		self.validate_repost_date_after_restructure()
		validate_date_after_migrated_penalty(self.loan, self.repost_date, self.loan_disbursement)

	def validate_repost_date_after_restructure(self):
		restructure = get_last_restructure(self.loan)
		if restructure and getdate(self.repost_date) <= getdate(restructure.restructure_date):
			frappe.throw(
				_(
					"Repost Date must be after {0}, the date of Normal Restructure {1}. Payments made before a restructure cannot be posted again on the new schedule."
				).format(frappe.bold(getdate(restructure.restructure_date)), frappe.bold(restructure.name))
			)

	def get_repayment_entries(self):
		self.set("repayment_entries", [])
		filters = {
			"against_loan": self.loan,
			"docstatus": 1,
			"value_date": (">=", self.repost_date),
		}

		if self.loan_disbursement:
			filters["loan_disbursement"] = self.loan_disbursement

		entries = frappe.get_all(
			"Loan Repayment", filters, ["name", "value_date"], order_by="value_date desc, creation desc"
		)
		for entry in entries:
			self.append(
				"repayment_entries",
				{
					"loan_repayment": entry.name,
					"posting_date": entry.value_date,
				},
			)

	def submit(self):
		current_status = frappe.db.get_value(
			"Loan Repayment Repost", self.name, "status", for_update=True
		)
		if current_status in ("Queued", "In Process"):
			frappe.throw(
				_("This repost is already {0}. Wait for it to finish before submitting again.").format(
					current_status
				)
			)

		# Run long reposts (over 6 months) in the background to avoid request timeouts.
		if not frappe.flags.in_test and getdate(self.repost_date) < add_months(getdate(), -6):
			frappe.msgprint(
				_(
					"This repost covers more than 6 months and has been enqueued as a background job. "
					"Track its progress on the Status field. If it fails while processing, the system "
					"adds a comment with the error."
				)
			)
			self.db_set("status", "Queued")
			frappe.enqueue(
				process_loan_repayment_repost,
				queue="long",
				timeout=36000,
				enqueue_after_commit=True,
				repost=self.name,
			)
		else:
			self.db_set("status", "In Process")
			self._submit()

	def on_submit(self):
		# Reposting from a past date regenerates potentially hundreds of accruals, demands,
		# GL entries and Journal Entries in a single transaction.  Multiply the per-transaction
		# write limit (default 200 000) by 4 so large reposts don't hit TooManyWritesError.
		frappe.db.MAX_WRITES_PER_TRANSACTION *= 4

		self.db_set("status", "In Process")

		if self.clear_demand_allocation_before_repost:
			self.clear_demand_allocation()

		self.trigger_on_cancel_events()

		# cancel_demands() cancels potentially hundreds of existing demands/accruals.
		# Suppress realtime UI events here too, not just in trigger_on_submit_events
		# below, since no UI is watching during a repost either way.
		frappe.flags.on_repost = True
		self.cancel_demands()
		frappe.flags.on_repost = False

		self.trigger_on_submit_events()

		self.reconsolidate_gl()

		self.db_set("status", "Completed")

	def reconsolidate_gl(self):
		"""Enqueue reconsolidation for every month touched by this repost (delta, idempotent)."""
		company = frappe.db.get_value("Loan", self.loan, "company")
		start_date = frappe.db.get_value("Company", company, "loan_gl_consolidation_start_date")
		if not company or not start_date:
			return

		# No dedup here: run_consolidation_for_loan is idempotent per loan+month and locks the
		# loan row, so two overlapping reposts just serialize instead of double-posting. A job_id
		# dedup would silently drop a repost that needs to reach further back than the one already
		# queued, leaving those earlier months unconsolidated.
		frappe.enqueue(
			reconsolidate_gl_for_loan,
			queue="long",
			enqueue_after_commit=True,
			loan=self.loan,
			company=company,
			repost_date=self.repost_date,
			start_date=start_date,
		)

	def on_cancel(self):
		self.db_set("status", "Cancelled")

	def cancel_demands(self):
		from lending.loan_management.doctype.loan_demand.loan_demand import reverse_demands
		from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
			reverse_loan_interest_accruals,
		)

		if self.cancel_future_emi_demands:
			reverse_demands(
				self.loan, self.repost_date, demand_type="EMI", loan_disbursement=self.loan_disbursement
			)

		if self.cancel_future_accruals_and_demands:
			reverse_loan_interest_accruals(
				self.loan,
				self.repost_date,
				loan_disbursement=self.loan_disbursement,
			)
			reverse_demands(
				self.loan, self.repost_date, demand_type="Penalty", loan_disbursement=self.loan_disbursement
			)
			# Interest demands made for version 15 accruals of demand loans. Those accruals are cancelled
			# above and accrued again, so their interest is demanded again too.
			reverse_demands(
				self.loan,
				self.repost_date,
				demand_type="Normal",
				loan_disbursement=self.loan_disbursement,
				is_imported=1,
			)

	def clear_demand_allocation(self):
		demands = []

		for repayment in self.get("repayment_entries"):
			demands.extend(
				frappe.get_all(
					"Loan Repayment Detail",
					{
						"parent": repayment.loan_repayment,
					},
					pluck="loan_demand",
				)
			)

		demand_amount_map = frappe._dict(
			frappe.get_all(
				"Loan Demand",
				{
					"loan": self.loan,
					"docstatus": 1,
					"name": ("in", demands),
				},
				["name", "demand_amount"],
				as_list=1,
			)
		)

		for demand in demands:
			frappe.db.set_value(
				"Loan Demand",
				demand,
				{
					"paid_amount": 0,
					"waived_amount": 0,
					"outstanding_amount": demand_amount_map.get(demand, 0),
				},
			)

		for entry in self.get("repayment_entries"):
			repayment_doc = frappe.get_doc("Loan Repayment", entry.loan_repayment)
			for repayment_detail in repayment_doc.get("repayment_details"):
				frappe.delete_doc("Loan Repayment Detail", repayment_detail.name, force=1)

	def trigger_on_cancel_events(self):
		entries_to_cancel = [d.loan_repayment for d in self.get("entries_to_cancel")]
		for entry in self.get("repayment_entries"):
			repayment_doc = frappe.get_doc("Loan Repayment", entry.loan_repayment)
			if entry.loan_repayment in entries_to_cancel:
				repayment_doc.flags.ignore_links = True
				repayment_doc.flags.from_repost = True
				repayment_doc.flags.notify_update = False
				repayment_doc.cancel()
				repayment_doc.flags.from_repost = False
			else:
				repayment_doc.docstatus = 2

				repayment_doc.update_demands(cancel=1)
				repayment_doc.update_security_deposit_amount(cancel=1)

				if repayment_doc.repayment_type in ("Advance Payment", "Pre Payment"):
					repayment_doc.cancel_loan_restructure()

				if self.delete_gl_entries:
					frappe.db.sql(
						"DELETE FROM `tabGL Entry` WHERE voucher_type='Loan Repayment' AND voucher_no=%s",
						repayment_doc.name,
					)
				else:
					# cancel GL Entries
					repayment_doc.make_gl_entries(cancel=1)

				if (
					repayment_doc.pending_principal_amount > 0
					and repayment_doc.principal_amount_paid >= repayment_doc.pending_principal_amount
				):
					if repayment_doc.repayment_type not in (
						"Write Off Recovery",
						"Write Off Settlement",
						"Full Settlement",
					):
						frappe.db.set_value(
							"Loan",
							repayment_doc.against_loan,
							{"status": "Disbursed", "closure_date": None},
						)
					repayment_doc.update_repayment_schedule_status(cancel=1)

			LoanRepayment = DocType("Loan Repayment")

			totals_query = (
				frappe.qb.from_(LoanRepayment)
				.select(
					fn.Sum(LoanRepayment.principal_amount_paid).as_("total_principal_paid"),
					fn.Sum(LoanRepayment.amount_paid).as_("total_amount_paid"),
				)
				.where(
					(LoanRepayment.against_loan == self.loan)
					& (LoanRepayment.docstatus == 1)
					& (LoanRepayment.value_date < self.repost_date)
				)
			)
			totals = exclude_restructure_entries(totals_query, LoanRepayment, self.loan).run(as_dict=True)[0]
			restructured = get_restructured_totals(self.loan)

			frappe.db.set_value(
				"Loan",
				self.loan,
				{
					"total_principal_paid": flt(totals.total_principal_paid) - restructured.total_principal_paid,
					"total_amount_paid": flt(totals.total_amount_paid) - restructured.total_amount_paid,
					"excess_amount_paid": 0,
				},
			)

			loan_disbursement = self.loan_disbursement or repayment_doc.loan_disbursement
			if loan_disbursement:
				total_principal_paid = (
					frappe.qb.from_(LoanRepayment)
					.select(fn.Sum(LoanRepayment.principal_amount_paid))
					.where(
						(LoanRepayment.against_loan == self.loan)
						& (LoanRepayment.loan_disbursement == loan_disbursement)
						& (LoanRepayment.docstatus == 1)
						& (LoanRepayment.value_date < self.repost_date)
					)
				).run()[0][0] or 0

				frappe.db.set_value(
					"Loan Disbursement",
					loan_disbursement,
					"principal_amount_paid",
					flt(total_principal_paid),
				)

	def trigger_on_submit_events(self):
		from lending.loan_management.doctype.loan_repayment.loan_repayment import (
			update_installment_counts,
		)
		from lending.loan_management.doctype.loan_restructure.loan_restructure import (
			create_update_loan_reschedule,
		)
		from lending.loan_management.doctype.process_loan_classification.process_loan_classification import (
			create_process_loan_classification,
		)

		entries_to_cancel = [d.loan_repayment for d in self.get("entries_to_cancel")]

		precision = cint(frappe.db.get_default("currency_precision")) or 2

		is_written_off = frappe.db.get_value(
			"Loan Write Off",
			{
				"loan": self.loan,
				"docstatus": 1,
				"is_settlement_write_off": 0,
				"value_date": (">=", self.repost_date),
			},
		)

		if is_written_off:
			frappe.db.set_value("Loan", self.loan, "status", "Disbursed")

		if self.cancel_future_emi_demands:
			update_repayment_schedule_demand_generated(
				loan=self.loan,
				from_date=self.repost_date,
				demand_generated=0,
			)

		for entry in reversed(self.get("repayment_entries", [])):
			if entry.loan_repayment in entries_to_cancel:
				continue

			frappe.flags.on_repost = True

			frappe.get_doc(
				{
					"doctype": "Process Loan Demand",
					"loan": self.loan,
					"posting_date": entry.posting_date,
					"loan_disbursement": self.loan_disbursement,
				}
			).submit()

			frappe.get_doc(
				{
					"doctype": "Process Loan Interest Accrual",
					"loan": self.loan,
					"posting_date": add_days(entry.posting_date, -1),
					"loan_disbursement": self.loan_disbursement,
				}
			).submit()

			repayment_doc = frappe.get_doc("Loan Repayment", entry.loan_repayment)
			repayment_doc.flags.from_repost = True
			repayment_doc.flags.notify_update = False

			if repayment_doc.repayment_type == "Security Deposit Adjustment":
				is_security_deposit_adjustment = True
			else:
				is_security_deposit_adjustment = False

			for _entry in repayment_doc.get("repayment_details"):
				frappe.delete_doc("Loan Repayment Detail", _entry.name, force=1)

			repayment_doc.docstatus = 1
			repayment_doc.set("pending_principal_amount", 0)
			repayment_doc.set("excess_amount", 0)

			charges = []
			if repayment_doc.get("payable_charges") and repayment_doc.repayment_type == "Charge Payment":
				charges = [d.get("charge_code") for d in repayment_doc.get("payable_charges")]
			else:
				for d in repayment_doc.get("payable_charges"):
					frappe.delete_doc("Loan Repayment Charge", d.name, force=1)

			amounts = calculate_amounts(
				repayment_doc.against_loan,
				repayment_doc.value_date,
				payment_type=repayment_doc.repayment_type,
				charges=charges,
				loan_disbursement=repayment_doc.loan_disbursement,
				for_update=True,
			)
			repayment_doc.set_missing_values(amounts)

			loan = frappe.get_doc("Loan", repayment_doc.against_loan)
			pending_principal_amount = get_pending_principal_amount(
				loan, loan_disbursement=self.loan_disbursement
			)

			if is_written_off and repayment_doc.is_write_off_waiver:
				if repayment_doc.repayment_type == "Interest Waiver":
					repayment_doc.db_set(
						"amount_paid", amounts.get("interest_amount", 0) + amounts.get("unbooked_interest", 0)
					)

			repayment_doc.set("pending_principal_amount", flt(pending_principal_amount, precision))
			repayment_doc.run_method("before_validate")

			if is_security_deposit_adjustment:
				repayment_doc.repayment_type = "Security Deposit Adjustment"

			repayment_doc.allocate_amounts(amounts)

			if repayment_doc.repayment_type in ("Advance Payment", "Pre Payment") and (
				not repayment_doc.principal_amount_paid >= repayment_doc.pending_principal_amount
			):
				create_update_loan_reschedule(
					repayment_doc.against_loan,
					repayment_doc.value_date,
					repayment_doc.name,
					repayment_doc.repayment_type,
					repayment_doc.principal_amount_paid,
					repayment_doc.unbooked_interest_paid,
					loan_disbursement=repayment_doc.loan_disbursement,
				)

				repayment_doc.reverse_future_accruals_and_demands()
				repayment_doc.process_reschedule()

			if repayment_doc.repayment_type not in ("Advance Payment", "Pre Payment") or (
				repayment_doc.principal_amount_paid >= repayment_doc.pending_principal_amount
			):
				repayment_doc.book_interest_accrued_not_demanded()
				if repayment_doc.is_term_loan:
					repayment_doc.book_pending_principal()

			# Run on_submit events
			repayment_doc.update_paid_amounts()
			repayment_doc.handle_auto_demand_write_off()
			repayment_doc.update_demands()
			repayment_doc.update_security_deposit_amount()
			repayment_doc.db_update_all()
			repayment_doc.make_gl_entries()

			update_installment_counts(self.loan)

			if repayment_doc.repayment_type == "Full Settlement":
				loan_write_off = frappe.db.get_value(
					"Loan Write Off",
					{"loan": self.loan, "docstatus": 1, "is_settlement_write_off": 1},
					["name", "write_off_amount"],
					as_dict=1,
				)

				if loan_write_off:
					write_off_amount = flt(
						repayment_doc.payable_principal_amount - repayment_doc.principal_amount_paid, 2
					)
					if flt(loan_write_off.write_off_amount, 2) != write_off_amount:
						doc = frappe.get_doc("Loan Write Off", loan_write_off.name)
						doc.flags.from_repost = True
						doc.make_gl_entries(cancel=1)

						frappe.db.set_value(
							"Loan Write Off", loan_write_off.name, "write_off_amount", write_off_amount
						)
						doc.load_from_db()
						doc.make_gl_entries()

					frappe.db.set_value("Loan", self.loan, "written_off_amount", write_off_amount)

			repayment_doc.flags.from_repost = False
			frappe.flags.on_repost = False

		if is_written_off:
			frappe.db.set_value("Loan", self.loan, "status", "Written Off")

		if self.loan_disbursement:
			LoanRepayment = DocType("Loan Repayment")

			filters = (LoanRepayment.against_loan == self.loan) & (LoanRepayment.docstatus == 1)

			total_principal_paid_query = (
				frappe.qb.from_(LoanRepayment)
				.select(fn.Sum(LoanRepayment.principal_amount_paid))
				.where(filters)
			)
			total_principal_paid = flt(
				exclude_restructure_entries(total_principal_paid_query, LoanRepayment, self.loan).run()[0][0]
			) - get_restructured_totals(self.loan).total_principal_paid

			frappe.db.set_value(
				"Loan",
				self.loan,
				"total_principal_paid",
				flt(total_principal_paid),
			)

		frappe.get_doc(
			{
				"doctype": "Process Loan Interest Accrual",
				"loan": self.loan,
				"posting_date": add_days(getdate(), -1),
				"loan_disbursement": self.loan_disbursement,
			}
		).submit()

		frappe.get_doc(
			{
				"doctype": "Process Loan Demand",
				"loan": self.loan,
				"posting_date": getdate(),
				"loan_disbursement": self.loan_disbursement,
			}
		).submit()

		loan = frappe.db.get_value("Loan", self.loan, "status")
		if loan == "Closed":
			create_process_loan_classification(
				posting_date=self.repost_date,
				loan=self.loan,
				loan_disbursement=self.loan_disbursement,
			)


def get_normal_restructures(loan):
	return frappe.get_all(
		"Loan Restructure",
		{"loan": loan, "docstatus": 1, "status": "Approved", "restructure_type": "Normal Restructure"},
		["name", "restructure_date", "total_principal_paid", "total_amount_paid"],
		order_by="restructure_date desc",
	)


def get_last_restructure(loan):
	restructures = get_normal_restructures(loan)
	return restructures[0] if restructures else None


def get_restructured_totals(loan):
	# A Normal Restructure moves the paid amounts it saw into the new loan amount and resets the loan totals.
	restructures = get_normal_restructures(loan)
	return frappe._dict(
		total_principal_paid=sum(flt(d.total_principal_paid) for d in restructures),
		total_amount_paid=sum(flt(d.total_amount_paid) for d in restructures),
	)


def exclude_restructure_entries(query, loan_repayment, loan):
	restructures = [d.name for d in get_normal_restructures(loan)]
	if restructures:
		query = query.where(fn.Coalesce(loan_repayment.loan_restructure, "").notin(restructures))

	return query


def process_loan_repayment_repost(repost):
	doc = frappe.get_doc("Loan Repayment Repost", repost)
	try:
		doc._submit()
	except Exception:
		frappe.db.rollback()
		# If the repost is already submitted (e.g. a duplicate job ran it), do not reset the
		# status - that would overwrite a completed repost with Draft.
		if frappe.db.get_value("Loan Repayment Repost", repost, "docstatus") == 1:
			return
		doc.db_set("status", "Draft")
		doc.add_comment(
			"Comment",
			_("The repost did not finish and has been reset to Draft:") + f"<br>{frappe.get_traceback()}",
		)
		frappe.db.commit()
		raise


def reconsolidate_gl_for_loan(loan, company, repost_date, start_date):
	"""Settle every month from repost_date to today via a delta voucher."""
	from lending.loan_management.doctype.process_loan_accounting.process_loan_accounting import (
		run_consolidation_for_loan,
	)

	month_end = get_last_day(max(getdate(repost_date), get_first_day(getdate(start_date))))
	last_month_end = get_last_day(getdate())
	while getdate(month_end) <= getdate(last_month_end):
		run_consolidation_for_loan(loan, month_end, company=company)
		# Commit per month so a later failure doesn't roll back earlier months in this long loop.
		frappe.db.commit()  # nosemgrep
		month_end = get_last_day(add_days(month_end, 1))

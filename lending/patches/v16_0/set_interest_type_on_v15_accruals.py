import frappe
from frappe.query_builder.terms import SubQuery


def execute():
	"""Version 15 accruals have no interest type, so version 16 did not find them and accrued
	the interest again from the disbursement date. Version 16 always sets it, so only version 15
	accruals are changed."""
	LIA = frappe.qb.DocType("Loan Interest Accrual")

	# Imported, as version 15 already booked their interest as due, so it is not counted again
	(
		frappe.qb.update(LIA)
		.set(LIA.interest_type, "Normal Interest")
		.set(LIA.is_imported, 1)
		.where(LIA.docstatus > 0)
		.where(LIA.interest_type.isnull() | (LIA.interest_type == ""))
		.run()
	)

	if frappe.db.has_column("Loan Interest Accrual", "repayment_schedule_name"):
		link_schedules()


def link_schedules():
	"""Accruals made for a Loan Demand look up the last accrual of the demand's disbursement.
	One update for all rows, as a big site can have millions of version 15 accruals."""
	LIA = frappe.qb.DocType("Loan Interest Accrual")
	RS = frappe.qb.DocType("Repayment Schedule")
	LRS = frappe.qb.DocType("Loan Repayment Schedule")

	schedule = frappe.qb.from_(RS).select(RS.parent).where(RS.name == LIA.repayment_schedule_name)
	disbursement = (
		frappe.qb.from_(LRS)
		.inner_join(RS)
		.on(RS.parent == LRS.name)
		.select(LRS.loan_disbursement)
		.where(RS.name == LIA.repayment_schedule_name)
	)

	(
		frappe.qb.update(LIA)
		.set(LIA.loan_repayment_schedule, SubQuery(schedule))
		.set(LIA.loan_disbursement, SubQuery(disbursement))
		.where(LIA.repayment_schedule_name.isnotnull() & (LIA.repayment_schedule_name != ""))
		.where(LIA.loan_repayment_schedule.isnull() | (LIA.loan_repayment_schedule == ""))
		.run()
	)

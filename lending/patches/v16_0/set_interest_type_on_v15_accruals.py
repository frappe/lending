import frappe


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
	"""Accruals made for a Loan Demand look up the last accrual of the demand's disbursement"""
	LIA = frappe.qb.DocType("Loan Interest Accrual")
	RS = frappe.qb.DocType("Repayment Schedule")
	LRS = frappe.qb.DocType("Loan Repayment Schedule")

	rows = (
		frappe.qb.from_(LIA)
		.inner_join(RS)
		.on(RS.name == LIA.repayment_schedule_name)
		.inner_join(LRS)
		.on(LRS.name == RS.parent)
		.select(LIA.name, LRS.name.as_("schedule"), LRS.loan_disbursement)
		.where(LIA.loan_repayment_schedule.isnull() | (LIA.loan_repayment_schedule == ""))
		.run(as_dict=True)
	)

	by_schedule = {}
	for row in rows:
		by_schedule.setdefault((row.schedule, row.loan_disbursement), []).append(row.name)

	for (schedule, disbursement), names in by_schedule.items():
		(
			frappe.qb.update(LIA)
			.set(LIA.loan_repayment_schedule, schedule)
			.set(LIA.loan_disbursement, disbursement)
			.where(LIA.name.isin(names))
			.run()
		)

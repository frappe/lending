from collections import defaultdict

import frappe
from frappe.query_builder.functions import Max
from frappe.utils import flt

from lending.loan_management.doctype.loan_demand.loan_demand import create_loan_demand
from lending.loan_management.doctype.loan_repayment.loan_repayment import update_installment_counts

OPEN_LOAN_STATUSES = ("Disbursed", "Partially Disbursed", "Active")
WAIVER_TYPES = ("Interest Waiver", "Penalty Waiver", "Charges Waiver")

# demand subtype -> (amount column on the version 15 accrual, paid column on its repayment detail)
COMPONENTS = {
	"Interest": ("interest_amount", "paid_interest_amount"),
	"Principal": ("payable_principal_amount", "paid_principal_amount"),
}


def execute():
	"""Version 16 reads dues only from Loan Demand, so installments accrued in version 15
	had no demand and their unpaid dues were lost after migrate."""
	if not has_v15_accrual_columns():
		return

	accruals = get_v15_accruals()

	for loan in sorted({row.loan for row in accruals}):
		make_demands_for_loan(loan, [row for row in accruals if row.loan == loan])


def has_v15_accrual_columns():
	"""Only sites that ran version 15 still have the old accrual columns"""
	return frappe.db.has_column("Loan Interest Accrual", "repayment_schedule_name")


def get_v15_accruals():
	"""Version 15 accruals that still have no Loan Demand"""
	accruals = query_v15_accruals()
	rows_with_demand = get_rows_with_demand({row.loan for row in accruals})
	return [row for row in accruals if row.schedule_row not in rows_with_demand]


def query_v15_accruals():
	"""Version 15 accruals of installments on the current schedule of open loans"""
	LIA = frappe.qb.DocType("Loan Interest Accrual")
	RS = frappe.qb.DocType("Repayment Schedule")
	LRS = frappe.qb.DocType("Loan Repayment Schedule")
	Loan = frappe.qb.DocType("Loan")

	return (
		frappe.qb.from_(LIA)
		.inner_join(RS)
		.on(RS.name == LIA.repayment_schedule_name)
		.inner_join(LRS)
		.on(LRS.name == RS.parent)
		.inner_join(Loan)
		.on(Loan.name == LIA.loan)
		.select(
			LIA.name,
			LIA.loan,
			LIA.interest_amount,
			LIA.payable_principal_amount,
			RS.name.as_("schedule_row"),
			RS.payment_date,
			LRS.name.as_("schedule"),
			LRS.loan_disbursement,
		)
		.where(LIA.docstatus == 1)
		.where(LRS.docstatus == 1)
		.where(LRS.status == "Active")
		.where(Loan.docstatus == 1)
		.where(Loan.status.isin(OPEN_LOAN_STATUSES))
		.orderby(LIA.loan)
		.orderby(RS.payment_date)
		.run(as_dict=True)
	)


def get_rows_with_demand(loans):
	if not loans:
		return set()

	return set(
		frappe.get_all(
			"Loan Demand",
			filters={"loan": ("in", list(loans)), "docstatus": 1, "repayment_schedule_detail": ("is", "set")},
			pluck="repayment_schedule_detail",
		)
	)


def get_v15_payments(loan, accruals):
	"""Version 15 repayment rows that paid these accruals and are not linked to a demand yet"""
	LRD = frappe.qb.DocType("Loan Repayment Detail")
	LR = frappe.qb.DocType("Loan Repayment")

	return (
		frappe.qb.from_(LRD)
		.inner_join(LR)
		.on(LR.name == LRD.parent)
		.select(
			LRD.name,
			LRD.parent,
			LRD.loan_interest_accrual,
			LRD.paid_interest_amount,
			LRD.paid_principal_amount,
			LR.repayment_type,
		)
		.where(LR.against_loan == loan)
		.where(LR.docstatus == 1)
		.where(LRD.loan_interest_accrual.isin(accruals))
		.where(LRD.loan_demand.isnull() | (LRD.loan_demand == ""))
		.run(as_dict=True)
	)


def make_demands_for_loan(loan, accruals, demand_type="EMI"):
	"""One loan at a time, so a bad loan is logged and does not stop the others"""
	frappe.db.savepoint("v15_demands")

	try:
		payments = defaultdict(list)
		for payment in get_v15_payments(loan, [row.name for row in accruals]):
			payments[payment.loan_interest_accrual].append(payment)

		for row in accruals:
			row_payments = payments[row.name]
			demands = {
				subtype: make_demand(row, subtype, row_payments, demand_type)
				for subtype in COMPONENTS
				if flt(row.get(COMPONENTS[subtype][0]))
			}
			link_payments_to_demands(row_payments, demands, demand_type)

		update_installment_counts(loan)
	except Exception:
		frappe.db.rollback(save_point="v15_demands")
		frappe.log_error(
			title="Could not make Loan Demands for version 15 installments",
			reference_doctype="Loan",
			reference_name=loan,
		)


def make_demand(row, demand_subtype, payments, demand_type):
	"""Imported, as version 15 already posted the GL. Paid amounts come from submitted repayments,
	as version 15 could leave a stale paid amount on the accrual after a cancel."""
	precision = frappe.get_precision("Loan Demand", "demand_amount")
	amount_field, paid_field = COMPONENTS[demand_subtype]

	amount = flt(row.get(amount_field), precision)
	waived = min(sum_paid(payments, paid_field, waiver=True), amount)
	paid = min(sum_paid(payments, paid_field, waiver=False), amount - waived)

	demand = create_loan_demand(
		row.loan,
		row.payment_date,
		demand_type,
		demand_subtype,
		amount,
		loan_repayment_schedule=row.schedule,
		loan_disbursement=row.loan_disbursement,
		repayment_schedule_detail=row.schedule_row,
		paid_amount=paid,
		is_imported=True,
	)

	if waived:
		frappe.db.set_value(
			"Loan Demand", demand, {"waived_amount": waived, "outstanding_amount": amount - paid - waived}
		)

	return demand


def sum_paid(payments, paid_field, waiver):
	precision = frappe.get_precision("Loan Demand", "paid_amount")
	return flt(
		sum(flt(p.get(paid_field)) for p in payments if (p.repayment_type in WAIVER_TYPES) == waiver),
		precision,
	)


def link_payments_to_demands(payments, demands, demand_type):
	"""A version 15 row paid interest and principal together, version 16 needs one row per demand"""
	for payment in payments:
		parts = [
			(subtype, flt(payment.get(paid_field)))
			for subtype, (_, paid_field) in COMPONENTS.items()
			if flt(payment.get(paid_field)) and demands.get(subtype)
		]

		for idx, (subtype, paid_amount) in enumerate(parts):
			values = {
				"loan_demand": demands[subtype],
				"paid_amount": paid_amount,
				"demand_type": demand_type,
				"demand_subtype": subtype,
			}

			if idx == 0:
				frappe.db.set_value("Loan Repayment Detail", payment.name, values, update_modified=False)
			else:
				add_repayment_detail(payment.parent, values)


def add_repayment_detail(repayment, values):
	LRD = frappe.qb.DocType("Loan Repayment Detail")
	last_idx = (
		frappe.qb.from_(LRD)
		.select(Max(LRD.idx))
		.where(LRD.parent == repayment)
		.where(LRD.parenttype == "Loan Repayment")
		.run()[0][0]
	)

	frappe.get_doc(
		{
			"doctype": "Loan Repayment Detail",
			"parent": repayment,
			"parenttype": "Loan Repayment",
			"parentfield": "repayment_details",
			"idx": (last_idx or 0) + 1,
			"docstatus": 1,
			**values,
		}
	).db_insert()

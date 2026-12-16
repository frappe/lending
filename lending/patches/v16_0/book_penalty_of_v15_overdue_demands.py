from pypika.terms import ExistsCriterion

import frappe
from frappe.query_builder.functions import Round
from frappe.utils import add_days, cint, getdate

from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
	calculate_penal_interest_for_loans,
)
from lending.patches.v16_0.create_demands_for_v15_accrued_installments import (
	has_v15_accrual_columns,
)


def execute():
	"""Version 15 had no daily penalty, so the first night after migrate booked one penalty entry
	per day for each overdue installment, which took hours. Book the days till yesterday as one
	entry per installment, the night run goes on from today."""
	if not has_v15_accrual_columns():
		return

	posting_date = add_days(getdate(), -1)
	for loan in get_v15_overdue_loans(posting_date):
		# a loan that fails, like on a setup error, is left to the night run
		frappe.db.savepoint("v15_penalty")
		try:
			calculate_penal_interest_for_loans(
				loan, loan.freeze_date or posting_date, accrual_type="Regular", one_entry_per_demand=True
			)
		except Exception:
			frappe.db.rollback(save_point="v15_penalty")
			frappe.log_error(
				title="Penalty of version 15 overdue demands",
				reference_doctype="Loan",
				reference_name=loan.name,
			)


def get_v15_overdue_loans(posting_date):
	"""Open loans with unpaid version 15 installments and no penalty booked yet"""
	precision = cint(frappe.db.get_default("currency_precision")) or 2
	Loan = frappe.qb.DocType("Loan")
	LoanDemand = frappe.qb.DocType("Loan Demand")
	LoanInterestAccrual = frappe.qb.DocType("Loan Interest Accrual")

	penal_accruals = (
		frappe.qb.from_(LoanInterestAccrual)
		.select(LoanInterestAccrual.name)
		.where(LoanInterestAccrual.loan == Loan.name)
		.where(LoanInterestAccrual.interest_type == "Penal Interest")
		.where(LoanInterestAccrual.docstatus == 1)
	)

	# same loan filters as the night run in make_accrual_interest_entry_for_loans
	return (
		frappe.qb.from_(Loan)
		.join(LoanDemand)
		.on(LoanDemand.loan == Loan.name)
		.select(
			Loan.name,
			Loan.company,
			Loan.status,
			Loan.loan_product,
			Loan.freeze_date,
			Loan.penalty_charges_rate,
			Loan.rate_of_interest,
		)
		.distinct()
		.where(Loan.docstatus == 1)
		.where(Loan.status.isin(["Disbursed", "Partially Disbursed", "Active", "Written Off"]))
		.where((Loan.excess_amount_paid <= 0) | (Loan.repayment_schedule_type == "Line of Credit"))
		.where((Loan.loan_product.isnotnull()) & (Loan.loan_product != ""))
		.where(LoanDemand.docstatus == 1)
		.where(LoanDemand.is_imported == 1)
		.where(LoanDemand.demand_type == "EMI")
		.where(LoanDemand.demand_date <= posting_date)
		.where(Round(LoanDemand.outstanding_amount, precision) > 0)
		.where(ExistsCriterion(penal_accruals).negate())
		.orderby(Loan.name)
		.run(as_dict=True)
	)

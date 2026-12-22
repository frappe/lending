import frappe
from frappe.query_builder.custom import ConstantColumn
from frappe.query_builder.functions import Coalesce, Date, Max, Min, Sum
from frappe.utils import add_days, cint, flt, getdate

import erpnext

# Bank screens pick loan entries by the posting date of their bank GL entry, like Payment Entry. For a
# disbursement made before version 16, that is the Disbursement Date, not the Posting Date.


def get_payment_entries_for_bank_clearance(
	from_date, to_date, account, bank_account, include_reconciled_entries, include_pos_transactions
):
	loan_disbursement = frappe.qb.DocType("Loan Disbursement")
	posting_date = get_ld_bank_posting_date(loan_disbursement, account)

	query = (
		frappe.qb.from_(loan_disbursement)
		.select(
			ConstantColumn("Loan Disbursement").as_("payment_document"),
			loan_disbursement.name.as_("payment_entry"),
			get_ld_bank_amount(loan_disbursement, account).as_("credit"),
			ConstantColumn(0).as_("debit"),
			loan_disbursement.reference_number.as_("cheque_number"),
			loan_disbursement.reference_date.as_("cheque_date"),
			loan_disbursement.clearance_date.as_("clearance_date"),
			posting_date.as_("posting_date"),
			loan_disbursement.applicant.as_("against_account"),
		)
		.where(loan_disbursement.docstatus == 1)
		.where(get_ld_date_filter(loan_disbursement, posting_date, from_date, to_date))
		.where(loan_disbursement.disbursement_account == account)
		.orderby(loan_disbursement.posting_date)
		.orderby(loan_disbursement.name, order=frappe.qb.desc)
	)

	if not include_reconciled_entries:
		query = query.where(loan_disbursement.clearance_date.isnull())

	loan_disbursements = query.run(as_dict=1)

	loan_repayment = frappe.qb.DocType("Loan Repayment")

	query = (
		frappe.qb.from_(loan_repayment)
		.select(
			ConstantColumn("Loan Repayment").as_("payment_document"),
			loan_repayment.name.as_("payment_entry"),
			loan_repayment.amount_paid.as_("debit"),
			ConstantColumn(0).as_("credit"),
			loan_repayment.reference_number.as_("cheque_number"),
			loan_repayment.reference_date.as_("cheque_date"),
			loan_repayment.clearance_date.as_("clearance_date"),
			loan_repayment.applicant.as_("against_account"),
			Date(loan_repayment.posting_date).as_("posting_date"),
		)
		.where(loan_repayment.docstatus == 1)
		.where(get_date_filter(loan_repayment.posting_date, from_date, to_date))
		.where(loan_repayment.payment_account == account)
		.orderby(loan_repayment.posting_date)
		.orderby(loan_repayment.name, order=frappe.qb.desc)
	)

	if not include_reconciled_entries:
		query = query.where(loan_repayment.clearance_date.isnull())

	if frappe.db.has_column("Loan Repayment", "repay_from_salary"):
		query = query.where(loan_repayment.repay_from_salary == 0)

	loan_repayments = query.run(as_dict=True)

	return list(loan_disbursements) + list(loan_repayments)


def get_matching_queries(
	bank_account,
	company,
	transaction,
	document_types,
	exact_match,
	account_from_to,
	from_date,
	to_date,
	filter_by_reference_date,
	from_reference_date,
	to_reference_date,
	common_filters=None,
):
	queries = []
	date_filters = frappe._dict(
		from_date=from_date,
		to_date=to_date,
		filter_by_reference_date=filter_by_reference_date,
		from_reference_date=from_reference_date,
		to_reference_date=to_reference_date,
	)

	if transaction.withdrawal > 0.0 and "loan_disbursement" in document_types:
		queries.append(get_ld_matching_query(bank_account, exact_match, transaction, date_filters))

	if transaction.deposit > 0.0 and "loan_repayment" in document_types:
		queries.append(get_lr_matching_query(bank_account, exact_match, transaction, date_filters))

	return queries


def get_ld_matching_query(bank_account, exact_match, transaction, date_filters=None):
	loan_disbursement = frappe.qb.DocType("Loan Disbursement")

	matching_reference = loan_disbursement.reference_number == transaction.get("reference_number")
	ref_rank = frappe.qb.terms.Case().when(matching_reference, 1).else_(0)

	matching_party = (
		(loan_disbursement.applicant_type == transaction.party_type)
		& (loan_disbursement.applicant == transaction.party)
		& loan_disbursement.applicant.isnotnull()
	)
	party_rank = frappe.qb.terms.Case().when(matching_party, 1).else_(0)

	company = frappe.qb.DocType("Company")
	paid_amount = get_ld_bank_amount(loan_disbursement, bank_account)
	posting_date = get_ld_bank_posting_date(loan_disbursement, bank_account)

	# Column names follow ERPNext's matching queries (paid_amount, reference_no, party,
	# party_type, posting_date, currency): the Bank Reconciliation Tool reads them by name.
	query = (
		frappe.qb.from_(loan_disbursement)
		.left_join(company)
		.on(company.name == loan_disbursement.company)
		.select(
			(ref_rank + party_rank + 1).as_("rank"),
			ConstantColumn("Loan Disbursement").as_("doctype"),
			loan_disbursement.name,
			paid_amount.as_("paid_amount"),
			loan_disbursement.reference_number.as_("reference_no"),
			loan_disbursement.reference_date,
			loan_disbursement.applicant.as_("party"),
			loan_disbursement.applicant_type.as_("party_type"),
			posting_date.as_("posting_date"),
			company.default_currency.as_("currency"),
		)
		.where(loan_disbursement.docstatus == 1)
		.where(loan_disbursement.clearance_date.isnull())
		.where(loan_disbursement.disbursement_account == bank_account)
	)

	date_filter = get_voucher_date_filter(loan_disbursement, posting_date, date_filters)
	if date_filter:
		query = query.where(date_filter)

	if exact_match:
		query = query.where(paid_amount == transaction.unallocated_amount)
	else:
		query = query.where(paid_amount > 0.0)

	return query


def get_lr_matching_query(bank_account, exact_match, transaction, date_filters=None):
	loan_repayment = frappe.qb.DocType("Loan Repayment")

	matching_reference = loan_repayment.reference_number == transaction.get("reference_number")
	ref_rank = frappe.qb.terms.Case().when(matching_reference, 1).else_(0)

	matching_party = (
		(loan_repayment.applicant_type == transaction.party_type)
		& (loan_repayment.applicant == transaction.party)
		& loan_repayment.applicant.isnotnull()
	)
	party_rank = frappe.qb.terms.Case().when(matching_party, 1).else_(0)

	company = frappe.qb.DocType("Company")

	# Column names follow ERPNext's matching queries, see get_ld_matching_query.
	query = (
		frappe.qb.from_(loan_repayment)
		.left_join(company)
		.on(company.name == loan_repayment.company)
		.select(
			(ref_rank + party_rank + 1).as_("rank"),
			ConstantColumn("Loan Repayment").as_("doctype"),
			loan_repayment.name,
			loan_repayment.amount_paid.as_("paid_amount"),
			loan_repayment.reference_number.as_("reference_no"),
			loan_repayment.reference_date,
			loan_repayment.applicant.as_("party"),
			loan_repayment.applicant_type.as_("party_type"),
			Date(loan_repayment.posting_date).as_("posting_date"),
			company.default_currency.as_("currency"),
		)
		.where(loan_repayment.docstatus == 1)
		.where(loan_repayment.clearance_date.isnull())
		.where(loan_repayment.payment_account == bank_account)
	)

	date_filter = get_voucher_date_filter(loan_repayment, loan_repayment.posting_date, date_filters)
	if date_filter:
		query = query.where(date_filter)

	if frappe.db.has_column("Loan Repayment", "repay_from_salary"):
		query = query.where((loan_repayment.repay_from_salary == 0))

	if exact_match:
		query = query.where(loan_repayment.amount_paid == transaction.unallocated_amount)
	else:
		query = query.where(loan_repayment.amount_paid > 0.0)

	return query


def get_entries_for_bank_clearance_summary(filters):
	loan_disbursement = frappe.qb.DocType("Loan Disbursement")
	posting_date = get_ld_bank_posting_date(loan_disbursement, filters["account"])

	query = (
		frappe.qb.from_(loan_disbursement)
		.select(
			ConstantColumn("Loan Disbursement").as_("payment_document_type"),
			loan_disbursement.name.as_("payment_entry"),
			posting_date.as_("posting_date"),
			loan_disbursement.reference_number.as_("cheque_no"),
			loan_disbursement.clearance_date.as_("clearance_date"),
			loan_disbursement.applicant.as_("against"),
			(-get_ld_bank_amount(loan_disbursement, filters["account"])).as_("amount"),
		)
		.where(loan_disbursement.docstatus == 1)
		.where(get_ld_date_filter(loan_disbursement, posting_date, filters["from_date"], filters["to_date"]))
		.where(loan_disbursement.disbursement_account == filters["account"])
		.orderby(loan_disbursement.posting_date, order=frappe.qb.desc)
		.orderby(loan_disbursement.name, order=frappe.qb.desc)
	)

	loan_disbursements = query.run(as_list=1)

	loan_repayment = frappe.qb.DocType("Loan Repayment")

	query = (
		frappe.qb.from_(loan_repayment)
		.select(
			ConstantColumn("Loan Repayment").as_("payment_document_type"),
			loan_repayment.name.as_("payment_entry"),
			Date(loan_repayment.posting_date).as_("posting_date"),
			loan_repayment.reference_number.as_("cheque_no"),
			loan_repayment.clearance_date.as_("clearance_date"),
			loan_repayment.applicant.as_("against"),
			loan_repayment.amount_paid.as_("amount"),
		)
		.where(loan_repayment.docstatus == 1)
		.where(get_date_filter(loan_repayment.posting_date, filters["from_date"], filters["to_date"]))
		.where(loan_repayment.payment_account == filters["account"])
		.orderby(loan_repayment.posting_date, order=frappe.qb.desc)
		.orderby(loan_repayment.name, order=frappe.qb.desc)
	)

	if frappe.db.has_column("Loan Repayment", "repay_from_salary"):
		query = query.where(loan_repayment.repay_from_salary == 0)

	loan_repayments = query.run(as_list=1)

	return loan_disbursements + loan_repayments


def get_entries_for_bank_reconciliation_statement(filters):
	"""Loan entries in the GL by the report date but not cleared by the bank yet."""
	report_date = getdate(filters.get("report_date"))
	gl_entry = frappe.qb.DocType("GL Entry")
	entries = []

	for doctype in ("Loan Disbursement", "Loan Repayment"):
		loan_doc = frappe.qb.DocType(doctype)
		query = (
			get_loan_bank_gl_query(doctype, filters.get("account"))
			.select(
				ConstantColumn(doctype).as_("payment_document"),
				loan_doc.name.as_("payment_entry"),
				loan_doc.reference_number.as_("reference_no"),
				loan_doc.reference_date.as_("ref_date"),
				Sum(gl_entry.debit_in_account_currency).as_("debit"),
				Sum(gl_entry.credit_in_account_currency).as_("credit"),
				Max(gl_entry.posting_date).as_("posting_date"),
			)
			.where(gl_entry.posting_date <= report_date)
			.where(Coalesce(loan_doc.clearance_date, "4000-01-01") > report_date)
			.groupby(loan_doc.name)
		)
		entries.extend(query.run(as_dict=True))

	return entries


def get_amounts_not_reflected_in_system_for_bank_reconciliation_statement(filters):
	"""Loan entries cleared by the bank by the report date but posted in the GL after it."""
	report_date = getdate(filters.get("report_date"))
	gl_entry = frappe.qb.DocType("GL Entry")
	total_amount = 0

	for doctype in ("Loan Disbursement", "Loan Repayment"):
		loan_doc = frappe.qb.DocType(doctype)
		query = (
			get_loan_bank_gl_query(doctype, filters.get("account"))
			.select(Sum(gl_entry.debit_in_account_currency - gl_entry.credit_in_account_currency))
			.where(gl_entry.posting_date > report_date)
			.where(loan_doc.clearance_date <= report_date)
		)
		total_amount += flt(query.run()[0][0])

	return total_amount


def get_loan_bank_gl_query(doctype, account):
	"""Bank GL rows of submitted loan entries that the bank screens list, with posting date and net amount."""
	loan_doc = frappe.qb.DocType(doctype)
	gl_entry = frappe.qb.DocType("GL Entry")
	if doctype == "Loan Disbursement":
		account_field = loan_doc.disbursement_account
	else:
		account_field = loan_doc.payment_account

	query = (
		frappe.qb.from_(gl_entry)
		.inner_join(loan_doc)
		.on(loan_doc.name == gl_entry.voucher_no)
		.where(gl_entry.voucher_type == doctype)
		.where(gl_entry.account == account)
		.where(gl_entry.is_cancelled == 0)
		.where(loan_doc.docstatus == 1)
		.where(account_field == account)
	)

	if doctype == "Loan Repayment" and frappe.db.has_column("Loan Repayment", "repay_from_salary"):
		query = query.where(loan_doc.repay_from_salary == 0)

	return query


def get_ld_bank_amount(loan_disbursement, account):
	"""Net amount the bank pays: deductions (security deposit, upfront BPI, charges) go back to the
	bank. Falls back to the disbursed amount when loan accounting is off and there is no GL."""
	gl_entry = frappe.qb.DocType("GL Entry")
	bank_amount = get_ld_bank_gl_query(loan_disbursement, account).select(
		Sum(gl_entry.credit_in_account_currency - gl_entry.debit_in_account_currency)
	)
	return Coalesce(bank_amount, loan_disbursement.disbursed_amount)


def get_ld_bank_posting_date(loan_disbursement, account):
	"""Posting date of the bank GL entry, or the Posting Date when there is no GL."""
	gl_entry = frappe.qb.DocType("GL Entry")
	posting_date = get_ld_bank_gl_query(loan_disbursement, account).select(Min(gl_entry.posting_date))
	return Coalesce(posting_date, loan_disbursement.posting_date)


def get_ld_bank_gl_query(loan_disbursement, account):
	gl_entry = frappe.qb.DocType("GL Entry")
	return (
		frappe.qb.from_(gl_entry)
		.where(gl_entry.voucher_type == "Loan Disbursement")
		.where(gl_entry.voucher_no == loan_disbursement.name)
		.where(gl_entry.account == account)
		.where(gl_entry.is_cancelled == 0)
	)


def get_ld_date_filter(loan_disbursement, posting_date, from_date, to_date):
	"""The bank posting date is the Posting Date or the Disbursement Date. Both are indexed, so check
	them first and read the GL for a few rows only."""
	return (
		get_date_filter(loan_disbursement.posting_date, from_date, to_date)
		| get_date_filter(loan_disbursement.disbursement_date, from_date, to_date)
	) & get_date_filter(posting_date, from_date, to_date)


def get_voucher_date_filter(loan_doc, posting_date, date_filters):
	"""Same as Payment Entry: Reference Date when filtering by it, else the posting date."""
	if not date_filters:
		return None

	if cint(date_filters.filter_by_reference_date):
		if date_filters.from_reference_date and date_filters.to_reference_date:
			return loan_doc.reference_date.between(
				date_filters.from_reference_date, date_filters.to_reference_date
			)
		return None

	if date_filters.from_date and date_filters.to_date:
		return get_date_filter(posting_date, date_filters.from_date, date_filters.to_date)

	return None


def get_date_filter(field, from_date, to_date):
	"""Compare whole days: a Loan Repayment's Posting Date has a time."""
	return (field >= getdate(from_date)) & (field < add_days(getdate(to_date), 1))


def loan_accounting_enabled(company: str) -> bool:
	return bool(frappe.get_cached_value("Company", company, "enable_loan_accounting"))


def async_gl_reversal_enabled(company: str, cancellation_date=None) -> bool:
	settings = frappe.get_cached_value(
		"Company",
		company,
		["enable_async_gl_reversal", "async_gl_reversal_start_date"],
		as_dict=True,
	)

	if not settings or not settings.enable_async_gl_reversal:
		return False

	start_date = settings.async_gl_reversal_start_date
	if not start_date:
		return False

	return getdate(cancellation_date or getdate()) >= getdate(start_date)


def gl_consolidation_enabled(company: str, posting_date=None) -> bool:
	"""Whether Loan Interest Accrual / Loan Demand GL should be deferred for monthly consolidation.

	Gated by the company flag and a start date so historical daily GL is left untouched.
	"""
	settings = frappe.get_cached_value(
		"Company",
		company,
		["loan_gl_consolidation", "loan_gl_consolidation_start_date"],
		as_dict=True,
	)

	if not settings or not settings.loan_gl_consolidation:
		return False

	start_date = settings.loan_gl_consolidation_start_date
	if not start_date:
		return False

	return getdate(posting_date or getdate()) >= getdate(start_date)


def get_loan_cost_center(loan: str, company: str) -> str | None:
	cost_center = frappe.db.get_value("Loan", loan, "cost_center", cache=True)
	return cost_center or erpnext.get_default_cost_center(company)


def update_repayment_schedule_demand_generated(
	loan,
	loan_disbursement=None,
	from_date=None,
	to_date=None,
	demand_generated=0,
):
	LRS = frappe.qb.DocType("Loan Repayment Schedule")
	RS = frappe.qb.DocType("Repayment Schedule")

	lrs_query = (
		frappe.qb.from_(LRS)
		.select(LRS.name)
		.where(LRS.loan == loan)
		.where(LRS.docstatus == 1)
		.where(LRS.status == "Active")
	)

	if loan_disbursement:
		lrs_query = lrs_query.where(LRS.loan_disbursement == loan_disbursement)

	query = (
		frappe.qb.update(RS)
		.set(RS.demand_generated, demand_generated)
		.where(RS.parent.isin(lrs_query))
	)

	if from_date:
		query = query.where(RS.payment_date >= from_date)

	if to_date:
		query = query.where(RS.payment_date < to_date)

	if not demand_generated:
		# Skipped installments of an Installment Skip schedule have nothing payable and never get
		# a demand. Keep them marked.
		skip_schedules = (
			frappe.qb.from_(LRS)
			.select(LRS.name)
			.where(LRS.loan == loan)
			.where(LRS.restructure_type == "Installment Skip")
		)
		query = query.where((RS.total_payment > 0) | RS.parent.notin(skip_schedules))

	query.run()

def add_working_days(start_date, days, holiday_list=None):
	holidays = set()
	if holiday_list:
		holidays = {
			getdate(holiday)
			for holiday in frappe.get_all(
				"Holiday",
				filters={"parent": holiday_list, "holiday_date": (">", start_date)},
				pluck="holiday_date",
			)
		}

	next_day = getdate(start_date)
	for _day in range(cint(days)):
		next_day = add_days(next_day, 1)
		while next_day in holidays:
			next_day = add_days(next_day, 1)
	return next_day


def create_charge_master(charge_type):
	if not frappe.db.exists("Item", charge_type):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": charge_type,
				"item_group": "Services",
				"is_stock_item": 0,
			}
		).insert()


def process_cancelled_gl_entries():
	process_cancelled_documents(
		doctype="Loan Demand",
		title="Loan Demand Cancel GL Queue Error",
	)

	process_cancelled_documents(
		doctype="Loan Interest Accrual",
		title="Loan Interest Accrual Cancel GL Queue Error",
	)


def process_cancelled_documents(doctype, title):
	doc = frappe.qb.DocType(doctype)
	rows = (
		frappe.qb.from_(doc)
		.select(doc.name)
		.where((doc.docstatus == 2) & (doc.is_gl_cancelled == 0))
		.limit(5000)
		.run(as_dict=True)
	)

	for row in rows:
		try:
			docname = row.name
			document = frappe.get_doc(doctype, docname, for_update=True)
			if document.is_gl_cancelled:
				frappe.db.rollback()
				continue
			document.make_gl_entries(cancel=1)
			document.db_set("is_gl_cancelled", 1)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title=title,
				message=frappe.get_traceback(),
				reference_doctype=doctype,
				reference_name=row.name,
			)

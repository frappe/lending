# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import time

import frappe
from frappe import _
from frappe.query_builder.functions import IfNull
from frappe.utils import (
	add_days,
	cint,
	flt,
	get_first_day,
	get_last_day,
	getdate,
	now_datetime,
	today,
)

# A pause between reads, so a long day of status checks stays well under a provider's rate limit.
READ_PAUSE_SECONDS = 0.2
MAX_READS_PER_RUN = 200

# A long queue job is stopped after 25 minutes, so the debits left after this long go to a new one.
MAX_PRESENT_SECONDS = 10 * 60

# A settlement the provider has not finished, or whose debits are not known yet, is read again
# each day for this long.
SETTLEMENT_READ_DAYS = 7

# A mandate still waiting on the customer or the bank is read again each day for this long.
MANDATE_READ_DAYS = 30
CLOSED_LOAN_STATUSES = ("Closed", "Written Off", "Settled")
LINE_OF_CREDIT = "Line of Credit"
PENDING_MANDATE_STATUSES = ("Pending Authorisation", "Pending Registration")

# A provider may report a debit as collected before it knows the bank reference. Such a debit is
# read again each day for this long to fill it in.
REFERENCE_READ_DAYS = 7


def get_collection_provider(required: bool = False) -> str | None:
	provider = frappe.db.get_single_value("Lending Settings", "collection_provider")

	if not provider and required:
		frappe.throw(_("Set a Collection Provider in Lending Settings first."))

	return provider or None


def get_setting(fieldname: str, default):
	# A single doctype keeps no row for a field until someone saves it, and reading it then
	# gives 0 rather than the field default. Read the raw row so the default is applied here.
	value = frappe.db.get_value(
		"Singles", {"doctype": "Lending Settings", "field": fieldname}, "value", order_by=None
	)

	return default if value in (None, "") else value


def get_debit_date(posting_date):
	return add_days(getdate(posting_date), cint(get_setting("presentation_lead_days", 2)))


def validate_loan_can_be_debited(loan: str):
	status, schedule_type = frappe.db.get_value("Loan", loan, ["status", "repayment_schedule_type"])

	if status in CLOSED_LOAN_STATUSES:
		frappe.throw(_("Loan {0} is {1}, so nothing can be collected on it.").format(loan, status))

	validate_not_line_of_credit(loan, schedule_type)


def validate_not_line_of_credit(loan: str, schedule_type: str):
	# Its repayment needs a Loan Disbursement, and the bank collects for the loan as a whole.
	if schedule_type == LINE_OF_CREDIT:
		frappe.throw(_("Loan {0} is a Line of Credit. Bank collections are not supported for it.").format(loan))


def validate_not_changed(doc, fieldnames):
	"""Refuse a change by hand to what the bank was asked for, or to what it told us."""
	for fieldname in fieldnames:
		# A form sends an empty field as "" and the row keeps it as NULL.
		if (doc.get(fieldname) or doc.get_value_before_save(fieldname)) and doc.has_value_changed(fieldname):
			frappe.throw(
				_("{0} of {1} {2} cannot be changed by hand now.").format(
					frappe.bold(_(doc.meta.get_label(fieldname))), _(doc.doctype), doc.name
				)
			)


def get_collectible_amount(loan: str, debit_date) -> float:
	"""What is due on the loan by the debit date: raised demands plus instalments not yet raised."""
	debit_date = getdate(debit_date)

	raised = frappe.db.sql(
		"""select coalesce(sum(outstanding_amount), 0) from `tabLoan Demand`
		where loan = %s and docstatus = 1 and outstanding_amount > 0 and demand_date < %s""",
		(loan, add_days(debit_date, 1)),
	)[0][0]

	return flt(raised) + get_unraised_instalments(loan, debit_date)


def get_unraised_instalments(loan: str, till, after=None) -> float:
	"""What the demand job will still raise for instalments up to a date. Like that job, it takes
	principal and interest only, and leaves out a frozen loan and broken period interest."""
	return flt(
		frappe.db.sql(
			"""select sum(rs.principal_amount + rs.interest_amount)
			from `tabLoan Repayment Schedule` lrs
			join `tabRepayment Schedule` rs on rs.parent = lrs.name
			join `tabLoan` loan on loan.name = lrs.loan
			where lrs.loan = %(loan)s and lrs.status = 'Active' and lrs.docstatus = 1
			and rs.demand_generated = 0 and rs.payment_date <= %(till)s
			and (%(after)s is null or rs.payment_date > %(after)s)
			and (loan.freeze_date is null or rs.payment_date < loan.freeze_date)
			and (rs.principal_amount > 0 or rs.payment_date >= lrs.repayment_start_date)""",
			{"loan": loan, "till": till, "after": after},
		)[0][0]
	)


def run_daily_collection():
	"""Order matters: settle what has finished first, then ask for new debits. The bank reference,
	mandate and settlement reads go last, so a provider pausing calls after failed reads never holds back the
	day's debits."""
	if not get_collection_provider():
		return

	post_pending_repayments()
	sync_open_presentations()
	retry_unsent_presentations()
	create_due_presentations()
	sync_missing_references()
	sync_pending_mandates()
	sync_open_settlements()


def post_pending_repayments():
	for name in frappe.get_all(
		"Mandate Presentation", filters={"collected_on": ["is", "set"], "loan_repayment": ["is", "not set"]}, pluck="name"
	):
		try:
			frappe.get_doc("Mandate Presentation", name).post_repayment()
			frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Could not post the repayment for {name}", message=frappe.get_traceback())


def sync_open_presentations():
	"""Read the result of debits whose date has passed. A missed webhook is caught here."""
	filters = {"status": "Sent", "due_date": ["<", today()], "provider_txn_id": ["is", "set"]}
	read_debits(filters)


def sync_missing_references():
	"""Read again each recently collected debit that has no bank reference yet."""
	filters = {
		"status": "Collected",
		"provider_txn_id": ["is", "set"],
		"utr": ["is", "not set"],
		"collected_on": [">=", add_days(today(), -REFERENCE_READ_DAYS)],
	}
	read_debits(filters)


def read_debits(filters: dict):
	"""One provider at a time, as a debit is read from the provider of its mandate, and one that
	fails must not hold back the debits of another."""
	for provider in {row or "" for row in frappe.get_all("Loan Mandate", distinct=True, pluck="provider", order_by=None)}:
		read_from_provider("Mandate Presentation", {**filters, "loan_mandate.provider": provider or ["is", "not set"]})


def sync_pending_mandates():
	"""Read again each recent mandate still waiting on the customer or the bank. A missed webhook
	is caught here, and so is an approval link that ran out."""
	filters = {
		"provider": get_collection_provider(required=True),
		"status": ["in", list(PENDING_MANDATE_STATUSES)],
		"provider_mandate_id": ["is", "set"],
		"creation": [">=", add_days(today(), -MANDATE_READ_DAYS)],
	}
	read_from_provider("Loan Mandate", filters)


def sync_open_settlements():
	"""Read again each settlement that is paid out but not matched yet, and each recent one that is
	not finished or needs a review. A failed read, or a provider event that never came, is caught here."""
	settlement = frappe.qb.DocType("Collection Settlement")
	is_recent = settlement.creation >= add_days(today(), -SETTLEMENT_READ_DAYS)
	is_settled = settlement.status == "Settled"

	names = (
		frappe.qb.from_(settlement)
		.select(settlement.name)
		.where(
			(settlement.provider == get_collection_provider(required=True))
			& (
				(is_settled & (settlement.match_status == "Pending"))
				| (is_recent & ((settlement.status != "Settled") | (settlement.match_status != "Matched")))
			)
		)
	).run(pluck=True)

	if names:
		read_from_provider("Collection Settlement", {"name": ["in", names]})


def read_from_provider(doctype: str, filters: dict):
	"""Read the one read longest ago first, so those that stay open never hold back the rest. A
	failed read goes last next time and ends this run, as a provider may pause all calls after a few."""
	for name in frappe.get_all(
		doctype, filters=filters, order_by="last_synced_on", limit=MAX_READS_PER_RUN, pluck="name"
	):
		try:
			frappe.get_doc(doctype, name).refresh_from_provider()
			frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
			frappe.db.set_value(doctype, name, "last_synced_on", now_datetime(), update_modified=False)
			frappe.log_error(title=f"Could not read {name} from the provider", message=frappe.get_traceback())
			frappe.db.commit()  # nosemgrep
			return

		time.sleep(READ_PAUSE_SECONDS)


def retry_unsent_presentations():
	auto_present = cint(get_setting("auto_present_debits", 0))

	for name in frappe.get_all("Mandate Presentation", filters={"status": "Draft"}, pluck="name"):
		doc = frappe.get_doc("Mandate Presentation", name)

		try:
			if getdate(doc.due_date) <= getdate(today()):
				doc.close_unsent("Not Sent")
			elif auto_present and flt(doc.amount) <= get_collectible_amount(doc.loan, doc.due_date):
				# More than what is due now, as after a payment by hand, is left for a person to send.
				doc.send_to_provider()

			frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Could not send the debit {name}", message=frappe.get_traceback())


def create_due_presentations(posting_date=None, after=None) -> list[dict]:
	"""Ask the provider for a debit on every loan that has something due and an active mandate.

	Unless Present Debits Automatically is on and a provider is set, nothing is created or sent. The list
	returned is what would have been done.
	"""
	posting_date = getdate(posting_date or today())
	debit_date = get_debit_date(posting_date)
	# Checked here too, as staff may clear the provider while the job for a long day waits in the queue.
	auto_present = get_collection_provider() and cint(get_setting("auto_present_debits", 0))
	planned = {}
	started = time.monotonic()

	for mandate in get_mandates_to_collect(debit_date, after):
		# The dues of a loan are asked for once, whichever of its mandates is used.
		if mandate.loan in planned:
			continue

		if auto_present and time.monotonic() - started > MAX_PRESENT_SECONDS:
			# Each mandate passed so far has an open debit, or had nothing to ask for.
			frappe.enqueue(create_due_presentations, queue="long", posting_date=posting_date, after=mandate.creation)
			break

		limit = mandate.collection_amount if mandate.frequency == "Monthly" else mandate.maximum_amount
		amount = min(get_collectible_amount(mandate.loan, debit_date), flt(limit))

		if amount <= 0:
			continue

		attempt = next_attempt(mandate.name, posting_date)
		if attempt.get("blocked"):
			continue

		planned[mandate.loan] = {
			"loan_mandate": mandate.name,
			"loan": mandate.loan,
			"amount": amount,
			"due_date": str(debit_date),
			"representation_of": attempt["representation_of"],
			"attempt_no": attempt["attempt_no"],
		}

		if not auto_present:
			continue

		try:
			doc = frappe.get_doc({"doctype": "Mandate Presentation", **planned[mandate.loan]}).insert(ignore_permissions=True)
			frappe.db.commit()  # nosemgrep
			doc.send_to_provider()
			frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Could not present a debit on {mandate.name}", message=frappe.get_traceback())

	return list(planned.values())


def get_mandates_to_collect(debit_date, after=None) -> list[dict]:
	mandate = frappe.qb.DocType("Loan Mandate")
	loan = frappe.qb.DocType("Loan")

	query = (
		frappe.qb.from_(mandate)
		.join(loan)
		.on(loan.name == mandate.loan)
		.select(
			mandate.name,
			mandate.loan,
			mandate.frequency,
			mandate.maximum_amount,
			mandate.collection_amount,
			mandate.creation,
		)
		.where(
			(mandate.status == "Active")
			& (mandate.first_collection_date <= debit_date)
			& (mandate.final_collection_date >= debit_date)
			& (loan.status.notin(CLOSED_LOAN_STATUSES))
			& (IfNull(loan.repayment_schedule_type, "") != LINE_OF_CREDIT)
		)
		.orderby(mandate.creation)
	)

	if after:
		query = query.where(mandate.creation >= after)

	return query.run(as_dict=True)


def can_present(mandate: str, posting_date) -> bool:
	return not next_attempt(mandate, posting_date).get("blocked")


def get_unfinished_debit(loan: str, for_update: bool = False) -> str | None:
	"""Says which debit of the loan may still collect, or has collected money not posted yet. The dues
	it is for still show as owed, so another debit would collect them twice."""
	debit = frappe.qb.DocType("Mandate Presentation")
	query = (
		frappe.qb.from_(debit)
		.select(debit.name, debit.status)
		.where(
			(debit.loan == loan)
			& (
				debit.status.isin(["Draft", "Sent"])
				| (debit.collected_on.isnotnull() & (IfNull(debit.loan_repayment, "") == ""))
			)
		)
		.limit(1)
	)
	rows = (query.for_update() if for_update else query).run(as_dict=True)
	if not rows:
		return None

	if rows[0].status in ("Draft", "Sent"):
		return _("Debit {0} is still open on this loan.").format(rows[0].name)

	return _("The money collected by debit {0} is not posted as a repayment yet.").format(rows[0].name)


def get_monthly_debit(mandate: str, debit_date) -> str | None:
	"""The debit a Monthly mandate has collected in the month of the debit date, and not returned."""
	return frappe.db.exists(
		"Mandate Presentation",
		{
			"loan_mandate": mandate,
			"status": "Collected",
			"failure_code": ["is", "not set"],
			"due_date": ["between", [get_first_day(debit_date), get_last_day(debit_date)]],
		},
	)


def next_attempt(mandate: str, posting_date, manual: bool = False) -> dict:
	"""Whether a debit can be presented on the mandate now, and if so as which attempt.

	After a failed debit, the next one counts as a re-presentation of it. The bank's return code
	decides whether that is allowed at all and how many times a month.
	"""
	posting_date = getdate(posting_date)
	loan, frequency = frappe.db.get_value("Loan Mandate", mandate, ["loan", "frequency"])

	if unfinished := get_unfinished_debit(loan):
		return {"blocked": unfinished}

	if frequency == "Monthly" and (taken := get_monthly_debit(mandate, get_debit_date(posting_date))):
		return {"blocked": _("A Monthly mandate can be debited once a month, and {0} is collected.").format(taken)}

	last = get_last_result(mandate)
	if not last:
		return {"representation_of": None, "attempt_no": 1}

	# Collected and then returned counts as failed. Failed and then collected after all does not.
	returned = last.status == "Collected" and (last.failure_code or last.failure_reason)
	if last.collected_on and not returned:
		if is_repayment_cancelled(last):
			# The bank took the money and has not given it back.
			return {"blocked": _("The repayment of the last debit {0} is cancelled. Post it again first.").format(last.name)}

		return {"representation_of": None, "attempt_no": 1}

	wait_days = cint(get_setting("retry_wait_days", 3))
	if not manual and getdate(last.modified) > add_days(posting_date, -wait_days):
		return {"blocked": _("The last debit failed less than {0} days ago.").format(wait_days)}

	# Our own limit is for one debit. An instalment that fell due after it gets its own attempts,
	# while the rules of the bank below hold for that one too.
	debit_date = get_debit_date(posting_date)
	new_instalment = not manual and has_new_instalment(loan, last.due_date, debit_date)
	attempt_no = 1 if new_instalment else cint(last.attempt_no) + 1
	if attempt_no > cint(get_setting("max_presentation_attempts", 3)):
		return {"blocked": _("This debit has reached the most attempts allowed.")}

	attempt = {"representation_of": last.representation_of or last.name, "attempt_no": attempt_no}
	reason = last.bounce_reason and frappe.db.get_value(
		"Bounce Reason", last.bounce_reason, ["can_represent", "monthly_limit"], as_dict=True
	)

	if not reason:
		# The job does not guess at an unknown code of the bank. A person may still decide, and a
		# debit that was Not Sent never reached the bank.
		if manual or new_instalment or last.status == "Not Sent":
			return attempt

		return {"blocked": _("The return code of the last debit is not in Bounce Reason.")}

	if not reason.can_represent:
		return {"blocked": _("The bank does not allow this debit to be presented again ({0}).").format(last.bounce_reason)}

	if reason.monthly_limit:
		this_month = frappe.db.count(
			"Mandate Presentation",
			{
				"representation_of": attempt["representation_of"],
				"due_date": [">=", get_first_day(debit_date)],
				"status": ["!=", "Cancelled"],
			},
		)
		if this_month >= reason.monthly_limit:
			return {"blocked": _("The bank allows only {0} re-presentations a month for this return code.").format(reason.monthly_limit)}

	return attempt


def get_last_result(mandate: str, **filters) -> dict | None:
	"""The last debit the bank or the provider answered. One refused before it reached the bank is
	Not Sent, and has the reason."""
	rows = frappe.get_all(
		"Mandate Presentation",
		filters={"loan_mandate": mandate, **filters},
		or_filters=[
			["status", "=", "Failed"],
			["collected_on", "is", "set"],
			["failure_code", "is", "set"],
			["failure_reason", "is", "set"],
		],
		fields=[
			"name",
			"status",
			"modified",
			"due_date",
			"bounce_reason",
			"representation_of",
			"attempt_no",
			"loan_repayment",
			"provider_txn_id",
			"collected_on",
			"failure_code",
			"failure_reason",
		],
		order_by="creation desc",
		limit=1,
	)
	return rows[0] if rows else None


def is_repayment_cancelled(presentation: dict) -> bool:
	if frappe.db.get_value("Loan Repayment", presentation.loan_repayment, "docstatus") != 2:
		return False

	repayment = frappe.get_doc("Mandate Presentation", presentation.name).find_repayment()
	return not (repayment and repayment.docstatus == 1)


def has_new_instalment(loan: str, after, till) -> bool:
	demand = frappe.qb.DocType("Loan Demand")
	raised = (
		frappe.qb.from_(demand)
		.select(demand.name)
		.where(
			(demand.loan == loan)
			& (demand.docstatus == 1)
			& demand.demand_type.isin(["EMI", "Normal"])
			& (demand.outstanding_amount > 0)
			& (demand.demand_date >= add_days(after, 1))
			& (demand.demand_date < add_days(till, 1))
		)
		.limit(1)
	).run()

	return bool(raised or get_unraised_instalments(loan, till, after=after))

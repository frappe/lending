# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import time

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

# A pause between reads, so a long day of status checks stays well under a provider's rate limit.
READ_PAUSE_SECONDS = 0.2
MAX_READS_PER_RUN = 200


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


def get_collectible_amount(loan: str, debit_date) -> float:
	"""What is due on the loan by the debit date: raised demands plus instalments not yet raised."""
	debit_date = getdate(debit_date)

	raised = frappe.db.sql(
		"""select coalesce(sum(outstanding_amount), 0) from `tabLoan Demand`
		where loan = %s and docstatus = 1 and outstanding_amount > 0 and demand_date < %s""",
		(loan, add_days(debit_date, 1)),
	)[0][0]

	coming = frappe.db.sql(
		"""select coalesce(sum(rs.total_payment), 0) from `tabRepayment Schedule` rs
		join `tabLoan Repayment Schedule` lrs on lrs.name = rs.parent
		where lrs.loan = %s and lrs.status = 'Active' and lrs.docstatus = 1
		and rs.demand_generated = 0 and rs.payment_date <= %s""",
		(loan, debit_date),
	)[0][0]

	return flt(raised) + flt(coming)


def run_daily_collection():
	"""Order matters: settle what has finished first, then ask for new debits."""
	if not get_collection_provider():
		return

	post_pending_repayments()
	sync_open_presentations()
	retry_unsent_presentations()
	create_due_presentations()


def post_pending_repayments():
	for name in frappe.get_all(
		"Mandate Presentation", filters={"status": "Collected", "loan_repayment": ["is", "not set"]}, pluck="name"
	):
		try:
			frappe.get_doc("Mandate Presentation", name).post_repayment()
			frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Could not post the repayment for {name}", message=frappe.get_traceback())


def sync_open_presentations():
	"""Read the result of debits whose date has passed. A missed webhook is caught here."""
	from lending.loan_integrations.adapters import get_adapter

	adapter = get_adapter(get_collection_provider(required=True))

	for name in frappe.get_all(
		"Mandate Presentation",
		filters={"status": "Sent", "due_date": ["<", today()], "provider_txn_id": ["is", "set"]},
		order_by="due_date",
		limit=MAX_READS_PER_RUN,
		pluck="name",
	):
		doc = frappe.get_doc("Mandate Presentation", name)

		try:
			doc.apply_provider_update(adapter.get_debit(doc.provider_txn_id)["update"])
			frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Could not read the debit result for {name}", message=frappe.get_traceback())

		time.sleep(READ_PAUSE_SECONDS)


def retry_unsent_presentations():
	for name in frappe.get_all("Mandate Presentation", filters={"status": "Draft"}, pluck="name"):
		doc = frappe.get_doc("Mandate Presentation", name)

		try:
			if getdate(doc.due_date) <= getdate(today()):
				doc.apply_provider_update({"status": "Not Sent"})
			else:
				doc.send_to_provider()

			frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Could not send the debit {name}", message=frappe.get_traceback())


def create_due_presentations(posting_date=None) -> list[dict]:
	"""Ask the provider for a debit on every active mandate that has something due.

	Unless Present Debits Automatically is on, nothing is created or sent. The list returned is what would have been done.
	"""
	posting_date = getdate(posting_date or today())
	planned = []

	for mandate in frappe.get_all(
		"Loan Mandate",
		filters={"status": "Active"},
		fields=["name", "loan", "frequency", "maximum_amount", "collection_amount", "first_collection_date", "final_collection_date"],
	):
		debit_date = max(add_days(posting_date, cint(get_setting("presentation_lead_days", 2))), getdate(mandate.first_collection_date))

		if debit_date > getdate(mandate.final_collection_date) or not can_present(mandate.name, posting_date):
			continue

		if frappe.db.get_value("Loan", mandate.loan, "status") in ("Closed", "Written Off", "Settled"):
			continue

		limit = mandate.collection_amount if mandate.frequency == "Monthly" else mandate.maximum_amount
		amount = min(get_collectible_amount(mandate.loan, debit_date), flt(limit))

		if amount <= 0:
			continue

		planned.append({"loan_mandate": mandate.name, "loan": mandate.loan, "amount": amount, "due_date": str(debit_date)})

		if not cint(get_setting("auto_present_debits", 0)):
			continue

		try:
			doc = frappe.get_doc(
				{"doctype": "Mandate Presentation", "loan_mandate": mandate.name, "amount": amount, "due_date": debit_date}
			).insert(ignore_permissions=True)
			frappe.db.commit()  # nosemgrep
			doc.send_to_provider()
			frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Could not present a debit on {mandate.name}", message=frappe.get_traceback())

	return planned


def can_present(mandate: str, posting_date) -> bool:
	posting_date = getdate(posting_date)
	if frappe.db.exists("Mandate Presentation", {"loan_mandate": mandate, "status": ["in", ["Draft", "Sent"]]}):
		return False

	# A collected debit whose repayment is not booked yet would be counted as still owed.
	if frappe.db.exists(
		"Mandate Presentation", {"loan_mandate": mandate, "status": "Collected", "loan_repayment": ["is", "not set"]}
	):
		return False

	wait_days = cint(get_setting("retry_wait_days", 3))
	last_failed = frappe.db.get_value(
		"Mandate Presentation", {"loan_mandate": mandate, "status": "Failed"}, "modified", order_by="modified desc"
	)

	return not (last_failed and getdate(last_failed) > add_days(posting_date, -wait_days))

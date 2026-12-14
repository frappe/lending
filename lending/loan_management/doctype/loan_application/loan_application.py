# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import json
import math

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.query_builder import Criterion
from frappe.utils import cint, flt, fmt_money, get_user_by_email

from lending.gold_loan.ltv import apply_slab_haircut, set_gold_ltv_cap, validate_credit_assessment
from lending.loan_management.doctype.loan.loan import (
	get_sanctioned_amount_limit,
	get_total_loan_amount,
)
from lending.loan_management.doctype.loan_repayment_schedule.loan_repayment_schedule import (
	get_monthly_repayment_amount,
)
from lending.loan_management.doctype.loan_repayment_schedule.utils import get_frequency
from lending.loan_management.doctype.loan_security_price.loan_security_price import (
	get_loan_security_price,
)
from lending.loan_management.ltv_basis import PAYABLE_AT_MATURITY, get_ltv_basis
from lending.portal.accounts import customer_for_email, customer_owning_email, link_portal_user


class LoanApplication(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from lending.loan_management.doctype.proposed_pledge.proposed_pledge import ProposedPledge
		from lending.loan_origination.doctype.loan_application_document.loan_application_document import (
			LoanApplicationDocument,
		)
		from lending.loan_origination.doctype.loan_co_applicants.loan_co_applicants import (
			LoanCoApplicants,
		)

		address_line_1: DF.Data | None
		address_line_2: DF.Data | None
		amended_from: DF.Link | None
		applicant: DF.DynamicLink | None
		applicant_email_address: DF.Data | None
		applicant_name: DF.Data | None
		applicant_phone_number: DF.Phone | None
		applicant_type: DF.Literal["Employee", "Customer"]
		bank_account: DF.Link | None
		city: DF.Data | None
		co_applicants: DF.Table[LoanCoApplicants]
		company: DF.Link
		credit_assessment: DF.Attach | None
		decision: DF.Link | None
		gold_ltv_cap: DF.Percent
		country: DF.Link | None
		documents: DF.Table[LoanApplicationDocument]
		esign_reference: DF.Data | None
		is_secured_loan: DF.Check
		is_term_loan: DF.Check
		loan_amount: DF.Currency
		loan_lead: DF.Link | None
		loan_product: DF.Link
		loan_purpose: DF.Link | None
		maximum_loan_amount: DF.Currency
		portal_collateral: DF.Literal["", "Mutual Funds", "Shares", "Gold", "Vehicle"]
		posting_date: DF.Date
		proposed_pledges: DF.Table[ProposedPledge]
		rate_of_interest: DF.Percent
		repayment_amount: DF.Currency
		repayment_frequency: DF.Literal["Monthly", "Weekly", "Bi-Weekly", "Quarterly"]
		repayment_method: DF.Literal["", "Repay Fixed Amount per Period", "Repay Over Number of Periods"]
		repayment_periods: DF.Int
		sanction_letter: DF.Attach | None
		signed_on: DF.Datetime | None
		state: DF.Data | None
		status: DF.Literal["Open", "Approved", "Rejected"]
		total_payable_amount: DF.Currency
		total_payable_interest: DF.Currency
		zip_code: DF.Int
	# end: auto-generated types

	def validate(self):
		self.set_pledge_amount()
		apply_slab_haircut(self, "proposed_pledges")
		self.set_loan_amount()
		self.validate_loan_amount()

		if self.is_term_loan:
			self.validate_repayment_method()

		self.validate_loan_product()
		self.validate_employee()

		self.get_repayment_details()
		# Both read the total payable, which the repayment details just worked out
		self.validate_total_payable_within_security()
		set_gold_ltv_cap(self)
		validate_credit_assessment(self)
		self.check_sanctioned_amount_limit()

	def before_update_after_submit(self):
		self.validate_status_change()

	def before_save(self):
		if self.applicant_type == "Customer":
			if not self.applicant:
				existing = customer_for_email(self.applicant_email_address)
				if existing:
					self.applicant = existing
					if customer_owning_email(self.applicant_email_address) == existing:
						link_portal_user(existing, get_user_by_email(self.applicant_email_address))
					return

				if not (self.applicant_name or "").strip():
					frappe.throw(_("First Name is required to create a new Customer."))

				customer = frappe.new_doc("Customer")
				customer.customer_name = self.applicant_name
				customer.customer_type = "Company"
				customer.mobile_no = self.applicant_phone_number
				# need to save customer first to link back from contact and address
				customer.save()

				# copying over contact details into the contact doctype
				contact = frappe.new_doc("Contact")
				contact.first_name = self.applicant_name
				contact.append("email_ids", {"email_id": self.applicant_email_address, "is_primary": True})
				contact.append(
					"phone_nos", {"phone": self.applicant_phone_number, "is_primary_mobile_no": True}
				)

				# link back to customer
				contact.append("links", {"link_doctype": "Customer", "link_name": customer.name})
				contact.save()

				address = frappe.new_doc("Address")
				address.address_type = "Billing"

				# two different naming conventions = chaos
				if any(
					[self.address_line_1, self.address_line_2, self.city, self.state, self.zip_code]
				):  # address should be optional
					address.address_line1 = self.address_line_1
					address.address_line2 = self.address_line_2
					address.city = self.city
					address.state = self.state
					address.country = self.country
					address.pincode = self.zip_code
					address.append("links", {"link_doctype": "Customer", "link_name": customer.name})

					address.save()

					customer.customer_primary_address = address.name

				customer.customer_primary_contact = contact.name

				customer.save()

				self.applicant = customer.name

				link_portal_user(customer.name, get_user_by_email(self.applicant_email_address))

	def validate_status_change(self):
		# status is editable after submit, but not once a loan exists
		if not self.has_value_changed("status"):
			return

		loan = frappe.db.get_value(
			"Loan", {"loan_application": self.name, "docstatus": ("!=", 2)}, "name"
		)
		if loan:
			frappe.throw(
				_("Cannot change status as Loan {0} is already created from this application").format(
					frappe.bold(loan)
				)
			)

	def validate_repayment_method(self):
		if self.repayment_method == "Repay Over Number of Periods" and not self.repayment_periods:
			frappe.throw(_("Please enter Repayment Periods"))

		if self.repayment_method == "Repay Fixed Amount per Period":
			self.repayment_frequency = "Monthly"
			if not self.repayment_amount:
				frappe.throw(_("Please enter repayment Amount"))
			if self.repayment_amount > self.loan_amount:
				frappe.throw(_("Monthly Repayment Amount cannot be greater than Loan Amount"))

	def validate_loan_product(self):
		company = frappe.get_value("Loan Product", self.loan_product, "company")
		if company != self.company:
			frappe.throw(_("Please select Loan Product for company {0}").format(frappe.bold(self.company)))

	def validate_employee(self):
		if self.applicant_type == "Employee":
			employee_company = frappe.get_value("Employee", self.applicant, "company")
			if employee_company != self.company:
				frappe.throw(
					_("Selected employee belongs to {0}. Please select an employee from company {1}.").format(
						frappe.bold(employee_company), frappe.bold(self.company)
					)
				)

	def validate_loan_amount(self):
		if not self.loan_amount:
			frappe.throw(_("Loan Amount is mandatory"))

		maximum_loan_limit = frappe.db.get_value(
			"Loan Product", self.loan_product, "maximum_loan_amount"
		)
		if maximum_loan_limit and self.loan_amount > maximum_loan_limit:
			frappe.throw(
				_("Loan Amount cannot exceed Maximum Loan Amount of {0}").format(maximum_loan_limit)
			)

		if self.maximum_loan_amount and self.loan_amount > self.maximum_loan_amount:
			frappe.throw(
				_("Loan Amount exceeds maximum loan amount of {0} as per proposed securities").format(
					self.maximum_loan_amount
				)
			)

	def validate_total_payable_within_security(self):
		if not self.is_secured_loan or not self.maximum_loan_amount:
			return

		if get_ltv_basis(self.loan_product) != PAYABLE_AT_MATURITY:
			return

		# A blank amount defaulted to the security's maximum, so shrink it until its interest fits too.
		# Scaling gets within rounding of the maximum; EMI rounding can leave it a rupee or two over
		attempts = 10 if self.flags.loan_amount_from_security else 0
		while attempts and flt(self.total_payable_amount) > flt(self.maximum_loan_amount):
			scaled = cint(flt(self.maximum_loan_amount) * flt(self.loan_amount) / flt(self.total_payable_amount))
			self.loan_amount = min(scaled, cint(self.loan_amount) - 1)
			self.get_repayment_details()
			attempts -= 1

		if flt(self.total_payable_amount) > flt(self.maximum_loan_amount):
			frappe.throw(
				_(
					"Total Payable Amount of {0}, interest included, exceeds the maximum of {1} as per proposed securities"
				).format(
					frappe.format_value(self.total_payable_amount, "Currency"),
					frappe.format_value(self.maximum_loan_amount, "Currency"),
				),
				title=_("Loan To Value ratio breach"),
			)

	def check_sanctioned_amount_limit(self):
		sanctioned_amount_limit = get_sanctioned_amount_limit(
			self.applicant_type, self.applicant, self.company
		)

		if sanctioned_amount_limit:
			total_loan_amount = get_total_loan_amount(self.applicant_type, self.applicant, self.company)
			tolerance_percentage = flt(
				frappe.db.get_value(
					"Loan Product", self.loan_product, "sanctioned_amount_tolerance_percentage"
				)
			)
			allowed_limit = flt(sanctioned_amount_limit) * (1 + tolerance_percentage / 100)

			if flt(self.loan_amount) + flt(total_loan_amount) > allowed_limit:
				frappe.throw(
					_("Sanctioned Amount limit crossed for {0} {1}").format(
						self.applicant_type, frappe.bold(self.applicant)
					)
				)

	def set_pledge_amount(self):
		for proposed_pledge in self.proposed_pledges:

			if not proposed_pledge.qty:
				frappe.throw(_("Qty is mandatory for loan security!"))

			if not proposed_pledge.loan_security_price:
				loan_security_price = get_loan_security_price(proposed_pledge.loan_security)

				if loan_security_price:
					proposed_pledge.loan_security_price = loan_security_price
				else:
					frappe.throw(
						_("No valid Loan Security Price found for {0}").format(
							frappe.bold(proposed_pledge.loan_security)
						)
					)

			proposed_pledge.amount = proposed_pledge.qty * proposed_pledge.loan_security_price
			proposed_pledge.post_haircut_amount = cint(
				proposed_pledge.amount - (proposed_pledge.amount * proposed_pledge.haircut / 100)
			)

	def get_repayment_details(self):
		if self.is_term_loan:
			if self.repayment_method == "Repay Over Number of Periods":
				emi_rounding_method = (
					frappe.db.get_value("Loan Product", self.loan_product, "emi_rounding_method")
					or "Round to Nearest"
				)
				self.repayment_amount = get_monthly_repayment_amount(
					self.loan_amount,
					self.rate_of_interest,
					get_instalment_count(self.repayment_periods, self.repayment_frequency),
					self.repayment_frequency or "Monthly",
					emi_rounding_method,
				)

			if self.repayment_method == "Repay Fixed Amount per Period":
				monthly_interest_rate = flt(self.rate_of_interest) / (12 * 100)
				if monthly_interest_rate:
					min_repayment_amount = self.loan_amount * monthly_interest_rate
					if self.repayment_amount - min_repayment_amount <= 0:
						frappe.throw(_("Repayment Amount must be greater than " + str(flt(min_repayment_amount, 2))))
					self.repayment_periods = math.ceil(
						(math.log(self.repayment_amount) - math.log(self.repayment_amount - min_repayment_amount))
						/ (math.log(1 + monthly_interest_rate))
					)
				else:
					self.repayment_periods = self.loan_amount / self.repayment_amount

			self.calculate_payable_amount()
		else:
			self.total_payable_amount = self.loan_amount

	def calculate_payable_amount(self):
		precision = cint(frappe.db.get_default("currency_precision")) or 2
		periodic_rate = flt(self.rate_of_interest) / (get_frequency(self.repayment_frequency or "Monthly") * 100)
		balance_amount = flt(self.loan_amount)
		self.total_payable_interest = 0

		while balance_amount > 0:
			interest_amount = flt(balance_amount * periodic_rate, precision)
			next_balance_amount = flt(balance_amount + interest_amount - self.repayment_amount, precision)
			if next_balance_amount >= balance_amount:
				self.throw_repayment_amount_too_low(interest_amount)

			balance_amount = next_balance_amount
			self.total_payable_interest = flt(self.total_payable_interest + interest_amount, precision)

		self.total_payable_amount = flt(self.loan_amount + self.total_payable_interest, precision)

	def throw_repayment_amount_too_low(self, interest_amount):
		currency = frappe.get_cached_value("Company", self.company, "default_currency")
		if self.repayment_method == "Repay Over Number of Periods":
			advice = _("Please reduce the Repayment Periods.")
		else:
			advice = _("Please increase the Repayment Amount.")

		frappe.throw(
			_("Repayment Amount {0} does not cover the interest of {1} for each period.").format(
				fmt_money(self.repayment_amount, currency=currency),
				fmt_money(interest_amount, currency=currency),
			)
			+ " "
			+ advice
		)

	def set_loan_amount(self):
		if self.is_secured_loan and not self.proposed_pledges:
			frappe.throw(_("Proposed Pledges are mandatory for secured Loans"))

		if self.is_secured_loan and self.proposed_pledges:
			self.maximum_loan_amount = 0
			for security in self.proposed_pledges:
				self.maximum_loan_amount += flt(security.post_haircut_amount)

		if not self.loan_amount and self.is_secured_loan and self.proposed_pledges:
			self.loan_amount = self.maximum_loan_amount
			self.flags.loan_amount_from_security = True


def get_instalment_count(repayment_months, repayment_frequency):
	"""Convert the tenure in months on the application to the number of instalments."""
	instalments = flt(repayment_months) * get_frequency(repayment_frequency or "Monthly") / 12
	return max(1, math.floor(instalments + 0.5))


@frappe.whitelist()
def create_loan(source_name: str, target_doc: str | None = None, submit: int = 0):
	frappe.has_permission("Loan", "create", throw=True)

	def update_accounts(source_doc, target_doc, source_parent):
		account_details = frappe.get_all(
			"Loan Product",
			fields=[
				"payment_account",
				"loan_account",
				"interest_income_account",
				"penalty_income_account",
			],
			filters={"name": source_doc.loan_product},
		)[0]

		if source_doc.is_secured_loan:
			target_doc.maximum_loan_amount = 0

		target_doc.payment_account = account_details.payment_account
		target_doc.loan_account = account_details.loan_account
		target_doc.interest_income_account = account_details.interest_income_account
		target_doc.penalty_income_account = account_details.penalty_income_account
		target_doc.loan_application = source_name

		if source_doc.is_term_loan and source_doc.repayment_method == "Repay Over Number of Periods":
			target_doc.repayment_periods = get_instalment_count(
				source_doc.repayment_periods, source_doc.repayment_frequency
			)

	doclist = get_mapped_doc(
		"Loan Application",
		source_name,
		{
			"Loan Application": {
				"doctype": "Loan",
				"validation": {"docstatus": ["=", 1], "status": ["=", "Approved"]},
				"postprocess": update_accounts,
			}
		},
		target_doc,
	)

	if submit:
		doclist.submit()

	return doclist


@frappe.whitelist()
def create_loan_security_assignment(loan_application: str | None = None, loan: str | None = None, securities: list | None = None, applicant_type: str | None = None, applicant: str | None = None, company: str | None = None):
	frappe.has_permission("Loan Security Assignment", "create", throw=True)

	if loan_application:
		frappe.has_permission("Loan Application", "read", doc=loan_application, throw=True)

		loan_application_doc = frappe.get_doc("Loan Application", loan_application)
		applicant_type, applicant, company = frappe.db.get_value("Loan Application", loan_application,
			["applicant_type", "applicant", "company"])
		securities = loan_application_doc.get("proposed_pledges")
	elif loan:
		frappe.has_permission("Loan", "read", doc=loan, throw=True)

		applicant_type, applicant, company = frappe.db.get_value("Loan", loan,
			["applicant_type", "applicant", "company"])
	elif not applicant:
		frappe.throw(_("Either Loan Application, Loan or Applicant details are required to create Loan Security Assignment"))


	lsa = frappe.new_doc("Loan Security Assignment")
	lsa.applicant_type = applicant_type
	lsa.applicant = applicant
	lsa.company = company
	lsa.loan_application = loan_application
	lsa.loan = loan

	for pledge in securities:
		lsa.append(
			"securities",
			{
				"loan_security": pledge.get("loan_security"),
				"qty": pledge.get("qty"),
				"loan_security_price": pledge.get("loan_security_price"),
				"haircut": pledge.get("haircut"),
				"lien_reference": pledge.get("lien_reference"),
				"mutual_fund_holding": pledge.get("mutual_fund_holding"),
				"purchase_date": pledge.get("purchase_date"),
			},
		)

	lsa.save()
	lsa.submit()

	message = _("Loan Security Assignment Created : {0}").format(lsa.name)
	frappe.msgprint(message)

	return lsa.name


# This is a sandbox method to get the proposed pledges
@frappe.whitelist()
def get_proposed_pledge(securities: str | list):
	if isinstance(securities, str):
		securities = json.loads(securities)

	proposed_pledges = {"securities": []}
	maximum_loan_amount = 0

	for security in securities:
		security = frappe._dict(security)
		if not security.qty and not security.amount:
			frappe.throw(_("Qty or Amount is mandatroy for loan security"))

		security.loan_security_price = get_loan_security_price(security.loan_security)

		if not security.qty:
			security.qty = cint(security.amount / security.loan_security_price)

		security.amount = security.qty * security.loan_security_price
		security.post_haircut_amount = cint(security.amount - (security.amount * security.haircut / 100))

		maximum_loan_amount += security.post_haircut_amount

		proposed_pledges["securities"].append(security)

	proposed_pledges["maximum_loan_amount"] = maximum_loan_amount

	return proposed_pledges


@frappe.whitelist()
def check_duplicate_customers(
	applicant_phone_number: str | None = None, applicant_email_address: str | None = None
):
	frappe.has_permission("Customer", "read", throw=True)

	# check if there are customer entries with the same email and/or phone
	customer_doc = frappe.qb.DocType("Customer")

	# matching any one condition will suffice
	conditions = []

	if applicant_phone_number:
		conditions.append((applicant_phone_number == customer_doc.mobile_no))

	if applicant_email_address:
		conditions.append(applicant_email_address == customer_doc.email_id)

	if conditions:
		query = frappe.qb.from_(customer_doc).where(Criterion.any(conditions)).select(customer_doc.name)
		duplicates = [i[0] for i in query.run(as_list=True)]
		return duplicates
	return []

# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe

CUSTOMER_TYPES = {"Individual": "Individual", "Business": "Company"}


def customer_for_email(email: str) -> str | None:
	if not email:
		return None

	# Customer.email_id is fetched from the primary contact and often empty, so match via Contact.
	linked = frappe.get_all(
		"Contact",
		filters=[
			["Contact Email", "email_id", "=", email],
			["Dynamic Link", "link_doctype", "=", "Customer"],
		],
		fields=["`tabDynamic Link`.link_name as customer"],
	)
	named = frappe.get_all("Customer", filters={"email_id": email}, pluck="name")
	candidates = dict.fromkeys([row.customer for row in linked] + named)

	return next((customer for customer in candidates if email_proven(customer, email)), None)


def email_proven(customer: str, email: str) -> bool:
	"""A borrower can type any email into their profile; only their login email was proven with a code."""
	logins = frappe.get_all("Portal User", filters={"parenttype": "Customer", "parent": customer}, pluck="user")
	if not logins:
		return True

	return bool(frappe.db.exists("User", {"name": ["in", logins], "email": email}))


def create_customer(customer_name: str, customer_type: str, email: str, mobile: str) -> str:
	"""Creates a primary Contact too, else customer_for_email cannot find it later."""
	# ignore_permissions below: sign-up makes the Customer for a borrower who has no rights yet; the caller has verified the email.
	customer = frappe.new_doc("Customer")
	customer.update({"customer_name": customer_name, "customer_type": customer_type})
	customer.insert(ignore_permissions=True)

	contact = frappe.new_doc("Contact")
	contact.first_name = customer_name
	if email:
		contact.append("email_ids", {"email_id": email, "is_primary": 1})
	if mobile:
		contact.append("phone_nos", {"phone": mobile, "is_primary_mobile_no": 1})
	contact.append("links", {"link_doctype": "Customer", "link_name": customer.name})
	contact.insert(ignore_permissions=True)

	customer.customer_primary_contact = contact.name
	customer.save(ignore_permissions=True)

	return customer.name


def customer_for_applicant(
	customer_name: str, applicant_type: str, email: str, mobile: str
) -> str:
	return customer_owning_email(email) or create_customer(
		customer_name, CUSTOMER_TYPES.get(applicant_type, "Individual"), email, mobile
	)


def customer_owning_email(email: str) -> str | None:
	"""The one unclaimed Customer whose primary address this is.

	Not customer_for_email: joining grants the Customer's loans, and any of its Contacts, such
	as a clerk or a shared inbox, could verify an address that matches there.
	"""
	if not email:
		return None

	contacts = frappe.get_all(
		"Contact Email",
		filters={"email_id": email, "is_primary": 1, "parenttype": "Contact"},
		pluck="parent",
	)
	owners = set(frappe.get_all("Customer", filters={"email_id": email}, pluck="name"))
	if contacts:
		owners.update(
			frappe.get_all("Customer", filters={"customer_primary_contact": ["in", contacts]}, pluck="name")
		)

	if len(owners) != 1:
		return None

	customer = owners.pop()
	# A Customer someone already logs in to is theirs; a second login is staff's to grant.
	if frappe.db.exists("Portal User", {"parenttype": "Customer", "parent": customer}):
		return None

	return customer


def link_portal_user(customer: str, user: str) -> bool:
	if not customer or not user or not frappe.db.exists("User", user):
		return False

	record = frappe.get_doc("Customer", customer)
	if any(row.user == user for row in record.portal_users):
		return False

	record.append("portal_users", {"user": user})
	# Callers decide who joins: a verified sign-up, or staff saving a Loan Application without Customer write.
	record.save(ignore_permissions=True)

	return True

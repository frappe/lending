import frappe


def execute():
	frappe.delete_doc("Number Card", "Last Interest Accrual", ignore_missing=True, force=True)

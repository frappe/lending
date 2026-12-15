import frappe

# EMI already pays interest and principal, so they are not added again (it would pay twice)
EMI_ORDER = (
	"EMI Offset Order",
	["EMI (Principal + Interest)", "Additional Interest", "Penalty", "Charges"],
)

# Settlement and write off pay the remaining principal through the Principal row
SETTLEMENT_ORDER = (
	"Settlement Offset Order",
	["Interest", "Principal", "Penalty", "Additional Interest", "Charges"],
)

FIELD_ORDER = {
	"collection_offset_sequence_for_standard_asset": EMI_ORDER,
	"collection_offset_sequence_for_sub_standard_asset": EMI_ORDER,
	"collection_offset_sequence_for_written_off_asset": SETTLEMENT_ORDER,
	"collection_offset_sequence_for_settlement_collection": SETTLEMENT_ORDER,
}


def execute():
	for title, components in (EMI_ORDER, SETTLEMENT_ORDER):
		make_offset_order(title, components)

	for fieldname, (title, _) in FIELD_ORDER.items():
		make_field_a_link(fieldname)
		set_order_on_companies(fieldname, title)

	frappe.clear_cache(doctype="Company")


def make_offset_order(title, components):
	if frappe.db.exists("Loan Demand Offset Order", title):
		return

	doc = frappe.new_doc("Loan Demand Offset Order")
	doc.title = title
	for demand_type in components:
		doc.append("components", {"demand_type": demand_type})
	doc.insert(ignore_permissions=True)


def make_field_a_link(fieldname):
	# v15 had these as Select fields with text like "IP...IP...IP...CCC"
	frappe.db.set_value(
		"Custom Field",
		{"dt": "Company", "fieldname": fieldname},
		{"fieldtype": "Link", "options": "Loan Demand Offset Order"},
	)


def set_order_on_companies(fieldname, title):
	# replace old text or empty value, keep a real order name
	Company = frappe.qb.DocType("Company")
	OffsetOrder = frappe.qb.DocType("Loan Demand Offset Order")
	field = Company[fieldname]
	(
		frappe.qb.update(Company)
		.set(field, title)
		.where(field.isnull() | field.notin(frappe.qb.from_(OffsetOrder).select(OffsetOrder.name)))
		.run()
	)

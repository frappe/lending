import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.custom.doctype.property_setter.property_setter import make_property_setter

from lending.portal.print_formats import ensure as ensure_print_formats

LOAN_CUSTOM_FIELDS = {
	"Sales Invoice": [
		{
			"fieldname": "loan",
			"label": "Loan",
			"fieldtype": "Link",
			"options": "Loan",
			"insert_after": "customer",
			"print_hide": 1,
		},
		{
			"fieldname": "loan_disbursement",
			"label": "Loan Disbursement",
			"fieldtype": "Link",
			"options": "Loan Disbursement",
			"insert_after": "loan",
			"read_only": 1,
			"print_hide": 1,
		},
		{
			"fieldname": "loan_repayment",
			"label": "Loan Repayment",
			"fieldtype": "Link",
			"options": "Loan Repayment",
			"insert_after": "loan_disbursement",
			"read_only": 1,
			"print_hide": 1,
		},
		{
			"fieldname": "value_date",
			"fieldtype": "Date",
			"label": "Value Date",
			"insert_after": "posting_date",
			"search_index": 1,
		},
	],
	"Company": [
		{
			"fieldname": "loan_tab",
			"fieldtype": "Tab Break",
			"label": "Lending",
			"insert_after": "default_scrap_warehouse",
		},
		{
			"fieldname": "loan_settings",
			"label": "Loan Settings",
			"fieldtype": "Section Break",
			"insert_after": "loan_tab",
		},
		{
			"fieldname": "loan_restructure_limit",
			"label": "Restructure Limit % (Overall)",
			"fieldtype": "Percent",
			"insert_after": "loan_settings",
		},
		{
			"fieldname": "watch_period_post_loan_restructure_in_days",
			"label": "Watch Period Post Loan Restructure (In Days)",
			"fieldtype": "Int",
			"insert_after": "loan_restructure_limit",
		},
		{
			"fieldname": "interest_day_count_convention",
			"label": "Interest Day-Count Convention",
			"fieldtype": "Select",
			"options": "Actual/365\nActual/Actual\n30/365\n30/360\nActual/360",
			"insert_after": "watch_period_post_loan_restructure_in_days",
		},
		{
			"fieldname": "min_days_bw_disbursement_first_repayment",
			"label": "Minimum days between Disbursement date and first Repayment date",
			"fieldtype": "Int",
			"insert_after": "interest_day_count_convention",
			"non_negative": 1,
		},
		{
			"fieldname": "loan_accrual_frequency",
			"label": "Loan Accrual Frequency",
			"fieldtype": "Select",
			"options": "Daily\nWeekly\nMonthly",
			"insert_after": "min_days_bw_disbursement_first_repayment",
		},
		{
			"fieldname": "loan_column_break",
			"fieldtype": "Column Break",
			"insert_after": "loan_accrual_frequency",
		},
		{
			"fieldname": "enable_loan_accounting",
			"label": "Enable Loan Accounting",
			"fieldtype": "Check",
			"insert_after": "loan_column_break",
		},
		{
			"fieldname": "enable_async_gl_reversal",
			"label": "Enable async reversal of GL for future demand and accruals",
			"fieldtype": "Check",
			"insert_after": "enable_loan_accounting",
		},
		{
			"fieldname": "async_gl_reversal_start_date",
			"label": "Async GL Reversal Start Date",
			"fieldtype": "Date",
			"depends_on": "enable_async_gl_reversal",
			"mandatory_depends_on": "enable_async_gl_reversal",
			"insert_after": "enable_async_gl_reversal",
		},
		{
			"fieldname": "loan_gl_consolidation",
			"label": "Consolidate Loan GL Monthly",
			"description": "Post a single consolidated GL voucher per month for Loan Interest Accrual and Loan Demand instead of one per accrual/demand. Daily accrual computation is unaffected.",
			"fieldtype": "Check",
			"insert_after": "async_gl_reversal_start_date",
		},
		{
			"fieldname": "loan_gl_consolidation_start_date",
			"label": "Loan GL Consolidation Start Date",
			"fieldtype": "Date",
			"depends_on": "loan_gl_consolidation",
			"mandatory_depends_on": "loan_gl_consolidation",
			"description": "Only accruals and demands with posting date on or after this date are deferred and consolidated. Earlier entries keep their daily GL.",
			"insert_after": "loan_gl_consolidation",
		},
		{
			"fieldname": "collection_offset_logic_based_on",
			"label": "Collection Offset Logic Based On",
			"fieldtype": "Select",
			"options": "NPA Flag\nDays Past Due",
			"insert_after": "async_gl_reversal_start_date",
		},
		{
			"fieldname": "days_past_due_threshold",
			"label": "Days Past Due Threshold",
			"fieldtype": "Int",
			"insert_after": "collection_offset_logic_based_on",
			"non_negative": 1,
		},
		{
			"fieldname": "days_past_due_threshold_for_auto_write_off",
			"label": "Days Past Due Threshold For Auto Write Off",
			"fieldtype": "Int",
			"insert_after": "days_past_due_threshold",
			"non_negative": 1,
		},
		{
			"fieldname": "collection_offset_sequence_for_sub_standard_asset",
			"label": "Collection Offset Sequence for Sub Standard Asset",
			"fieldtype": "Link",
			"options": "Loan Demand Offset Order",
			"insert_after": "days_past_due_threshold_for_auto_write_off",
		},
		{
			"fieldname": "collection_offset_sequence_for_standard_asset",
			"label": "Collection Offset Sequence for Standard Asset",
			"fieldtype": "Link",
			"options": "Loan Demand Offset Order",
			"insert_after": "collection_offset_sequence_for_sub_standard_asset",
		},
		{
			"fieldname": "collection_offset_sequence_for_written_off_asset",
			"label": "Collection Offset Sequence for Written Off Asset",
			"fieldtype": "Link",
			"options": "Loan Demand Offset Order",
			"insert_after": "collection_offset_sequence_for_standard_asset",
		},
		{
			"fieldname": "collection_offset_sequence_for_settlement_collection",
			"label": "Collection Offset Sequence for Settlement Collection",
			"fieldtype": "Link",
			"options": "Loan Demand Offset Order",
			"insert_after": "collection_offset_sequence_for_written_off_asset",
		},
		{
			"fieldname": "loan_section_break_2",
			"fieldtype": "Section Break",
			"insert_after": "collection_offset_sequence_for_settlement_collection",
		},
		{
			"fieldname": "loan_classification_ranges",
			"label": "Loan Classification Ranges",
			"fieldtype": "Table",
			"options": "Loan Classification Range",
			"insert_after": "loan_section_break_2",
		},
		{
			"fieldname": "irac_provisioning_configuration",
			"label": "IRAC Provisioning Configuration",
			"fieldtype": "Table",
			"options": "Loan IRAC Provisioning Configuration",
			"insert_after": "loan_classification_ranges",
		},
	],
	"Customer": [
		{
			"fieldname": "loan_details_tab",
			"label": "Loan Details",
			"fieldtype": "Tab Break",
			"insert_after": "email_id",
		},
		{
			"fieldname": "is_npa",
			"label": "Is NPA",
			"fieldtype": "Check",
			"insert_after": "loan_details_tab",
		},
	],
	"Item Default": [
		{
			"fieldname": "loan_defaults_section",
			"fieldtype": "Section Break",
			"label": "Loan Defaults",
			"insert_after": "deferred_revenue_account",
		},
		{
			"fieldname": "default_receivable_account",
			"fieldtype": "Link",
			"label": "Default Receivable Account",
			"options": "Account",
			"insert_after": "loan_defaults_section",
		},
		{
			"fieldname": "default_waiver_account",
			"fieldtype": "Link",
			"label": "Default Waiver Account",
			"options": "Account",
			"insert_after": "default_receivable_account",
		},
		{
			"fieldname": "column_break_yajs",
			"fieldtype": "Column Break",
			"insert_after": "default_waiver_account",
		},
		{
			"fieldname": "default_write_off_account",
			"fieldtype": "Link",
			"label": "Default Write Off Account",
			"options": "Account",
			"insert_after": "column_break_yajs",
		},
		{
			"fieldname": "default_suspense_account",
			"fieldtype": "Link",
			"label": "Default Suspense Account",
			"options": "Account",
			"insert_after": "default_write_off_account",
		},
	],
	"Journal Entry": [
		{
			"fieldname": "loan_transfer",
			"fieldtype": "Link",
			"label": "Loan Transfer",
			"insert_after": "naming_series",
			"options": "Loan Transfer",
			"search_index": 1,
		},
		{
			"fieldname": "loan",
			"fieldtype": "Link",
			"label": "Loan",
			"insert_after": "loan_transfer",
			"options": "Loan",
			"search_index": 1,
		},
		{
			"fieldname": "value_date",
			"fieldtype": "Date",
			"label": "Value Date",
			"insert_after": "posting_date",
			"search_index": 1,
		},
		{
			"fieldname": "process_loan_accounting_voucher",
			"fieldtype": "Link",
			"label": "Process Loan Accounting Voucher",
			"insert_after": "loan",
			"options": "Process Loan Accounting",
			"search_index": 1,
			"no_copy": 1,
			"read_only": 1,
		},
		{
			"fieldname": "process_loan_accounting_month_end",
			"fieldtype": "Date",
			"label": "Process Loan Accounting Month End",
			"insert_after": "process_loan_accounting_voucher",
			"search_index": 1,
			"no_copy": 1,
			"read_only": 1,
		},
	],
	"GL Entry": [
		{
			"fieldname": "value_date",
			"fieldtype": "Date",
			"label": "Value Date",
			"insert_after": "posting_date",
			"search_index": 1,
		},
	],
}


def make_property_setter_for_journal_entry():
	property_setter = frappe.db.get_value(
		"Property Setter",
		filters={
			"doc_type": "Journal Entry Account",
			"field_name": "reference_type",
			"property": "options",
		},
	)

	if property_setter:
		property_setter_doc = frappe.get_doc("Property Setter", property_setter)

		if "Loan Interest Accrual" not in property_setter_doc.value.split("\n"):
			property_setter_doc.value += "\n" + "Loan Interest Accrual"
			property_setter_doc.save()
	else:
		options = frappe.get_meta("Journal Entry Account").get_field("reference_type").options
		options += "\n" + "Loan Interest Accrual"

		make_property_setter(
			"Journal Entry Account",
			"reference_type",
			"options",
			options,
			"Text",
			validate_fields_for_doctype=False,
		)


def after_install():
	create_custom_fields(LOAN_CUSTOM_FIELDS, ignore_validate=True)
	make_property_setter_for_journal_entry()
	add_server_scripts()
	add_adverse_action_reasons()
	add_roles_and_workflows()
	ensure_print_formats()
	add_vehicle_finance_defaults()
	add_dsa_defaults()
	add_sourcing_channels()


def before_uninstall():
	delete_custom_fields(LOAN_CUSTOM_FIELDS)


# Shared with the patch that guards an older, unguarded copy of this script, so the two
# conditions cannot drift.
GUARDED_AGE_CONDITION = 'if doc.applicant_type == "Individual" and (doc.age or 0) < 18:'

LOAN_LEAD_RULE_SCRIPTS = {
	"Age validation for Loan Lead": f"""
{GUARDED_AGE_CONDITION}
	frappe.throw("Applicant should be at least 18 years old.")
""",
	"Cooling period validation for Loan Lead": """
# An applicant rejected within this many days is held back. 0 turns the rule off.
# Cooling Period (Days) on the lead's Loan Product overrides this when set.
cooling_period_days = 30

frappe.call(
	"lending.loan_origination.doctype.loan_lead.loan_lead.validate_cooling_period",
	loan_lead=doc.name,
	cooling_period_days=cooling_period_days,
)
""",
	"Live loan limit validation for Loan Lead": """
# An applicant already holding this many live loans is held back. 0 turns the rule off.
# This is the only place the limit is set; it applies to every Loan Product.
maximum_live_loans = 0

frappe.call(
	"lending.loan_origination.doctype.loan_lead.applicant_exposure.validate_live_loan_limit",
	loan_lead=doc.name,
	maximum_live_loans=maximum_live_loans,
)
""",
}


def add_server_scripts():
	"""Create any shipped rule script a site does not have yet.

	Idempotent, and never touches a script that already exists: once a site has edited
	the rule, its copy wins. Safe to call from install and from a patch.
	"""
	for name, script in LOAN_LEAD_RULE_SCRIPTS.items():
		if frappe.db.exists("Server Script", name):
			continue

		doc = frappe.new_doc("Server Script")
		doc.name = name
		doc.script_type = "Workflow Task"
		doc.script = script
		doc.save(ignore_permissions=True)


ADVERSE_ACTION_REASONS = {
	"LOW_BUREAU_SCORE": "Credit bureau score is below the minimum for this product.",
	"NO_CREDIT_HISTORY": "No credit bureau record was found for this applicant.",
	"INSUFFICIENT_INCOME": "Income is too low for the amount requested.",
	"EXCESSIVE_OBLIGATIONS": "Monthly obligations are too high against income.",
	"AGE_OUT_OF_RANGE": "Applicant's age is outside the range for this product.",
	"EMPLOYMENT_NOT_ELIGIBLE": "Employment type is not eligible for this product.",
	"LOAN_AMOUNT_TOO_HIGH": "Requested amount is above the limit for this applicant.",
	"TENURE_NOT_ELIGIBLE": "Requested tenure is outside the range for this product.",
	"INSUFFICIENT_SECURITY": "Security offered does not cover the amount requested.",
	"INCOMPLETE_INFORMATION": "Information needed to assess this application was not provided.",
}


def add_adverse_action_reasons():
	for reason_code, description in ADVERSE_ACTION_REASONS.items():
		if frappe.db.exists("Adverse Action Reason", reason_code):
			continue

		doc = frappe.new_doc("Adverse Action Reason")
		doc.reason_code = reason_code
		doc.description = description
		doc.insert(ignore_permissions=True)


PDD_DOCUMENT_TYPES = ("RC", "Tax Invoice", "Insurance Policy", "Hypothecation Endorsement", "Permit")


def add_vehicle_finance_defaults():
	for document_type in PDD_DOCUMENT_TYPES:
		if not frappe.db.exists("Loan Document Type", document_type):
			frappe.get_doc({"doctype": "Loan Document Type", "loan_document_type": document_type}).insert(
				ignore_permissions=True
			)

	if not frappe.db.exists("Loan Security Type", "Vehicle"):
		frappe.get_doc(
			{
				"doctype": "Loan Security Type",
				"loan_security_type": "Vehicle",
				"valuation_method": "Fixed Valuation",
				"is_vehicle": 1,
			}
		).insert(ignore_permissions=True)

	# ERPNext makes the root group in its setup wizard, so on a new site this waits for the first Company
	root = frappe.db.get_value("Supplier Group", {"is_group": 1, "parent_supplier_group": ("is", "not set")})
	for group in ("Vehicle Dealer", "Repo Agency", "Vehicle Yard"):
		if root and not frappe.db.exists("Supplier Group", group):
			frappe.get_doc(
				{"doctype": "Supplier Group", "supplier_group_name": group, "parent_supplier_group": root}
			).insert(ignore_permissions=True)

	# The item on the Sales Invoice that bills an OEM for subvention; the setup wizard makes the root
	# item group and the "Nos" unit
	item_group = frappe.db.get_value("Item Group", {"is_group": 1, "parent_item_group": ("is", "not set")})
	if item_group and frappe.db.exists("UOM", "Nos") and not frappe.db.exists("Item", "Vehicle Subvention"):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": "Vehicle Subvention",
				"item_name": "Vehicle Subvention",
				"item_group": item_group,
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"is_sales_item": 1,
				"is_purchase_item": 0,
			}
		).insert(ignore_permissions=True)


def add_sourcing_channels():
	# A connector is paid like a DSA, so it uses the DSA channel. A dealer is already recorded on
	# the Loan Vehicle, so the Dealer channel names no partner. The borrower portal files its leads
	# under Portal, and decisioning reads that channel to keep an unverified PAN to its own lead.
	channels = (
		("Direct", 0),
		("DSA", 1),
		("Dealer", 0),
		("Portal", 0),
	)
	for channel_name, sourced_by_partner in channels:
		if not frappe.db.exists("Sourcing Channel", channel_name):
			frappe.get_doc(
				{
					"doctype": "Sourcing Channel",
					"channel_name": channel_name,
					"sourced_by_partner": sourced_by_partner,
				}
			).insert(ignore_permissions=True)


def add_dsa_defaults():
	# The supplier group a DSA belongs to, and the item its commission is billed on; both wait for the
	# root groups and the "Nos" unit that ERPNext's setup wizard makes
	root = frappe.db.get_value("Supplier Group", {"is_group": 1, "parent_supplier_group": ("is", "not set")})
	if root and not frappe.db.exists("Supplier Group", "DSA"):
		frappe.get_doc(
			{"doctype": "Supplier Group", "supplier_group_name": "DSA", "parent_supplier_group": root}
		).insert(ignore_permissions=True)

	item_group = frappe.db.get_value("Item Group", {"is_group": 1, "parent_item_group": ("is", "not set")})
	if item_group and frappe.db.exists("UOM", "Nos") and not frappe.db.exists("Item", "DSA Commission"):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": "DSA Commission",
				"item_name": "DSA Commission",
				"item_group": item_group,
				"stock_uom": "Nos",
				"is_stock_item": 0,
				"is_sales_item": 0,
				"is_purchase_item": 1,
			}
		).insert(ignore_permissions=True)


def add_channel_defaults_for_company(doc, method=None):
	add_vehicle_finance_defaults()
	add_dsa_defaults()


LOAN_ROLES = (
	"Loan Manager",
	"Loan LOS User",
	"Loan Officer",
	"Loan Processor",
	"Loan Appraiser",
	"Loan Underwriter",
)

WORKFLOW_ACTIONS = (
	"Initiate",
	"Complete KYC",
	"Run Basic Rules",
	"Run Pre-Qualification Rules",
	"Run Knockout Rules",
	"Converted to Application",
)

TRANSITION_TASKS = {
	"Loan Lead Basic Rules": [
		{"task": "Server Script", "link": "Age validation for Loan Lead"},
		{"task": "Server Script", "link": "Cooling period validation for Loan Lead"},
		{"task": "Server Script", "link": "Live loan limit validation for Loan Lead"},
	],
	"Loan Lead Pre-Qualification Rules": [
		{"task": "Run Pre-Qualification Rules"},
		{"task": "Pull Credit Bureau Report"},
	],
	"Loan Lead Knockout Rules": [{"task": "Run Knockout Rules"}],
}

WORKFLOWS = [
	{
		"workflow_name": "Loan Application Workflow",
		"document_type": "Loan Application",
		"states": [
			{"state": "Draft", "doc_status": "0", "allow_edit": "Loan Officer"},
			{"state": "Initiated", "doc_status": "0", "allow_edit": "All"},
			{"state": "KYC Pending", "doc_status": "0", "allow_edit": "Loan Appraiser"},
			{"state": "Rejected", "doc_status": "1", "allow_edit": "All"},
			{"state": "KYC Complete", "doc_status": "1", "allow_edit": "Loan Underwriter"},
			{"state": "Approved", "doc_status": "1", "allow_edit": "All"},
		],
		"transitions": [
			{"state": "Draft", "action": "Initiate", "next_state": "Initiated", "allowed": "Loan Officer"},
			{"state": "Initiated", "action": "Review", "next_state": "KYC Pending", "allowed": "Loan Processor"},
			{"state": "Initiated", "action": "Reject", "next_state": "Rejected", "allowed": "Loan Processor"},
			{"state": "KYC Pending", "action": "Complete KYC", "next_state": "Approved", "allowed": "Loan Appraiser"},
			{"state": "KYC Pending", "action": "Reject", "next_state": "Rejected", "allowed": "Loan Appraiser"},
			{"state": "KYC Complete", "action": "Approve", "next_state": "Approved", "allowed": "Loan Underwriter"},
			{"state": "KYC Complete", "action": "Reject", "next_state": "Rejected", "allowed": "Loan Underwriter"},
		],
	},
	{
		"workflow_name": "Loan Lead Workflow",
		"document_type": "Loan Lead",
		"states": [
			{"state": "Incoming", "doc_status": "0", "allow_edit": "Loan Officer"},
			{"state": "Scrubbing", "doc_status": "0", "allow_edit": "Loan Officer"},
			{"state": "Pre-Qualification", "doc_status": "0", "allow_edit": "Loan Officer"},
			{"state": "Pre-Qualified", "doc_status": "0", "allow_edit": "Loan Officer"},
			{"state": "Qualified", "doc_status": "1", "allow_edit": "Loan Officer"},
			{"state": "Rejected", "doc_status": "1", "allow_edit": "Loan Officer"},
		],
		"transitions": [
			{
				"state": "Incoming",
				"action": "Run Basic Rules",
				"next_state": "Scrubbing",
				"allowed": "Loan Officer",
				"transition_tasks": "Loan Lead Basic Rules",
			},
			{
				"state": "Scrubbing",
				"action": "Run Pre-Qualification Rules",
				"next_state": "Pre-Qualification",
				"allowed": "Loan Officer",
				"transition_tasks": "Loan Lead Pre-Qualification Rules",
			},
			{
				"state": "Pre-Qualification",
				"action": "Run Knockout Rules",
				"next_state": "Pre-Qualified",
				"allowed": "Loan Officer",
				"transition_tasks": "Loan Lead Knockout Rules",
			},
			{
				"state": "Pre-Qualified",
				"action": "Converted to Application",
				"next_state": "Qualified",
				"allowed": "Loan Officer",
			},
			{"state": "Incoming", "action": "Reject", "next_state": "Rejected", "allowed": "Loan Officer"},
			{"state": "Scrubbing", "action": "Reject", "next_state": "Rejected", "allowed": "Loan Officer"},
			{"state": "Pre-Qualification", "action": "Reject", "next_state": "Rejected", "allowed": "Loan Officer"},
			{"state": "Pre-Qualified", "action": "Reject", "next_state": "Rejected", "allowed": "Loan Officer"},
		],
	},
]


def add_roles_and_workflows():
	for role in LOAN_ROLES:
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role}).insert(ignore_permissions=True)

	for action in WORKFLOW_ACTIONS:
		if not frappe.db.exists("Workflow Action Master", action):
			frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert(
				ignore_permissions=True
			)

	for name, tasks in TRANSITION_TASKS.items():
		if not frappe.db.exists("Workflow Transition Tasks", name):
			frappe.get_doc({"doctype": "Workflow Transition Tasks", "name": name, "tasks": tasks}).insert(
				ignore_permissions=True
			)

	for workflow in WORKFLOWS:
		if not frappe.db.exists("Workflow", workflow["workflow_name"]):
			add_workflow_states(workflow)
			frappe.get_doc({"doctype": "Workflow", **workflow}).insert(ignore_permissions=True)


def add_workflow_states(workflow):
	for row in workflow["states"]:
		if not frappe.db.exists("Workflow State", row["state"]):
			frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": row["state"]}).insert(
				ignore_permissions=True
			)


def delete_custom_fields(custom_fields):
	"""
	:param custom_fields: a dict like `{'Customer': [{fieldname: 'test', ...}]}`
	"""

	for doctypes, fields in custom_fields.items():
		if isinstance(fields, dict):
			# only one field
			fields = [fields]

		if isinstance(doctypes, str):
			# only one doctype
			doctypes = (doctypes,)

		for doctype in doctypes:
			frappe.db.delete(
				"Custom Field",
				{
					"fieldname": ("in", [field["fieldname"] for field in fields]),
					"dt": doctype,
				},
			)

			frappe.clear_cache(doctype=doctype)

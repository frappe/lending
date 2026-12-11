import frappe

from lending.patches.v16_0.convert_collection_offset_sequence_to_offset_order import (
	make_offset_order,
)
from lending.patches.v16_0.create_demands_for_v15_accrued_installments import (
	has_v15_accrual_columns,
)

# The order version 15 always used for demand loans
DEMAND_LOAN_ORDER = ("Demand Loan Offset Order", ["Penalty", "Interest", "Principal", "Charges"])
OFFSET_FIELDS = (
	"collection_offset_sequence_for_standard_asset",
	"collection_offset_sequence_for_sub_standard_asset",
)


def execute():
	"""The company's order pays EMI dues only. A demand loan has no EMI, so its payments went to
	principal and the interest stayed unpaid."""
	if not has_v15_accrual_columns():
		return

	products = frappe.get_all(
		"Loan Product", filters={"is_term_loan": 0}, fields=["name", *OFFSET_FIELDS]
	)
	if not products:
		return

	make_offset_order(*DEMAND_LOAN_ORDER)

	for product in products:
		blank_fields = {field: DEMAND_LOAN_ORDER[0] for field in OFFSET_FIELDS if not product[field]}
		if blank_fields:
			frappe.db.set_value("Loan Product", product.name, blank_fields, update_modified=False)

// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Vehicle Delivery Order", {
	setup(frm) {
		frm.set_query("loan", () => ({
			filters: { docstatus: 1, status: ["in", ["Sanctioned", "Partially Disbursed"]] },
		}));
		frm.set_query("dealer", () => ({ filters: { supplier_group: "Vehicle Dealer", disabled: 0 } }));
		frm.set_query("vehicle", "items", () => ({
			filters: { current_loan: frm.doc.loan, dealer: frm.doc.dealer },
		}));
	},
});

frappe.ui.form.on("Vehicle Delivery Order Item", {
	invoice_value: set_margin,
	finance_amount: set_margin,
});

function set_margin(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	frappe.model.set_value(cdt, cdn, "margin_money", flt(row.invoice_value) - flt(row.finance_amount));
}

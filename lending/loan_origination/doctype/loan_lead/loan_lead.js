// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Loan Lead", {
	setup(frm) {
		frm.set_query("dsa", () => ({ filters: { supplier_group: "DSA", disabled: 0 } }));
		frm.set_query("sourcing_channel", () => ({
			query: "lending.loan_origination.doctype.sourcing_channel.sourcing_channel.sourcing_channel_query",
			filters: { loan_product: frm.doc.loan_product },
		}));
	},
});

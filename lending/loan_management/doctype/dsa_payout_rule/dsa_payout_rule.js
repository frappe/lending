// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("DSA Payout Rule", {
	setup(frm) {
		frm.set_query("dsa", () => ({ filters: { supplier_group: "DSA", disabled: 0 } }));
	},
});

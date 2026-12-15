// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Subvention Scheme", {
	setup(frm) {
		frm.set_query("dealer", () => ({ filters: { supplier_group: "Vehicle Dealer", disabled: 0 } }));
	},
});

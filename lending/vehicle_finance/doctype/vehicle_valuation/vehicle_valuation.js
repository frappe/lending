// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Vehicle Valuation", {
	setup(frm) {
		// A repossessed vehicle is valued from its Vehicle Repossession, which sets the vehicle
		frm.set_query("vehicle", () => ({
			filters: frm.doc.vehicle_repossession
				? { status: "Repossessed" }
				: { status: "Proposed", asset_condition: ["!=", "New"] },
		}));
	},
});

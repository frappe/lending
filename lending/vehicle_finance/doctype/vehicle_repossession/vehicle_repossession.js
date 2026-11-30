// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Vehicle Repossession", {
	setup(frm) {
		frm.set_query("vehicle", () => ({ filters: { status: "Financed" } }));
		frm.set_query("repo_agency", () => ({ filters: { supplier_group: "Repo Agency", disabled: 0 } }));
		frm.set_query("yard", () => ({ filters: { supplier_group: "Vehicle Yard", disabled: 0 } }));
	},

	refresh(frm) {
		// The record of a repossession that took place is evidence and stays as it was saved
		const locked = frm.doc.status !== "Notice Sent";
		[
			"notice_date",
			"police_pre_intimation_date",
			"repossession_date",
			"repo_agency",
			"inventory_memo",
			"police_post_intimation_date",
		].forEach((field) => frm.set_df_property(field, "read_only", locked));

		if (frm.doc.status === "Repossessed") {
			frm.add_custom_button(__("Revalue Vehicle"), () =>
				frappe.new_doc("Vehicle Valuation", {
					vehicle: frm.doc.vehicle,
					vehicle_repossession: frm.doc.name,
				})
			);
		}
	},
});

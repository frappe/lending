// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Vehicle Repossession", {
	setup(frm) {
		frm.set_query("vehicle", () => ({ filters: { status: "Financed" } }));
		frm.set_query("repo_agency", () => ({ filters: { supplier_group: "Repo Agency", disabled: 0 } }));
		frm.set_query("yard", () => ({ filters: { supplier_group: "Vehicle Yard", disabled: 0 } }));
		frm.set_query("costs_payment_entry", () => ({
			filters: {
				docstatus: 1,
				payment_type: "Receive",
				party_type: frm.doc.applicant_type,
				party: frm.doc.applicant,
				company: frm.doc.company,
			},
		}));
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
			frm.add_custom_button(
				__("Vehicle Valuation"),
				() =>
					frappe.new_doc("Vehicle Valuation", {
						vehicle: frm.doc.vehicle,
						vehicle_repossession: frm.doc.name,
					}),
				__("Create")
			);

			// The server refuses a sale before the final notice period ends
			if (frm.doc.earliest_sale_date && frappe.datetime.get_today() >= frm.doc.earliest_sale_date) {
				frm.add_custom_button(
					__("Loan Security Sale"),
					() =>
						frappe
							.call({
								method: "lending.vehicle_finance.doctype.vehicle_repossession.vehicle_repossession.make_sale",
								args: { vehicle_repossession: frm.doc.name },
								freeze: true,
							})
							.then((r) => frappe.set_route("Form", "Loan Security Sale", r.message)),
					__("Create")
				);
			}

			frm.add_custom_button(__("Release to Borrower"), () => release_vehicle(frm), __("Status"));
		}

		// A sold or released case is closed; only cancelling the sale reopens one
		if (["Sold", "Released"].includes(frm.doc.status)) {
			frm.disable_save();
		}
	},

	yard(frm) {
		// The vehicle usually goes from the street to the yard the same day
		if (frm.doc.yard && !frm.doc.yard_in_date && frm.doc.repossession_date) {
			frm.set_value("yard_in_date", frm.doc.repossession_date);
		}
	},
});

frappe.ui.form.on("Vehicle Repossession Cost", {
	cost_type(frm, cdt, cdn) {
		// The repo agency bills its fee and the towing
		const row = locals[cdt][cdn];
		if (["Agency Fee", "Towing"].includes(row.cost_type) && !row.supplier && frm.doc.repo_agency) {
			frappe.model.set_value(cdt, cdn, "supplier", frm.doc.repo_agency);
		}
	},
});

function release_vehicle(frm) {
	frappe.prompt(
		{
			fieldname: "release_date",
			fieldtype: "Date",
			label: __("Release Date"),
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		({ release_date }) =>
			// Costs Paid By is read from the saved case
			(frm.is_dirty() ? frm.save() : Promise.resolve())
				.then(() =>
					frappe.call({
						method: "lending.vehicle_finance.doctype.vehicle_repossession.vehicle_repossession.release_vehicle",
						args: { vehicle_repossession: frm.doc.name, release_date },
						freeze: true,
					})
				)
				.then(() => frm.reload_doc()),
		__("Release the Vehicle to the Borrower"),
		__("Release")
	);
}

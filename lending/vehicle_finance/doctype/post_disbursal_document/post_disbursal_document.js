// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Post Disbursal Document", {
	refresh(frm) {
		if (frm.is_new() || !["Pending", "Overdue", "Received"].includes(frm.doc.status)) {
			return;
		}

		if (frm.doc.status !== "Received") {
			frm.add_custom_button(__("Mark Received"), () => update_status(frm, "Received"), __("Status"));
		}

		// The server allows only a Loan Manager to verify or waive
		if (frappe.user.has_role("Loan Manager") || frappe.session.user === "Administrator") {
			frm.add_custom_button(__("Verify"), () => update_status(frm, "Verified"), __("Status"));
			frm.add_custom_button(
				__("Waive"),
				() =>
					frappe.prompt(
						{
							fieldname: "waiver_reason",
							fieldtype: "Small Text",
							label: __("Waiver Reason"),
							reqd: 1,
						},
						({ waiver_reason }) => update_status(frm, "Waived", waiver_reason),
						__("Waive Document")
					),
				__("Status")
			);
		}
	},
});

function update_status(frm, status, waiver_reason) {
	// The file, received date and RC details are read from the saved document
	(frm.is_dirty() ? frm.save() : Promise.resolve())
		.then(() =>
			frappe.call({
				method: "lending.vehicle_finance.doctype.post_disbursal_document.post_disbursal_document.update_status",
				args: { post_disbursal_document: frm.doc.name, status, waiver_reason },
				freeze: true,
			})
		)
		.then(() => frm.reload_doc());
}

// Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on('Loan Security Assignment', {
	refresh: function(frm) {
		frm.set_query("loan_security", "securities", () => {
			return {
				query: "lending.vehicle_finance.loan_hooks.pledge_security_query",
				filters: {
					applicant_type: frm.doc.applicant_type,
					applicant: frm.doc.applicant
				}
			};
		});

		if (frm.doc.status === "Release Requested") {
			frm.add_custom_button(__("Release"), function() {
				frm.trigger("release_loan_security_assignment");
			})
		}
	},

	calculate_amounts: function(frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'amount', row.qty * row.loan_security_price);
		frappe.model.set_value(cdt, cdn, 'post_haircut_amount', cint(row.amount - (row.amount * row.haircut/100)));

		let amount = 0;
		let maximum_amount = 0;
		$.each(frm.doc.securities || [], function(i, item){
			amount += item.amount;
			maximum_amount += item.post_haircut_amount;
		});

		frm.set_value('total_security_value', amount);
		frm.set_value('maximum_loan_value', maximum_amount);
	},

	release_loan_security_assignment: function(frm) {
		frappe.prompt({
			fieldname: "release_reference",
			fieldtype: "Data",
			label: __("Release Reference"),
			description: __("Optional. The depository unpledge number, the gold handover receipt or the mortgage release deed number."),
		}, function (values) {
			frappe.call({
				args: {
					"loan_security_assignment": frm.doc.name,
					"release_reference": values.release_reference,
				},
				method: "lending.loan_management.doctype.loan_security_assignment.loan_security_assignment.release_loan_security_assignment",
				callback: function(r) {
					frm.reload_doc();
				}
			})
		}, __("Release Loan Security Assignment"), __("Release"))
	},
});

frappe.ui.form.on("Pledge", {
	loan_security: function(frm, cdt, cdn) {
		let row = locals[cdt][cdn];

		if (row.loan_security) {
			frappe.call({
				method: "lending.loan_management.doctype.loan_security.loan_security.get_loan_security_price_or_value",
				args: {
					loan_security: row.loan_security
				},
				callback: function(r) {
					if (r.message['qty']) {
						frappe.model.set_value(cdt, cdn, 'qty', r.message['qty']);
					}

					frappe.model.set_value(cdt, cdn, 'loan_security_price', r.message['value']);
					frm.events.calculate_amounts(frm, cdt, cdn);
				}
			});

			// A vehicle's haircut comes from the loan product's LTV rules, not from the security
			frappe.call({
				method: "lending.vehicle_finance.loan_hooks.get_vehicle_pledge_values",
				args: {
					loan_security: row.loan_security,
					loan: frm.doc.loan,
					loan_application: frm.doc.loan_application
				},
				callback: function(r) {
					if (r.message.vehicle && r.message.haircut !== null) {
						frappe.model.set_value(cdt, cdn, 'haircut', r.message.haircut)
							.then(() => frm.events.calculate_amounts(frm, cdt, cdn));
					}
				}
			});
		}
	},

	qty: function(frm, cdt, cdn) {
		frm.events.calculate_amounts(frm, cdt, cdn);
	},

	loan_security_price: function(frm, cdt, cdn) {
		frm.events.calculate_amounts(frm, cdt, cdn);
	},
});

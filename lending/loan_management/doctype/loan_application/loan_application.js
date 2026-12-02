// Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

lending.common.setup_filters("Loan Application");

frappe.ui.form.on('Loan Application', {
	setup: function (frm) {
		frm.set_query("dsa", () => ({ filters: { supplier_group: "DSA", disabled: 0 } }));
		frm.set_query("sourcing_channel", () => ({
			query: "lending.loan_origination.doctype.sourcing_channel.sourcing_channel.sourcing_channel_query",
			filters: { loan_product: frm.doc.loan_product }
		}));
		frm.make_methods = {
			'Loan': function () { frm.trigger('create_loan') },
			'Loan Security Assignment': function () { frm.trigger('create_loan_security_assignment_from_loan_application') },
		}

		frm.can_make_methods = {
			'Loan': function (frm) {
				return frm.doc.status === "Approved" && frm.doc.docstatus === 1;
			},
			'Loan Security Assignment': function (frm) {
				return frm.doc.status === "Approved" && frm.doc.docstatus === 1;
			}
		};
	},
	refresh: function (frm) {
		frm.trigger("toggle_applicant_type");
		frm.trigger("toggle_fields");
		frm.trigger("add_toolbar_buttons");
		frm.set_query("vehicle", "proposed_pledges", () => {
			return {
				filters: {
					status: "Proposed",
					applicant: frm.doc.applicant
				}
			};
		});
		frm.set_query('loan_product', () => {
			return {
				filters: {
					company: frm.doc.company
				}
			};
		});
	},
	repayment_method: function (frm) {
		frm.doc.repayment_amount = frm.doc.repayment_periods = "";
		frm.set_value("repayment_frequency", "Monthly");
		frm.trigger("toggle_fields");
		frm.trigger("toggle_required");
	},
	toggle_applicant_type: function (frm) {
		frappe.db.get_single_value("Loan Origination Settings", "employee_loans").then((value) => {
			const show = cint(value) || frm.doc.applicant_type === "Employee";
			frm.set_df_property("applicant_type", "hidden", show ? 0 : 1);
		});
	},
	toggle_fields: function (frm) {
		frm.toggle_enable("repayment_amount", frm.doc.repayment_method == "Repay Fixed Amount per Period")
		frm.toggle_enable("repayment_periods", frm.doc.repayment_method == "Repay Over Number of Periods")
	},
	toggle_required: function (frm) {
		frm.toggle_reqd("repayment_amount", cint(frm.doc.repayment_method == 'Repay Fixed Amount per Period'))
		frm.toggle_reqd("repayment_periods", cint(frm.doc.repayment_method == 'Repay Over Number of Periods'))
	},
	add_toolbar_buttons: function (frm) {
		if (frm.doc.status == "Approved" && frm.doc.docstatus == 1) {

			if (frm.doc.is_secured_loan) {
				frm.add_custom_button(__('Loan Security Assignment'), function () {
					frm.trigger('create_loan_security_assignment_from_loan_application');
				}, __('Create'))
			}

			frappe.db.get_value("Loan", { "loan_application": frm.doc.name }, "name", (r) => {
				if (Object.keys(r).length === 0) {
					frm.add_custom_button(__('Loan'), function () {
						frm.trigger('create_loan');
					}, __('Create'))
				} else {
					frm.set_df_property('status', 'read_only', 1);
				}
			});
		}
	},
	create_loan: function (frm) {
		if (frm.doc.status != "Approved") {
			frappe.throw(__("Cannot create loan until application is approved"));
		}

		frappe.model.open_mapped_doc({
			method: 'lending.loan_management.doctype.loan_application.loan_application.create_loan',
			frm: frm
		});
	},
	create_loan_security_assignment_from_loan_application: function (frm) {

		if (!frm.doc.is_secured_loan) {
			frappe.throw(__("Loan Security Assignment can only be created for secured loans"));
		}

		frappe.call({
			method: "lending.loan_management.doctype.loan_application.loan_application.create_loan_security_assignment",
			args: {
				loan_application: frm.doc.name
			},
			callback: function (r) {
				frappe.set_route("Form", "Loan Security Assignment", r.message);
			}
		})
	},
	is_term_loan: function (frm) {
		frm.set_df_property('repayment_method', 'hidden', 1 - frm.doc.is_term_loan);
		frm.set_df_property('repayment_method', 'reqd', frm.doc.is_term_loan);
	},
	is_secured_loan: function (frm) {
		frm.set_df_property('proposed_pledges', 'reqd', frm.doc.is_secured_loan);
	},

	calculate_amounts: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'amount', row.qty * row.loan_security_price);
		frappe.model.set_value(cdt, cdn, 'post_haircut_amount', cint(row.amount - (row.amount * row.haircut / 100)));

		let maximum_amount = 0;

		$.each(frm.doc.proposed_pledges || [], function (i, item) {
			maximum_amount += item.post_haircut_amount;
		});

		if (flt(maximum_amount)) {
			frm.set_value('maximum_loan_amount', flt(maximum_amount));
		}
	},

	applicant_phone_number: function (frm) {
		frm.trigger("check_applicant");
	},
	applicant_email_address: function (frm) {
		frm.trigger("check_applicant")
	},
	check_applicant: function (frm) {
		if (!frm.doc.applicant && frm.doc.applicant_type === "Customer") {
			frappe.call({
				method: "lending.loan_management.doctype.loan_application.loan_application.check_duplicate_customers",
				args: {
					applicant_phone_number: frm.doc.applicant_phone_number,
					applicant_email_address: frm.doc.applicant_email_address
				},
				callback: function (r) {
					const duplicates = r.message;
					if (duplicates.length > 0) {
						frappe.confirm(__("There already exists a borrower with the same contact details. Do you want to fetch the borrower here?"),
							() => {
								frappe.db.get_doc("Customer", duplicates[0]).then((customer) => {
									frm.set_value("applicant", customer.name);
									frm.set_value("applicant_phone_number", customer.mobile_no);
									frm.set_value("applicant_email_address", customer.email_id);
									if (customer.customer_primary_address) {
										frappe.db.get_doc("Address", customer.customer_primary_address).then((address) => {
											frm.set_value("address_line_1", address.address_line1);
											frm.set_value("address_line_2", address.address_line2);
											frm.set_value("zip_code", address.pincode);
											frm.set_value("city", address.city);
											frm.set_value("state", address.state);
											frm.set_value("country", address.country);
										});
									};
									if (customer.customer_primary_contact) {
										frappe.db.get_doc("Contact", customer.customer_primary_contact).then((contact) => {
											frm.set_value("applicant_name", contact.first_name);
										});
									}
								});
							}
						)
					}
				}
			})
		}
	},

});

frappe.ui.form.on("Proposed Pledge", {
	loan_security: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];

		if (!row.loan_security) {
			return;
		}

		// A vehicle's security has no market price: hand over to the vehicle handler instead
		frappe.db.get_value("Loan Security", row.loan_security, "vehicle", (r) => {
			if (r.vehicle) {
				frappe.model.set_value(cdt, cdn, "vehicle", r.vehicle);
				return;
			}

			frappe.model.set_value(cdt, cdn, "vehicle", null);
			frappe.call({
				method: "lending.loan_management.doctype.loan_security_price.loan_security_price.get_loan_security_price",
				args: {
					loan_security: row.loan_security
				},
				callback: function (r) {
					frappe.model.set_value(cdt, cdn, 'loan_security_price', r.message);
					frm.events.calculate_amounts(frm, cdt, cdn);
				}
			})
		});
	},

	vehicle: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];

		if (row.vehicle) {
			frappe.db.get_value("Loan Vehicle", row.vehicle, ["loan_security", "asset_value"], (r) => {
				frappe.model.set_value(cdt, cdn, {
					loan_security: r.loan_security,
					qty: 1,
					loan_security_price: r.asset_value
				});
			});
		}
	},

	qty: function (frm, cdt, cdn) {
		frm.events.calculate_amounts(frm, cdt, cdn);
	},

	loan_security_price: function (frm, cdt, cdn) {
		frm.events.calculate_amounts(frm, cdt, cdn);
	},
})

// Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

lending.common.setup_filters("Loan");

const loan_application_fields = ["loan_product", "loan_amount", "repayment_method",
	"monthly_repayment_amount", "repayment_periods", "rate_of_interest", "is_secured_loan", "applicant", "applicant_type", "maximum_loan_amount"]

frappe.ui.form.on('Loan', {
	setup: function(frm) {
		frm.set_query("dsa", () => ({ filters: { supplier_group: "DSA", disabled: 0 } }));
		frm.make_methods = {
			'Loan Disbursement': function() { frm.trigger('make_loan_disbursement') },
			'Loan Security Release': function() { frm.trigger('create_loan_security_release') },
			'Loan Write Off': function() { frm.trigger('make_loan_write_off_entry') }
		}
	},
	onload: function (frm) {
		if (frm.doc.__islocal) {
			frm.trigger("loan_application")
		}

		// Ignore Loan Security Assignment on cancel of loan
		frm.ignore_doctypes_on_cancel_all = ["Loan Security Assignment", "Loan Repayment Schedule", "Sales Invoice",
			"Loan Transfer", "Journal Entry"];

		frm.set_query("loan_application", function () {
			return {
				"filters": {
					"applicant": frm.doc.applicant,
					"docstatus": 1,
					"status": "Approved"
				}
			};
		});

		frm.set_query("loan_product", function () {
			return {
				"filters": {
					"company": frm.doc.company
				}
			};
		});

		$.each(["penalty_income_account", "interest_income_account"], function(i, field) {
			frm.set_query(field, function () {
				return {
					"filters": {
						"company": frm.doc.company,
						"root_type": "Income",
						"is_group": 0
					}
				};
			});
		});

		$.each(["payment_account", "loan_account", "disbursement_account"], function (i, field) {
			frm.set_query(field, function () {
				return {
					"filters": {
						"company": frm.doc.company,
						"root_type": "Asset",
						"is_group": 0
					}
				};
			});
		})

	},

	skip_installment: function (frm) {
		frappe.new_doc("Loan Installment Skip Request", { loan: frm.doc.name });
	},

	refresh: function (frm) {
		if (frm.doc.repayment_schedule_type == "Pro-rated calendar months") {
			frm.set_df_property("repayment_start_date", "label", "Interest Calculation Start Date");
		}

		if (frm.doc.docstatus == 1) {
			if (["Disbursed", "Partially Disbursed"].includes(frm.doc.status) && (!frm.doc.repay_from_salary)) {
				frm.add_custom_button(__('Request Loan Closure'), function() {
					frm.trigger("request_loan_closure");
				},__('Status'));

				frm.add_custom_button(__('Loan Repayment'), function() {
					frm.trigger("make_repayment_entry");
				},__('Create'));
			}

			if (["Sanctioned", "Partially Disbursed", "Active"].includes(frm.doc.status)) {
				frm.add_custom_button(__('Loan Disbursement'), function() {
					frm.trigger("make_loan_disbursement");
				},__('Create'));
			}

			if (frm.doc.status == "Loan Closure Requested") {
				frm.add_custom_button(__('Loan Security Release'), function() {
					frm.trigger("create_loan_security_release");
				},__('Create'));
			}

			if (["Loan Closure Requested", "Disbursed", "Partially Disbursed"].includes(frm.doc.status)) {
				frm.add_custom_button(__('Loan Write Off'), function() {
					frm.trigger("make_loan_write_off_entry");
				},__('Create'));

				frm.add_custom_button(__('Loan Refund'), function() {
					frm.trigger("make_loan_refund");
				},__('Create'));
			}

			if (frm.doc.status == "Loan Closure Requested" && frm.doc.is_term_loan && !frm.doc.is_secured_loan) {
				frm.add_custom_button(__('Close Loan'), function() {
					frm.trigger("close_unsecured_term_loan");
				},__('Status'));
			}
		}

		if (frm.doc.docstatus == 1 && frm.doc.is_term_loan && frm.doc.status == "Disbursed") {
			frm.add_custom_button(__('Installment Skip Request'), function() {
				frm.trigger("skip_installment");
			}, __('Create'));
		}

		if (frm.doc.docstatus == 1 && frm.doc.is_secured_loan
			&& ["Closed", "Loan Closure Requested", "Settled"].includes(frm.doc.status)) {
			frappe.db.count("Loan Vehicle", {
				filters: { current_loan: frm.doc.name, noc_issued_on: ["is", "not set"], status: ["in", ["Financed", "Released"]] }
			}).then((count) => {
				if (count) {
					frm.add_custom_button(__('Issue NOC'), function() {
						frappe.call({
							method: "lending.vehicle_finance.loan_hooks.issue_noc",
							args: { loan: frm.doc.name },
							freeze: true,
							callback: function(r) {
								frappe.msgprint(__("NOC issued for {0}", [r.message.join(", ")]));
								frm.reload_doc();
							}
						});
					}, __('Status'));
				}
			});
		}

		if (frm.doc.docstatus == 1 && frm.doc.is_secured_loan
			&& ["Sanctioned", "Partially Disbursed"].includes(frm.doc.status)) {
			frappe.db.get_list("Loan Vehicle", {
				filters: { current_loan: frm.doc.name, dealer: ["is", "set"] },
				fields: ["dealer"],
				limit: 0,
			}).then((vehicles) => {
				const dealers = [...new Set(vehicles.map((vehicle) => vehicle.dealer))];
				if (!dealers.length) {
					return;
				}
				frm.add_custom_button(__('Delivery Order'), function() {
					const open_order = (dealer) => frappe.model.open_mapped_doc({
						method: "lending.vehicle_finance.doctype.vehicle_delivery_order.vehicle_delivery_order.make_delivery_order",
						frm: frm,
						args: { dealer: dealer },
					});
					if (dealers.length == 1) {
						open_order(dealers[0]);
						return;
					}
					frappe.prompt({
						fieldname: "dealer",
						fieldtype: "Select",
						label: __("Dealer"),
						options: dealers,
						reqd: 1,
					}, (values) => open_order(values.dealer), __("Pick the Dealer"));
				}, __('Create'));
			});
		}

		if (frm.doc.docstatus == 1 && frm.doc.is_secured_loan) {
			frm.add_custom_button(__('Loan Security Ledger'), function() {
				frappe.route_options = {
					loan: frm.doc.name,
				};
				frappe.set_route("query-report", "Loan Security Ledger");
			}, __("View"));
		}

		frm.trigger("toggle_fields");
		frm.trigger("add_dashboard_stats");
	},

	add_dashboard_stats: function(frm) {
		if (frm.doc.docstatus == 1 && frm.doc.status == "Disbursed") {
			if (frm.doc.__onload && frm.doc.__onload.dashboard_info) {
				let loan_info = frm.doc.__onload.dashboard_info;
				frm.dashboard.add_indicator(
					__("Disbursed Amount: {0}", [
						format_currency(
							loan_info["total_principal"],
							loan_info["currency"]
						),
					]),
					"blue"
				);

				frm.dashboard.add_indicator(
					__("Pending Principal: {0}", [
						format_currency(
							loan_info["pending_principal"],
							loan_info["currency"]
						),
					]),
					"orange"
				);
			}
		}
	},
	repayment_schedule_type: function(frm) {
		if (frm.doc.repayment_schedule_type == "Pro-rated calendar months") {
			frm.set_df_property("repayment_start_date", "label", "Interest Calculation Start Date");
		} else {
			frm.set_df_property("repayment_start_date", "label", "Repayment Start Date");
		}
	},

	loan_product: function(frm) {
		frm.toggle_reqd("repayment_method", frm.doc.is_term_loan && (frm.doc.repayment_schedule_type != "Line of Credit"));
		frm.toggle_display("repayment_method", frm.doc.is_term_loan);
		frm.toggle_display("repayment_periods", frm.doc.is_term_loan);
	},


	make_loan_disbursement: function (frm) {
		frappe.call({
			args: {
				"loan": frm.doc.name,
				"company": frm.doc.company,
				"applicant_type": frm.doc.applicant_type,
				"applicant": frm.doc.applicant,
				"posting_date": frm.doc.posting_date,
				"repayment_start_date": frm.doc.repayment_start_date,
				"disbursement_amount": frm.doc.loan_amount - frm.doc.disbursed_amount > 0 ?
					frm.doc.loan_amount - frm.doc.disbursed_amount : 0,
				"as_dict": 1,
				"repayment_frequency": frm.doc.repayment_frequency,
				"is_term_loan": frm.doc.is_term_loan
			},
			method: "lending.loan_management.doctype.loan.loan.make_loan_disbursement",
			callback: function (r) {
				if (r.message)
					var doc = frappe.model.sync(r.message)[0];
				frappe.set_route("Form", doc.doctype, doc.name);
			}
		})
	},

	make_repayment_entry: function(frm) {
		frappe.call({
			args: {
				"loan": frm.doc.name,
				"applicant_type": frm.doc.applicant_type,
				"applicant": frm.doc.applicant,
				"loan_product": frm.doc.loan_product,
				"company": frm.doc.company,
				"as_dict": 1
			},
			method: "lending.loan_management.doctype.loan.loan.make_repayment_entry",
			callback: function (r) {
				if (r.message)
					var doc = frappe.model.sync(r.message)[0];
				frappe.set_route("Form", doc.doctype, doc.name);
			}
		})
	},

	make_loan_write_off_entry: function(frm) {
		frappe.call({
			args: {
				"loan": frm.doc.name,
				"company": frm.doc.company,
				"as_dict": 1
			},
			method: "lending.loan_management.doctype.loan.loan.make_loan_write_off",
			callback: function (r) {
				if (r.message)
					var doc = frappe.model.sync(r.message)[0];
				frappe.set_route("Form", doc.doctype, doc.name);
			}
		})
	},

	make_loan_refund: function(frm) {
		frappe.call({
			args: {
				"loan": frm.doc.name
			},
			method: "lending.loan_management.doctype.loan.loan.make_refund_jv",
			callback: function (r) {
				if (r.message) {
					let doc = frappe.model.sync(r.message)[0];
					frappe.set_route("Form", doc.doctype, doc.name);
				}
			}
		})
	},

	close_unsecured_term_loan: function(frm) {
		frappe.call({
			args: {
				"loan": frm.doc.name
			},
			method: "lending.loan_management.doctype.loan.loan.close_unsecured_term_loan",
			callback: function () {
				frm.refresh();
			}
		})
	},

	request_loan_closure: function(frm) {
		frappe.confirm(__("Do you really want to close this loan"),
			function() {
				frappe.call({
					args: {
						'loan': frm.doc.name
					},
					method: "lending.loan_management.doctype.loan.loan.request_loan_closure",
					callback: function() {
						frm.reload_doc();
					}
				});
			}
		);
	},

	create_loan_security_release: function(frm) {
		frappe.call({
			method: "lending.loan_management.doctype.loan.loan.unpledge_security",
			args : {
				"loan": frm.doc.name,
				"as_dict": 1
			},
			callback: function(r) {
				if (r.message)
					var doc = frappe.model.sync(r.message)[0];
				frappe.set_route("Form", doc.doctype, doc.name);
			}
		})
	},

	loan_application: function (frm) {
		if(frm.doc.loan_application){
			return frappe.call({
				method: "lending.loan_management.doctype.loan.loan.get_loan_application",
				args: {
					"loan_application": frm.doc.loan_application
				},
				callback: function (r) {
					if (!r.exc && r.message) {
						loan_application_fields.forEach(field => {
							frm.set_df_property(field, 'read_only', 1);
							frm.set_value(field, r.message[field]);
						});
						if (frm.doc.is_secured_loan) {
							$.each(r.message.proposed_pledges, function(i, d) {
								let row = frm.add_child("securities");
								row.loan_security = d.loan_security;
								row.qty = d.qty;
								row.loan_security_price = d.loan_security_price;
								row.amount = d.amount;
								row.haircut = d.haircut;
							});

							frm.refresh_fields("securities");
						}
					}
				}
			});
		}
		else {
			loan_application_fields.forEach(field => {
				frm.set_df_property(field, 'read_only', 0);
			});
		}
	},

	repayment_method: function (frm) {
		frm.trigger("toggle_fields")
	},

	toggle_fields: function (frm) {
		frm.toggle_enable("monthly_repayment_amount", frm.doc.repayment_method == "Repay Fixed Amount per Period")
		frm.toggle_enable("repayment_periods", frm.doc.repayment_method == "Repay Over Number of Periods")
	}
});

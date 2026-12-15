// Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

lending.common.setup_filters("Loan Disbursement");

frappe.ui.form.on('Loan Disbursement', {
	setup(frm) {
		frm.ignore_doctypes_on_cancel_all = ["Loan Security Deposit", "Loan Repayment Schedule",
			"Sales Invoice", "Loan Interest Accrual", "Loan Demand", "Loan Restructure", "Loan Repayment", "Process Loan Classification"];
		frm.set_query("payee", () => {
			const filters = { supplier_group: "Vehicle Dealer", disabled: 0 };
			// Only the dealers that sold a vehicle on this loan; the server refuses any other
			if (frm.doc.against_loan && frm.loan_dealers) {
				filters.name = ["in", frm.loan_dealers];
			}
			return { filters };
		});
		frm.set_query("delivery_order", () => ({
			filters: {
				loan: frm.doc.against_loan,
				dealer: frm.doc.payee,
				docstatus: 1,
				posting_date: ["<=", frm.doc.disbursement_date || frappe.datetime.get_today()],
				valid_till: [">=", frm.doc.disbursement_date || frappe.datetime.get_today()],
			},
		}));
	},
	against_loan(frm) {
		frm.loan_dealers = null;
		if (frm.doc.against_loan) {
			fill_dealer_payout(frm);
		}
	},
	payee_type(frm) {
		if (frm.doc.payee_type === "Dealer") {
			fill_dealer_payout(frm);
		}
	},
	payee(frm) {
		frm.set_value("delivery_order", null);
		if (frm.doc.payee) {
			fill_dealer_payout(frm);
		}
	},
	disbursement_date(frm) {
		if (frm.doc.payee_type === "Dealer" && frm.doc.payee && !frm.doc.delivery_order) {
			fill_dealer_payout(frm);
		}
	},
	delivery_order(frm) {
		if (frm.doc.delivery_order) {
			fill_dealer_payout(frm);
		}
	},
	refresh: function(frm) {
		frm.set_query('against_loan', function() {
			return {
				'filters': {
					'docstatus': 1,
					"status": ["in",["Sanctioned","Active", "Partially Disbursed"]],
				}
			}
		})
		if (frm.doc.docstatus == 1 && frm.doc.repayment_schedule_type && frm.doc.status != "Closed") {
			frm.add_custom_button(__('Loan Repayment'), function() {
				frm.trigger("make_repayment_entry");
			},__('Create'));
		}
	},
	make_repayment_entry: function(frm) {
		frappe.call({
			args: {
				"loan": frm.doc.against_loan,
				"applicant_type": frm.doc.applicant_type,
				"applicant": frm.doc.applicant,
				"loan_product": frm.doc.loan_product,
				"company": frm.doc.company,
				"loan_disbursement": frm.doc.name,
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
});

// Fills the next empty step of a dealer payout, as the server would on save:
// Pay To, then the dealer, then the open delivery order, then the amount left on it
function fill_dealer_payout(frm) {
	frappe.call({
		method: "lending.vehicle_finance.loan_hooks.get_dealer_payout",
		args: {
			loan: frm.doc.against_loan,
			payee: frm.doc.payee_type === "Dealer" ? frm.doc.payee : null,
			disbursement_date: frm.doc.disbursement_date,
			delivery_order: frm.doc.delivery_order,
		},
		callback: function(r) {
			const payout = r.message;
			frm.loan_dealers = payout.dealers;

			if (!frm.doc.payee_type && payout.sold_by_one_dealer) {
				frm.set_value("payee_type", "Dealer");
				return;
			}
			if (frm.doc.payee_type !== "Dealer") {
				return;
			}
			if (!frm.doc.payee && payout.payee) {
				frm.set_value("payee", payout.payee);
			} else if (!frm.doc.delivery_order && payout.delivery_order) {
				frm.set_value("delivery_order", payout.delivery_order);
			} else if (frm.doc.delivery_order && payout.remaining !== null) {
				frm.set_value("disbursed_amount", payout.remaining);
			}
		}
	});
}

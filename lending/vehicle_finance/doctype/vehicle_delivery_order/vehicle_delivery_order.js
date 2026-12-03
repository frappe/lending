// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

const ORDER_METHODS = "lending.vehicle_finance.doctype.vehicle_delivery_order.vehicle_delivery_order";

frappe.ui.form.on("Vehicle Delivery Order", {
	setup(frm) {
		frm.set_query("loan", () => ({
			filters: { docstatus: 1, status: ["in", ["Sanctioned", "Partially Disbursed"]] },
		}));
		frm.set_query("dealer", () => {
			const filters = { supplier_group: "Vehicle Dealer", disabled: 0 };
			// Only the dealers that sold a vehicle on this loan that still needs an order
			if (frm.doc.loan) {
				filters.name = ["in", frm.loan_dealers || []];
			}
			return { filters };
		});
		frm.set_query("vehicle", "items", () => ({
			filters: { current_loan: frm.doc.loan, dealer: frm.doc.dealer },
		}));
		frm.set_query("subvention_scheme", () => ({
			query: `${ORDER_METHODS}.subvention_scheme_query`,
			filters: { loan: frm.doc.loan, dealer: frm.doc.dealer, posting_date: frm.doc.posting_date },
		}));
	},

	refresh(frm) {
		if (frm.doc.docstatus === 0 && frm.doc.loan) {
			load_dealers(frm);
		}
	},

	loan(frm) {
		frm.set_value({ dealer: null, subvention_scheme: null });
		frm.clear_table("items");
		frm.refresh_field("items");
		if (!frm.doc.loan) {
			return;
		}

		load_dealers(frm).then((dealers) => {
			if (dealers.length === 1) {
				frm.set_value("dealer", dealers[0]);
			}
		});
	},

	dealer(frm) {
		// The vehicles, amounts and scheme all depend on the dealer, so start them again
		frm.clear_table("items");
		frm.refresh_field("items");
		frm.set_value("subvention_scheme", null);
		if (!frm.doc.loan || !frm.doc.dealer) {
			return;
		}

		frappe
			.call({
				method: `${ORDER_METHODS}.make_delivery_order`,
				args: { source_name: frm.doc.loan, dealer: frm.doc.dealer },
			})
			.then((r) => {
				(r.message.items || []).forEach((item) => {
					frm.add_child("items", {
						vehicle: item.vehicle,
						invoice_value: item.invoice_value,
						finance_amount: item.finance_amount,
						margin_money: flt(item.invoice_value) - flt(item.finance_amount),
					});
				});
				frm.refresh_field("items");
				frm.set_value("subvention_scheme", r.message.subvention_scheme || null);
			});
	},
});

frappe.ui.form.on("Vehicle Delivery Order Item", {
	vehicle(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.vehicle || !frm.doc.loan) {
			return;
		}

		frappe
			.call({
				method: `${ORDER_METHODS}.get_item_amounts`,
				args: { loan: frm.doc.loan, vehicle: row.vehicle },
			})
			.then((r) => frappe.model.set_value(cdt, cdn, r.message));
	},
	invoice_value: set_margin,
	finance_amount: set_margin,
});

function load_dealers(frm) {
	return frappe
		.call({ method: `${ORDER_METHODS}.get_order_dealers`, args: { loan: frm.doc.loan } })
		.then((r) => {
			frm.loan_dealers = r.message || [];
			return frm.loan_dealers;
		});
}

function set_margin(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	frappe.model.set_value(cdt, cdn, "margin_money", flt(row.invoice_value) - flt(row.finance_amount));
}

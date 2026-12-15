// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Loan Security Sale", {
	setup(frm) {
		frm.set_query("loan", () => ({
			filters: { docstatus: 1, is_secured_loan: 1 },
		}));
		frm.set_query("loan_security_shortfall", () => ({
			filters: { loan: frm.doc.loan },
		}));
		frm.set_query("mutual_fund_holding", "items", (doc, cdt, cdn) => ({
			filters: {
				applicant_type: doc.applicant_type,
				applicant: doc.applicant,
				loan_security: locals[cdt][cdn].loan_security,
			},
		}));
	},

	refresh(frm) {
		// What the saved deductions already include, so a change only swaps that part
		if (frm.doc.docstatus === 0) {
			get_repossession_costs(frm).then((costs) => (frm.repossession_costs = costs));
		}

		if (frm.doc.docstatus === 0 && frm.doc.loan) {
			frm.add_custom_button(__("Prefill Items"), () => frm.call("prefill_items"));
		}

		if (frm.doc.docstatus === 0 && !frm.is_new() && !frm.doc.redemption_reference) {
			add_redemption_button(frm);
		}

		if (frm.doc.docstatus === 1 && frm.doc.status === "Sold") {
			frm.add_custom_button(__("Apply Proceeds"), () => {
				// A sale held back by a moratorium is applied later, on a date past its end
				frappe.prompt(
					{
						fieldname: "proceeds_date",
						fieldtype: "Date",
						label: __("Proceeds Date"),
						default: frm.doc.posting_date,
						reqd: 1,
					},
					({ proceeds_date }) =>
						frm
							.call({
								method: "apply_proceeds",
								doc: frm.doc,
								args: { proceeds_date },
								freeze: true,
							})
							.then(() => frm.reload_doc()),
					__("Apply Proceeds"),
					__("Apply")
				);
			});
		}
	},

	posting_date(frm) {
		// Parking is charged up to the sale date
		update_repossession_deductions(frm);
	},

	deductions(frm) {
		set_net_proceeds(frm);
	},

	charges(frm) {
		set_net_proceeds(frm);
	},
});

frappe.ui.form.on("Loan Security Sale Item", {
	loan_security(frm) {
		update_repossession_deductions(frm);
	},

	items_remove(frm) {
		update_repossession_deductions(frm);
	},

	sold_qty(frm, cdt, cdn) {
		set_proceeds(frm, cdt, cdn);
	},

	sale_price(frm, cdt, cdn) {
		set_proceeds(frm, cdt, cdn);
	},
});

function set_proceeds(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	frappe.model.set_value(cdt, cdn, "proceeds", flt(row.sold_qty) * flt(row.sale_price));

	const gross = (frm.doc.items || []).reduce((total, item) => total + flt(item.proceeds), 0);
	frm.set_value("gross_proceeds", gross);
	set_net_proceeds(frm);
}

function get_repossession_costs(frm) {
	// Every row counts, as in Create › Loan Security Sale, which fills deductions before the sold quantity
	const rows = (frm.doc.items || []).filter((row) => row.loan_security);
	if (!rows.length) {
		return Promise.resolve(0);
	}

	return frappe
		.call({
			method: "lending.vehicle_finance.doctype.vehicle_repossession.vehicle_repossession.get_repossession_costs",
			args: {
				loan_securities: rows.map((row) => row.loan_security),
				posting_date: frm.doc.posting_date,
			},
		})
		.then((r) => flt(r.message));
}

function update_repossession_deductions(frm) {
	get_repossession_costs(frm).then((costs) => {
		// Swap the old repossession costs for the new ones and keep any other deduction the user entered
		const previous = flt(frm.repossession_costs);
		frm.repossession_costs = costs;
		if (costs !== previous) {
			frm.set_value("deductions", Math.max(flt(frm.doc.deductions) - previous + costs, 0));
		}
	});
}

function add_redemption_button(frm) {
	frappe
		.call({ method: "lending.collateral.mutual_fund.registry.get_setup", type: "GET" })
		.then(({ message }) => {
			if (!message?.registry) return;
			frm.add_custom_button(
				__("Request Redemption"),
				() =>
					(frm.is_dirty() ? frm.save() : Promise.resolve()).then(() =>
						frappe
							.call({
								method: "lending.collateral.mutual_fund.registry.request_redemption",
								args: { loan_security_sale: frm.doc.name },
								freeze: true,
								freeze_message: __("Redeeming units..."),
							})
							.then(({ message }) => {
								if (!message) return;
								frappe.show_alert({
									message: __("Redeemed as {0}", [message]),
									indicator: "green",
								});
								frm.reload_doc();
							})
					),
				__("Mutual Fund")
			);
		});
}

function set_net_proceeds(frm) {
	frm.set_value(
		"net_proceeds",
		flt(frm.doc.gross_proceeds) - flt(frm.doc.deductions) - flt(frm.doc.charges)
	);
}

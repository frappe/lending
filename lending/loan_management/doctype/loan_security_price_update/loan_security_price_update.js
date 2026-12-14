// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Loan Security Price Update", {
	setup(frm) {
		frm.set_query("loan_security_type", () => ({
			filters: { valuation_method: ["!=", "Fixed Valuation"] },
		}));
		frm.set_query("loan_security", "items", () => ({
			filters: { loan_security_type: frm.doc.loan_security_type, disabled: 0 },
		}));
	},

	refresh(frm) {
		if (frm.doc.docstatus === 0 && frm.doc.loan_security_type) {
			frm.add_custom_button(__("Get Securities"), () => frm.call("get_securities"));
			add_fetch_nav_button(frm);
		}
	},

	loan_security_type(frm) {
		frm.refresh();
	},
});

function add_fetch_nav_button(frm) {
	frappe.db
		.get_value("Loan Security Type", frm.doc.loan_security_type, "is_mutual_fund")
		.then(({ message }) => {
			if (!message?.is_mutual_fund) return;
			return frappe.call({ method: "lending.collateral.mutual_fund.registry.get_setup", type: "GET" });
		})
		.then((response) => {
			if (!response?.message?.nav) return;
			frm.add_custom_button(__("Fetch Latest NAV"), () =>
				frappe
					.call({
						method: "lending.collateral.mutual_fund.nav_job.fetch_latest_nav",
						args: { doc: frm.doc },
						freeze: true,
						freeze_message: __("Fetching NAVs..."),
					})
					.then(({ message }) => show_filled(frm, message))
			);
		});
}

function show_filled(frm, message) {
	if (!message) return;
	if (frm.is_new()) {
		frappe.set_route("Form", frm.doctype, message.name);
	} else {
		frm.reload_doc();
	}
	if (message.filled) {
		frappe.show_alert({
			message: __("Filled {0} prices", [message.filled]),
			indicator: "green",
		});
	}
}

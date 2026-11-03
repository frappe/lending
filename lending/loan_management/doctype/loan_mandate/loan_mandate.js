// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

const LOAN_MANDATE_CLOSED = ['Rejected', 'Failed', 'Cancelled', 'Revoked', 'Expired'];

frappe.ui.form.on('Loan Mandate', {
	refresh: function(frm) {
		if (frm.is_new() || !frm.has_perm('write')) {
			return;
		}

		const run = (method, confirm_message) => {
			const call = () => frm.call({ doc: frm.doc, method: method, freeze: true }).then(() => frm.reload_doc());
			confirm_message ? frappe.confirm(confirm_message, call) : call();
		};

		if (frm.doc.status === 'Draft') {
			frm.add_custom_button(__('Send to Provider'), () =>
				run('send_to_provider', __('Send this mandate to the collection provider? The customer will be asked to approve it.'))
			);
		}

		if (frm.doc.provider_mandate_id) {
			frm.add_custom_button(__('Refresh Status'), () => run('refresh_from_provider'));
		}

		if (!LOAN_MANDATE_CLOSED.includes(frm.doc.status)) {
			frm.add_custom_button(__('Cancel Mandate'), () =>
				run('cancel_with_provider', __('Cancel this mandate? No more debits can be made on it.'))
			);
		}

		if (frm.doc.authentication_url && frm.doc.status === 'Pending Authorisation') {
			frm.set_intro(__('Waiting for the customer to approve the mandate.'), 'blue');
		}

		if (frm.doc.status === 'Active') {
			frm.add_custom_button(__('Debits'), () =>
				frappe.set_route('List', 'Mandate Presentation', { loan_mandate: frm.doc.name })
			);
		}
	},
});

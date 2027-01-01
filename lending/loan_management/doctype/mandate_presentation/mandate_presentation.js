// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on('Mandate Presentation', {
	setup: function(frm) {
		frm.set_query('loan_mandate', () => ({ filters: { status: 'Active' } }));
	},

	refresh: function(frm) {
		if (frm.is_new() || !frm.has_perm('write')) {
			return;
		}

		const run = (method, confirm_message) => {
			const call = () => frm.call({ doc: frm.doc, method: method, freeze: true }).then((r) => {
				if (method === 'present_again' && r.message) {
					frappe.set_route('Form', 'Mandate Presentation', r.message);
				} else {
					frm.reload_doc();
				}
			});
			confirm_message ? frappe.confirm(confirm_message, call) : call();
		};

		const open_request = frm.doc.__onload && frm.doc.__onload.open_request;

		if (open_request) {
			frm.set_intro(__('No clear answer came for this debit, so the provider may have taken it. Check with the provider before you go on.'), 'orange');
			frm.add_custom_button(__('Not Taken by Provider'), () =>
				run('mark_not_taken', __('Did the provider confirm that it does not have debit {0}? It can then be sent again.', [frm.doc.crn]))
			);
		} else if (frm.doc.status === 'Draft') {
			frm.add_custom_button(__('Send to Provider'), () =>
				run('send_to_provider', __('Ask the bank to debit this amount on the Debit Date?'))
			);
		}

		if (frm.doc.status === 'Sent' && frm.doc.provider_txn_id) {
			frm.add_custom_button(__('Refresh Status'), () => run('refresh_from_provider'));
		}

		if (['Draft', 'Sent'].includes(frm.doc.status) && !open_request) {
			frm.add_custom_button(__('Cancel Debit'), () =>
				run('cancel_with_provider', __('Cancel this debit request?'))
			);
		}

		if (frm.doc.status === 'Failed') {
			frm.add_custom_button(__('Present Again'), () =>
				run('present_again', __('Present this debit to the bank again?')), __('Bounce')
			);

			if (!frm.doc.bounce_charge_invoice) {
				frm.add_custom_button(__('Levy Bounce Charge'), () =>
					run('levy_bounce_charge', __('Raise the bounce charge on this loan?')), __('Bounce')
				);
			}
		}

		if (frm.doc.notice_error && frm.doc.status === 'Sent') {
			frm.set_intro(__('The customer could not be told about this debit, so the bank may not run it: {0}', [frm.doc.notice_error]), 'red');
		}

		if (frm.doc.status !== 'Collected' && frm.doc.collected_on && !frm.doc.loan_repayment) {
			frm.set_intro(__('The bank collected this debit after it was closed here. Post a Loan Repayment with Reference Number {0}. The daily job then links it.', [frm.doc.utr || frm.doc.provider_txn_id || frm.doc.name]), 'red');
		}

		if (frm.doc.status === 'Collected' && frm.doc.failure_code) {
			frm.set_intro(__('The bank returned this debit after it was collected. Cancel its Loan Repayment if that is not done yet.'), 'red');
		}

		if (frm.doc.posting_error && !frm.doc.loan_repayment) {
			frm.set_intro(__('Collected, but the repayment is not posted yet: {0}', [frm.doc.posting_error]), 'orange');
		}
	},
});

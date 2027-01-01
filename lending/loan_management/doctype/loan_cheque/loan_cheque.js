// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on('Loan Cheque', {
	refresh: function(frm) {
		if (frm.is_new() || !frm.has_perm('write')) {
			return;
		}

		const run = (method, args) =>
			frm.call({ doc: frm.doc, method: method, args: args || {}, freeze: true }).then(() => frm.reload_doc());

		if (['Held', 'Bounced'].includes(frm.doc.status)) {
			frm.add_custom_button(__('Deposit'), () => {
				frappe.prompt(
					[
						{ fieldname: 'deposit_date', fieldtype: 'Date', label: __('Deposit Date'), default: frappe.datetime.get_today(), reqd: 1 },
						{ fieldname: 'amount', fieldtype: 'Currency', label: __('Amount'), default: frm.doc.amount, reqd: 1 },
						{ fieldname: 'cheque_date', fieldtype: 'Date', label: __('Cheque Date'), default: frm.doc.cheque_date, reqd: 1 },
					],
					(values) => run('deposit', values),
					__('Deposit Cheque')
				);
			});
		}

		if (frm.doc.status === 'Deposited') {
			frm.add_custom_button(__('Cleared'), () => {
				frappe.prompt(
					[{ fieldname: 'clearance_date', fieldtype: 'Date', label: __('Clearance Date'), default: frappe.datetime.get_today(), reqd: 1 }],
					(values) => run('mark_cleared', values),
					__('Cheque Cleared')
				);
			}, __('Result'));

			frm.add_custom_button(__('Bounced'), () => {
				frappe.prompt(
					[
						{
							fieldname: 'bounce_reason',
							fieldtype: 'Link',
							options: 'Bounce Reason',
							label: __('Bounce Reason'),
							get_query: () => ({ filters: { rail: 'Cheque' } }),
						},
						{ fieldname: 'levy_charge', fieldtype: 'Check', label: __('Levy Bounce Charge') },
					],
					(values) => run('mark_bounced', values),
					__('Cheque Bounced')
				);
			}, __('Result'));
		}

		if (['Held', 'Bounced'].includes(frm.doc.status)) {
			frm.add_custom_button(__('Return to Customer'), () =>
				frappe.confirm(__('Mark this cheque as returned to the customer?'), () => run('return_to_customer'))
			);
		}

		if (frm.doc.status === 'Held') {
			frm.add_custom_button(__('Cancel Cheque'), () =>
				frappe.confirm(__('Cancel this cheque record?'), () => run('cancel_cheque'))
			);
		}
	},
});

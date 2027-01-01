// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on('Collection Settlement', {
	refresh: function(frm) {
		const note = frappe.utils.escape_html(frm.doc.match_note || '').replace(/\n/g, '<br>');

		if (frm.doc.match_status === 'Needs Review') {
			frm.set_intro(__('Check this settlement:') + '<br>' + note, 'red');
		} else if (frm.doc.match_status === 'Pending' && note) {
			frm.set_intro(note, 'orange');
		}

		// The provider's events and the daily job keep this up to date. The button only saves the wait.
		if (!frm.is_new() && frm.has_perm('write') && frm.doc.match_status !== 'Matched') {
			frm.add_custom_button(__('Refresh Status'), () =>
				frm.call({ doc: frm.doc, method: 'refresh_from_provider', freeze: true }).then(() => frm.reload_doc())
			);
		}
	},
});

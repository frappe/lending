frappe.listview_settings['Loan Mandate'] = {
	get_indicator: function(doc) {
		const colors = {
			Draft: 'gray',
			'Pending Authorisation': 'orange',
			'Pending Registration': 'orange',
			Active: 'green',
			Rejected: 'red',
			Failed: 'red',
			Cancelled: 'gray',
			Revoked: 'red',
			Expired: 'gray',
		};
		return [__(doc.status), colors[doc.status] || 'gray', 'status,=,' + doc.status];
	},
};

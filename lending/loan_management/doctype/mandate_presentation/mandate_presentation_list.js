frappe.listview_settings['Mandate Presentation'] = {
	get_indicator: function(doc) {
		const colors = {
			Draft: 'gray',
			Sent: 'blue',
			Collected: 'green',
			Failed: 'red',
			'Not Sent': 'orange',
			Cancelled: 'gray',
		};
		return [__(doc.status), colors[doc.status] || 'gray', 'status,=,' + doc.status];
	},
};

frappe.listview_settings['Collection Settlement'] = {
	add_fields: ['status', 'match_status'],
	get_indicator: function(doc) {
		if (doc.match_status === 'Needs Review') {
			return [__('Needs Review'), 'red', 'match_status,=,Needs Review'];
		}

		const colors = { Created: 'gray', Initiated: 'blue', Settled: 'green' };
		return [__(doc.status), colors[doc.status] || 'gray', 'status,=,' + doc.status];
	},
};

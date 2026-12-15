import frappe

from lending.install import add_sourcing_channels


def execute():
	add_sourcing_channels()

	# Removing a field from a DocType keeps its column, so the typed values are still there to fold
	if not frappe.db.has_column("Loan Lead", "lead_source"):
		return

	lead = frappe.qb.DocType("Loan Lead")
	no_channel = lead.sourcing_channel.isnull() | (lead.sourcing_channel == "")
	sources = (
		frappe.qb.from_(lead)
		.select(lead.lead_source)
		.distinct()
		.where(lead.lead_source.isnotnull() & (lead.lead_source != "") & no_channel)
		.run(pluck=True)
	)
	channels = {
		row.name.lower(): row
		for row in frappe.get_all("Sourcing Channel", fields=["name", "sourced_by_partner"])
	}

	# Capitals sort first, so "Website" names the channel rather than "website"
	for source in sorted(sources, key=str.strip):
		name = source.strip()
		if not name:
			continue

		if name.lower() not in channels:
			frappe.get_doc({"doctype": "Sourcing Channel", "channel_name": name}).insert(
				ignore_permissions=True
			)
			channels[name.lower()] = frappe._dict(name=name, sourced_by_partner=0)

		channel = channels[name.lower()]
		(
			frappe.qb.update(lead)
			.set(lead.sourcing_channel, channel.name)
			.set(lead.sourced_by_partner, channel.sourced_by_partner)
			.where((lead.lead_source == source) & no_channel)
			.run()
		)

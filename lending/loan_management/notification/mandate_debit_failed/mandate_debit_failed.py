import frappe


def get_context(context):
	bounce_reason = context["doc"].get("bounce_reason")
	return {"reason": bounce_reason and frappe.db.get_value("Bounce Reason", bounce_reason, "reason_name")}

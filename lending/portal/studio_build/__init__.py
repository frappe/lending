# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Borrower portal as a Studio app: run `build`, then `bundle`, via bench execute."""

from lending.portal.studio_build import (
	accounts_page,
	app,
	application_pages,
	apply_page,
	loan_pages,
	login_page,
	merge,
	new_application_page,
	overview_page,
	profile_page,
	secured_pages,
	shell,
	statement_pages,
	track_page,
)


def build(reset=False):
	from lending.loan_management.doctype.lending_settings.lending_settings import sync_portal_pages

	with merge.reset(reset):
		app.upsert_app()
		shell.upsert_frame()

		pages = [
			overview_page.build(),
			accounts_page.build(),
			*loan_pages.build(),
			*application_pages.build(),
			new_application_page.build(),
			*secured_pages.build(),
			*statement_pages.build(),
			profile_page.build(),
			apply_page.build(),
			track_page.build(),
			login_page.build(),
		]

	# Pages are written published, like the export; the switches decide what is live.
	sync_portal_pages()
	print(f"built {len(pages)} Studio pages under /{app.APP_NAME}")

	return pages


def bundle():
	"""Build the frontend bundle; Studio does not do this on migrate for an exported app."""
	import frappe

	result = frappe.get_doc("Studio App", app.APP_NAME).generate_app_build()
	if error := result.get("build_error"):
		print(f"build failed -- see Error Log {error.get('error_log')}")
	else:
		print(f"built the bundle for {app.APP_NAME}")

	return result

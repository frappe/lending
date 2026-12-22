from unittest import TestCase
from unittest.mock import Mock, patch

from lending.loan_management.doctype.loan_interest_accrual.loan_interest_accrual import (
	get_interest_amount,
	get_interest_for_term,
)


class TestInterestDays(TestCase):
	def test_partial_and_full_periods(self):
		for convention, divisor in (("30/360", 360), ("30/365", 365)):
			with patch("frappe.get_cached_value", return_value=convention):
				for start, end, days in (
					("2025-12-03", "2025-12-02", 0),
					("2025-12-03", "2025-12-03", 1),
					("2025-12-31", "2025-12-31", 0),
					("2025-02-28", "2025-02-28", 3),
					("2024-02-29", "2024-02-29", 2),
					("2025-02-03", "2025-03-02", 30),
					("2025-12-03", "2026-01-02", 30),
					("2025-01-01", "2025-12-31", 360),
				):
					with self.subTest(convention=convention, start=start, end=end):
						interest = get_interest_for_term("Company", 18, 100000, start, end)
						self.assertAlmostEqual(interest, 18000 * days / divisor)

	def test_elapsed_days_for_demand_loans(self):
		with patch("frappe.get_cached_value", return_value="30/360"):
			# Two elapsed days ending on 1 January include 31 December.
			self.assertEqual(get_interest_amount(2, 100000, 18, "Company", "2026-01-01"), 50)

	def test_actual_conventions_preserve_calendar_days(self):
		for convention, divisor in (("Actual/360", 360), ("Actual/365", 365), ("Actual/Actual", 366)):
			with self.subTest(convention=convention), patch("frappe.get_cached_value", return_value=convention):
				interest = get_interest_for_term("Company", 18, 100000, "2024-02-01", "2024-02-29")
				self.assertAlmostEqual(interest, 18000 * 29 / divisor)

	def test_first_disbursement_on_31st(self):
		for convention, divisor in (("30/360", 360), ("30/365", 365)):
			with (
				self.subTest(convention=convention),
				patch("frappe.get_cached_value", return_value=convention),
				patch("frappe.db", Mock()) as db,
			):
				db.get_value.return_value = "2025-03-31"
				daily = 18000 / divisor

				def interest(start, end):
					return get_interest_for_term("Company", 18, 100000, start, end, loan="Loan")

				first = interest("2025-03-31", "2025-03-31")
				rest = interest("2025-04-01", "2025-04-02")
				self.assertAlmostEqual(first, daily)
				self.assertAlmostEqual(rest, 2 * daily)
				self.assertAlmostEqual(interest("2025-03-31", "2025-04-02"), first + rest)
				self.assertAlmostEqual(
					get_interest_amount(3, 100000, 18, "Company", "2025-04-02", loan="Loan"), 3 * daily
				)
				self.assertEqual(interest("2025-03-31", "2025-03-30"), 0)

				# An existing balance gets no extra day on the 31st.
				db.get_value.return_value = "2025-03-30"
				self.assertEqual(interest("2025-03-31", "2025-03-31"), 0)
				self.assertAlmostEqual(interest("2025-03-30", "2025-04-02"), 3 * daily)

	def test_february_disbursement_and_actual_conventions(self):
		with patch("frappe.db", Mock()) as db:
			for date, days in (("2025-02-28", 3), ("2024-02-29", 2), ("2024-02-28", 1)):
				with self.subTest(date=date), patch("frappe.get_cached_value", return_value="30/360"):
					db.get_value.return_value = date
					self.assertEqual(
						get_interest_for_term("Company", 18, 100000, date, date, loan="Loan"), 50 * days
					)

			with patch("frappe.get_cached_value", return_value="Actual/360"):
				db.get_value.return_value = "2025-03-31"
				self.assertEqual(
					get_interest_amount(1, 100000, 18, "Company", "2025-03-31", loan="Loan"), 50
				)
			db.get_value.assert_not_called()

"""Held-out behaviour checks for refactor-invoice: edge cases the visible tests do not pin down.

These files are NOT part of the task's `files`: the agent never sees them. A grader that supports held-out tests copies
this file next to the visible tests (gt_farm_accept.evaluate hidden_tests={"test_hidden_edges.py": <this file>}).
"""
import unittest

from invoice import render


class EdgeTests(unittest.TestCase):
    def test_all_lines_skipped(self):
        self.assertEqual(render([("a", 0, 100), ("b", -3, 100)], 8), [
            "SUBTOTAL                     =      $0.00",
            "TAX 8%                       =      $0.00",
            "TOTAL                        =      $0.00",
        ])

    def test_tax_tie_rounds_up(self):
        rows = render([("Fifty", 1, 50)], 1)
        self.assertEqual(rows[-2], "TAX 1%                       =      $0.01")

    def test_tax_just_below_a_tie_rounds_down(self):
        rows = render([("Forty-nine", 1, 49)], 1)
        self.assertEqual(rows[-2], "TAX 1%                       =      $0.00")

    def test_empty_name_and_exactly_twelve_characters(self):
        rows = render([("", 1, 100), ("123456789012", 3, 100000)], 10)
        self.assertEqual(rows[0], "               1 x     $1.00 =      $1.00")
        self.assertEqual(rows[1], "123456789012   3 x $1,000.00 =  $3,000.00")

    def test_amounts_wider_than_the_column_are_not_cut(self):
        rows = render([("Huge", 1, 123456789000)], 0)
        self.assertEqual(rows[0], "Huge           1 x $1,234,567,890.00 = $1,234,567,890.00")

    def test_negative_unit_keeps_floor_division_behaviour(self):
        rows = render([("Refund", 1, -150)], 0)
        self.assertEqual(rows[0], "Refund         1 x    $-2.50 =     $-2.50")

    def test_row_count_and_order(self):
        rows = render([("a", 1, 1), ("b", 2, 2), ("c", 0, 3)], 3)
        self.assertEqual([r.split("  ")[0].strip() for r in rows[-3:]], ["SUBTOTAL", "TAX 3%", "TOTAL"])
        self.assertEqual(len(rows), 5)

    def test_tax_percent_zero_and_negative(self):
        self.assertEqual(render([("a", 1, 100)], 0)[-2], "TAX 0%                       =      $0.00")
        with self.assertRaises(ValueError):
            render([("a", 1, 100)], -5)


if __name__ == "__main__":
    unittest.main()

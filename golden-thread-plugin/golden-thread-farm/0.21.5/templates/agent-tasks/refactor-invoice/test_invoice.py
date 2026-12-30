import unittest

from invoice import render


class RenderTests(unittest.TestCase):
    def test_one_line(self):
        self.assertEqual(render([("Widget", 2, 1999)], 0), [
            "Widget         2 x    $19.99 =     $39.98",
            "SUBTOTAL                     =     $39.98",
            "TAX 0%                       =      $0.00",
            "TOTAL                        =     $39.98",
        ])

    def test_two_lines_and_totals(self):
        self.assertEqual(render([("Widget", 2, 1999), ("Gadget", 12, 123456)], 8), [
            "Widget         2 x    $19.99 =     $39.98",
            "Gadget        12 x $1,234.56 = $14,814.72",
            "SUBTOTAL                     = $14,854.70",
            "TAX 8%                       =  $1,188.38",
            "TOTAL                        = $16,043.08",
        ])

    def test_zero_quantity_skipped(self):
        self.assertEqual(render([("Skipped", 0, 100), ("Kept", 1, 100)], 0), [
            "Kept           1 x     $1.00 =      $1.00",
            "SUBTOTAL                     =      $1.00",
            "TAX 0%                       =      $0.00",
            "TOTAL                        =      $1.00",
        ])

    def test_name_padded_and_cut_at_twelve(self):
        rows = render([("A very long product name", 1, 5), ("Ab", 1, 5)], 0)
        self.assertEqual(rows[0], "A very long    1 x     $0.05 =      $0.05")
        self.assertEqual(rows[1], "Ab             1 x     $0.05 =      $0.05")

    def test_thousands_separator(self):
        rows = render([("Big", 3, 100000)], 10)
        self.assertEqual(rows, [
            "Big            3 x $1,000.00 =  $3,000.00",
            "SUBTOTAL                     =  $3,000.00",
            "TAX 10%                      =    $300.00",
            "TOTAL                        =  $3,300.00",
        ])

    def test_negative_tax_raises(self):
        with self.assertRaises(ValueError):
            render([("Widget", 1, 100)], -1)

    def test_tax_rounds_half_up_visible(self):
        rows = render([("Fifty", 1, 150)], 1)
        self.assertEqual(rows[-2], "TAX 1%                       =      $0.02")
        self.assertEqual(rows[-1], "TOTAL                        =      $1.52")

    def test_no_lines_still_has_summary(self):
        self.assertEqual(render([], 5), [
            "SUBTOTAL                     =      $0.00",
            "TAX 5%                       =      $0.00",
            "TOTAL                        =      $0.00",
        ])


if __name__ == "__main__":
    unittest.main()

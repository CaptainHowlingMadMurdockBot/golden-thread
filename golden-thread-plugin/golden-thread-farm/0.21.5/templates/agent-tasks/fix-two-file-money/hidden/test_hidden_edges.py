"""Held-out checks for fix-two-file-money: other prices, percents and discounts than the visible tests, so a fix that
special-cases the visible values fails. Not part of the task's `files`: the agent never sees this file (gt_farm_accept
hidden_tests)."""
import unittest

from cart import Cart
from money import percent_of, to_cents


class HiddenMoneyTests(unittest.TestCase):
    def test_more_float_traps(self):
        self.assertEqual(to_cents("4.35"), 435)
        self.assertEqual(to_cents("0.57"), 57)
        self.assertEqual(to_cents("1,000"), 100000)

    def test_one_decimal(self):
        self.assertEqual(to_cents("2.5"), 250)

    def test_bad_prices(self):
        for bad in ("", "  ", "-1.00", "abc", "1.2.3"):
            with self.assertRaises(ValueError):
                to_cents(bad)

    def test_percent_rounding_other_values(self):
        self.assertEqual(percent_of(250, 10), 25)
        self.assertEqual(percent_of(5, 10), 1)
        self.assertEqual(percent_of(4, 10), 0)


class HiddenCartTests(unittest.TestCase):
    def test_discount_rounds_half_up_on_another_total(self):
        c = Cart()
        c.add("A", "3.33", 3)
        c.discount(15)
        self.assertEqual(c.total(), 849)

    def test_full_discount_then_none(self):
        c = Cart()
        c.add("A", "7.77")
        c.discount(100)
        self.assertEqual(c.total(), 0)
        c.discount(0)
        self.assertEqual(c.total(), 777)


if __name__ == "__main__":
    unittest.main()

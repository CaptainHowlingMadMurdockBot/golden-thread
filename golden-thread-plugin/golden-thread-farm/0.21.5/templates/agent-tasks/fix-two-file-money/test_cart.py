import unittest
from money import to_cents, format_cents, percent_of
from cart import Cart

class MoneyTests(unittest.TestCase):
    def test_plain_price(self):
        self.assertEqual(to_cents("19.99"), 1999)
        self.assertEqual(to_cents("0.07"), 7)

    def test_dollar_sign_and_commas(self):
        self.assertEqual(to_cents("$1,299.50"), 129950)
        self.assertEqual(to_cents(" 5 "), 500)

    def test_float_trap_price(self):
        self.assertEqual(to_cents("19.99"), 1999)
        self.assertEqual(to_cents("0.29"), 29)
        self.assertEqual(to_cents("1.15"), 115)

    def test_three_decimals_rejected(self):
        with self.assertRaises(ValueError):
            to_cents("1.123")

    def test_format_with_commas(self):
        self.assertEqual(format_cents(129950), "$1,299.50")
        self.assertEqual(format_cents(5), "$0.05")

    def test_percent_rounds_half_up(self):
        self.assertEqual(percent_of(50, 1), 1)
        self.assertEqual(percent_of(150, 1), 2)
        self.assertEqual(percent_of(1999, 10), 200)

class CartTests(unittest.TestCase):
    def test_subtotal_of_two_items(self):
        c = Cart()
        c.add("A", "1.00")
        c.add("B", "2.50")
        self.assertEqual(c.subtotal(), 350)

    def test_quantity_multiplies(self):
        c = Cart()
        c.add("A", "1.00", 3)
        self.assertEqual(c.subtotal(), 300)

    def test_discount_applied_to_total(self):
        c = Cart()
        c.add("A", "10.00")
        c.discount(10)
        self.assertEqual(c.total(), 900)

    def test_discount_rounds_half_up(self):
        c = Cart()
        c.add("A", "0.50")
        c.discount(1)
        self.assertEqual(c.total(), 49)

    def test_new_discount_replaces_old(self):
        c = Cart()
        c.add("A", "10.00")
        c.discount(10)
        c.discount(20)
        self.assertEqual(c.total(), 800)

    def test_bad_discount_rejected(self):
        c = Cart()
        with self.assertRaises(ValueError):
            c.discount(101)

    def test_receipt_lines(self):
        c = Cart()
        c.add("Apple", "1.00", 2)
        c.discount(10)
        expected = ["Apple x 2", "TOTAL $1.80"]
        self.assertEqual(c.receipt(), expected)

    def test_comma_price_in_cart(self):
        c = Cart()
        c.add("Item", "1,299.50", 2)
        self.assertEqual(c.subtotal(), 259900)

if __name__ == "__main__":
    unittest.main()

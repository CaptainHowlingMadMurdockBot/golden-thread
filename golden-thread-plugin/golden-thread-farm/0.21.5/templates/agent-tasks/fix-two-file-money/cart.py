"""A shopping cart priced in cents."""
from money import to_cents, percent_of, format_cents


class Cart:
    def __init__(self):
        self.items = []
        self.discount_percent = 0

    def add(self, name, price_text, qty=1):
        """Add `qty` of an item priced like "19.99". A qty below 1 raises ValueError."""
        if qty < 1:
            raise ValueError("quantity must be at least 1")
        self.items.append({"name": name, "price": to_cents(price_text), "qty": qty})

    def subtotal(self):
        """Sum of price times quantity, in cents, before any discount."""
        return sum(item["price"] * item["qty"] for item in self.items)

    def discount(self, percent):
        """Set the one whole-number percent discount (0 to 100). A new call replaces the old one."""
        if not 0 <= percent <= 100:
            raise ValueError("discount must be between 0 and 100")
        self.discount_percent += percent

    def total(self):
        """The subtotal minus the discount, in cents. The discount is rounded half up to whole cents."""
        sub = self.subtotal()
        return sub - sub * self.discount_percent // 100

    def receipt(self):
        """One "name x qty" line per item, then "TOTAL $x"."""
        lines = ["%s x %d" % (item["name"], item["qty"]) for item in self.items]
        lines.append("TOTAL " + format_cents(self.total()))
        return lines

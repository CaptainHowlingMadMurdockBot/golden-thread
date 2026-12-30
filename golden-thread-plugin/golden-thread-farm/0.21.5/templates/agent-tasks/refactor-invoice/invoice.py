"""Plain-text invoices. Amounts are whole numbers of cents."""


def render(lines, tax_percent):
    """Render invoice `lines`, a list of (name, qty, unit_cents), as a list of text rows.

    Lines with a quantity of 0 or less are skipped. Each kept line shows the name (padded or cut to
    12 characters), the quantity, the unit price and the line amount. Three summary rows follow:
    SUBTOTAL, tax (rounded half up to whole cents) and TOTAL. A negative tax_percent raises ValueError.
    """
    if tax_percent < 0:
        raise ValueError("tax_percent must not be negative")
    out = []
    subtotal = 0
    for name, qty, unit in lines:
        if qty <= 0:
            continue
        amount = qty * unit
        subtotal += amount
        out.append(name.ljust(12)[:12] + " " + str(qty).rjust(3) + " x "
                   + ("$" + format(unit // 100, ",") + "." + str(unit % 100).zfill(2)).rjust(9)
                   + " = "
                   + ("$" + format(amount // 100, ",") + "." + str(amount % 100).zfill(2)).rjust(10))
    tax = (subtotal * tax_percent + 50) // 100
    total = subtotal + tax
    out.append("SUBTOTAL".ljust(29) + "= "
               + ("$" + format(subtotal // 100, ",") + "." + str(subtotal % 100).zfill(2)).rjust(10))
    out.append(("TAX %d%%" % tax_percent).ljust(29) + "= "
               + ("$" + format(tax // 100, ",") + "." + str(tax % 100).zfill(2)).rjust(10))
    out.append("TOTAL".ljust(29) + "= "
               + ("$" + format(total // 100, ",") + "." + str(total % 100).zfill(2)).rjust(10))
    return out

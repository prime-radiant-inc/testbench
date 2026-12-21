"""Money, kept as whole cents. See CONVENTIONS.md."""

from decimal import ROUND_HALF_UP, Decimal


def prorate(cents, days, period_days):
    """The share of `cents` for `days` of a period `period_days` long: worked out exactly,
    then rounded once to the nearest cent, half a cent up."""
    share = Decimal(cents) * days / period_days
    return int(share.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def format_cents(cents):
    """Cents as dollars and cents: 2900 as `$29.00`, -1871 as `-$18.71`."""
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) // 100}.{abs(cents) % 100:02d}"

"""Billing periods: calendar months, each from the 1st of a month up to, but not including,
the 1st of the next. See CONVENTIONS.md."""

from datetime import date


def period_end(start):
    """The end of the period that starts on `start`: the 1st of the next month."""
    if start.month == 12:
        return date(start.year + 1, 1, 1)
    return date(start.year, start.month + 1, 1)


def days_in_period(start, end):
    return (end - start).days


def days_left(today, end):
    """The days from `today` to the period's `end`, counting `today` as a day left."""
    return (end - today).days

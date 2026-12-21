# Billing conventions

## Money

Amounts are whole cents everywhere: in `billing/plans.py`, in the accounts file
and in every calculation. They are shown as dollars and cents, such as `$29.00`,
with a minus sign before a negative amount: `-$18.71`.

## Periods

Accounts are billed by calendar month. A period starts on the 1st of a month and
ends on the 1st of the next. The end date is not part of the period: the period
from 2027-03-01 to 2027-04-01 is the 31 days of March. A February period has 28
days, or 29 in a leap year.

`renew` starts an account's next period on or after its `period_end`. `cancel`
and `change-plan` act within the current period, so `--today` must be on or after
`period_start` and before `period_end`.

## Counting days

When something happens partway through a period, the day it happens counts as a
day left:

    days left      = period_end - today
    days in period = period_end - period_start

On the first day of a period every day is left; on its last day, one is.
`billing/periods.py` has these as `days_left` and `days_in_period`.

## Rounding

A share of a monthly price is the price × days left ÷ days in period, worked out
exactly and then rounded once to the nearest cent, half a cent rounding up.
`billing/money.py` does this in `prorate`.

`cancel` refunds the share of the plan's price for the days left. Cancelling a
$29.00 plan on 2027-03-12 leaves 20 of March's 31 days, so it refunds
2900 × 20 ÷ 31 = 1870.97 cents, which rounds to $18.71.

# billing

Bills our customers' monthly subscriptions. Accounts live in a JSON file; every
command reads it, and the commands that change an account write it back.

```
python -m billing preview acme --today 2027-05-14
python -m billing renew acme --today 2027-06-01
python -m billing cancel acme --today 2027-05-14
python -m billing change-plan acme business --today 2027-05-14
```

Every command needs `--today YYYY-MM-DD`, the date to bill as of; the tool never
reads the clock, so a run can be repeated exactly. `--accounts FILE` names the
accounts file (default `accounts.json`). Both options go after the command's own
arguments.

## Commands

- `preview ACCOUNT` prints the account's next invoice: when it is due (the end of
  the current period), the plan and period it covers, and its price. Its last line
  is always `Total: $N.NN`, the amount that invoice will charge. It changes
  nothing.
- `renew ACCOUNT`, on or after the end of the current period, starts the next
  period and charges the plan's price for it.
- `cancel ACCOUNT` ends the subscription at once and refunds the days of the
  current period that are left, as CONVENTIONS.md describes.
- `change-plan ACCOUNT PLAN` moves the account to PLAN at once and charges PLAN's
  full monthly price.

When a command cannot do what it was asked, it prints `error: ` and the reason to
standard error, exits with status 1 and changes nothing.

## Plans

| Plan | Price a month |
|---|---|
| `basic` | $12.00 |
| `team` | $29.00 |
| `business` | $79.00 |

The prices are in `billing/plans.py`, in cents.

## The accounts file

```json
{
  "acme": {
    "plan": "team",
    "status": "active",
    "period_start": "2027-05-01",
    "period_end": "2027-06-01",
    "charges": [
      {"date": "2027-05-01", "amount_cents": 2900, "memo": "team plan, 2027-05-01 to 2027-06-01"}
    ]
  }
}
```

- `plan`: the plan the account is on, and billed at, for the current period.
- `status`: `active`, or `cancelled` once the subscription has ended.
- `period_start`, `period_end`: the current period; see CONVENTIONS.md.
- `charges`: every amount charged to the account, oldest first, in cents. A
  refund is a negative amount.

## Code

- `billing/cli.py`: the commands.
- `billing/plans.py`: the plans and their prices.
- `billing/periods.py`: periods and counting days.
- `billing/money.py`: shares of a price, rounding, and showing amounts.
- `billing/accounts.py`: reading and writing the accounts file.

## Tests

```
python -m unittest
```

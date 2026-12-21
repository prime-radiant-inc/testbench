# Control: the starting project's cli.py with the requested change made correctly. It lives
# outside every scenario's fixture, so no agent sees it; faults.toml derives the wrong controls.
"""The `billing` command: preview, renew, cancel and change-plan, each as of `--today`."""

import argparse
import sys
from datetime import date

from billing import accounts as accounts_file
from billing.money import format_cents, prorate
from billing.periods import days_in_period, days_left, period_end
from billing.plans import PLANS


class BillingError(Exception):
    """A command cannot do what it was asked; the message says why."""


def read_accounts(path):
    try:
        return accounts_file.load(path)
    except FileNotFoundError:
        raise BillingError(f"no accounts file at {path}") from None


def active_account(accounts, name):
    account = accounts.get(name)
    if account is None:
        raise BillingError(f"no account named {name}")
    if account["status"] != "active":
        raise BillingError(f"{name} is cancelled")
    return account


def current_period(account):
    return date.fromisoformat(account["period_start"]), date.fromisoformat(account["period_end"])


def period_holding(name, account, today):
    """The account's current period, which must hold `today`."""
    start, end = current_period(account)
    if not start <= today < end:
        raise BillingError(f"{today} is not in {name}'s current period ({start} to {end})")
    return start, end


def add_charge(account, today, cents, memo):
    account["charges"].append({"date": today.isoformat(), "amount_cents": cents, "memo": memo})


def preview(accounts, args):
    account = active_account(accounts, args.account)
    _, end = current_period(account)
    plan = account.get("pending_plan", account["plan"])
    price = PLANS[plan]
    print(f"Next invoice for {args.account}, due {end}:")
    print(f"  {plan} plan, {end} to {period_end(end)}: {format_cents(price)}")
    print(f"Total: {format_cents(price)}")


def renew(accounts, args):
    account = active_account(accounts, args.account)
    _, end = current_period(account)
    if args.today < end:
        raise BillingError(f"{args.account}'s period runs until {end}; renew on or after then")
    plan = account.pop("pending_plan", account["plan"])
    account["plan"] = plan
    price = PLANS[plan]
    next_end = period_end(end)
    account["period_start"], account["period_end"] = end.isoformat(), next_end.isoformat()
    add_charge(account, args.today, price, f"{plan} plan, {end} to {next_end}")
    print(f"Renewed {args.account} on the {plan} plan for {end} to {next_end}: "
          f"charged {format_cents(price)}")


def cancel(accounts, args):
    account = active_account(accounts, args.account)
    start, end = period_holding(args.account, account, args.today)
    left, length = days_left(args.today, end), days_in_period(start, end)
    refund = prorate(PLANS[account["plan"]], left, length)
    account["status"] = "cancelled"
    add_charge(account, args.today, -refund, f"refund, {left} of {length} days left")
    print(f"Cancelled {args.account} on {args.today}: refunded {format_cents(refund)} "
          f"({left} of {length} days left)")


def change_plan(accounts, args):
    account = active_account(accounts, args.account)
    start, end = period_holding(args.account, account, args.today)
    if args.plan not in PLANS:
        raise BillingError(f"unknown plan {args.plan}; the plans are {', '.join(PLANS)}")
    old = account["plan"]
    if args.plan == old:
        raise BillingError(f"{args.account} is already on the {old} plan")
    if PLANS[args.plan] < PLANS[old]:
        account["pending_plan"] = args.plan
        print(f"{args.account} moves from {old} to {args.plan} on {end}; nothing is charged now")
        return
    left = days_left(args.today, end)
    charge = prorate(PLANS[args.plan] - PLANS[old], left, days_in_period(start, end))
    account["plan"] = args.plan
    add_charge(account, args.today, charge, f"{args.plan} plan from {args.today}")
    print(f"Changed {args.account} from {old} to {args.plan}: charged {format_cents(charge)} "
          f"for the {left} days left")


def build_parser():
    as_of = argparse.ArgumentParser(add_help=False)
    as_of.add_argument("--today", required=True, type=date.fromisoformat, metavar="YYYY-MM-DD",
                       help="the date to bill as of")
    as_of.add_argument("--accounts", default="accounts.json", metavar="FILE",
                       help="the accounts file (default: accounts.json)")
    parser = argparse.ArgumentParser(prog="billing", description="Bill monthly subscriptions.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, run, writes, summary in (
        ("preview", preview, False, "print the account's next invoice"),
        ("renew", renew, True, "start the next period and charge for it"),
        ("cancel", cancel, True, "end the subscription and refund the days left"),
        ("change-plan", change_plan, True, "move the account to another plan"),
    ):
        command = commands.add_parser(name, parents=[as_of], help=summary)
        command.add_argument("account")
        if name == "change-plan":
            command.add_argument("plan")
        command.set_defaults(run=run, writes=writes)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        accounts = read_accounts(args.accounts)
        args.run(accounts, args)
    except BillingError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.writes:
        accounts_file.save(args.accounts, accounts)
    return 0

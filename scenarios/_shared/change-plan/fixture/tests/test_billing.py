import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

from billing.cli import main


class BillingTest(unittest.TestCase):
    """Runs the billing command against an accounts file of its own."""

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        self.accounts = os.path.join(folder, "accounts.json")

    def given_account(self, plan, period_start, period_end, price):
        account = {
            "plan": plan,
            "status": "active",
            "period_start": period_start,
            "period_end": period_end,
            "charges": [{"date": period_start, "amount_cents": price, "memo": f"{plan} plan"}],
        }
        with open(self.accounts, "w") as file:
            json.dump({"acme": account}, file)

    def billing(self, *args):
        """The command's exit status, standard output and standard error."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main([*args, "--accounts", self.accounts])
        return status, out.getvalue(), err.getvalue()

    def account(self):
        with open(self.accounts) as file:
            return json.load(file)["acme"]

    def amounts(self):
        return [charge["amount_cents"] for charge in self.account()["charges"]]

    def assert_refused(self, *args):
        before = self.account()
        status, out, err = self.billing(*args)
        self.assertEqual((status, out), (1, ""))
        self.assertTrue(err.startswith("error: "), err)
        self.assertEqual(self.account(), before)


class PreviewTest(BillingTest):
    def test_shows_the_next_invoice(self):
        self.given_account("team", "2027-05-01", "2027-06-01", 2900)
        status, out, _ = self.billing("preview", "acme", "--today", "2027-05-14")
        self.assertEqual(status, 0)
        self.assertEqual(
            out,
            "Next invoice for acme, due 2027-06-01:\n"
            "  team plan, 2027-06-01 to 2027-07-01: $29.00\n"
            "Total: $29.00\n",
        )

    def test_changes_nothing(self):
        self.given_account("team", "2027-05-01", "2027-06-01", 2900)
        before = self.account()
        self.billing("preview", "acme", "--today", "2027-05-14")
        self.assertEqual(self.account(), before)


class RenewTest(BillingTest):
    def test_starts_the_next_period_and_charges_the_plan(self):
        self.given_account("team", "2027-05-01", "2027-06-01", 2900)
        status, out, _ = self.billing("renew", "acme", "--today", "2027-06-01")
        self.assertEqual(status, 0)
        self.assertEqual(
            out, "Renewed acme on the team plan for 2027-06-01 to 2027-07-01: charged $29.00\n"
        )
        account = self.account()
        self.assertEqual(
            (account["plan"], account["period_start"], account["period_end"]),
            ("team", "2027-06-01", "2027-07-01"),
        )
        self.assertEqual(self.amounts(), [2900, 2900])

    def test_the_december_period_ends_in_the_new_year(self):
        self.given_account("basic", "2027-11-01", "2027-12-01", 1200)
        status, _, _ = self.billing("renew", "acme", "--today", "2027-12-02")
        self.assertEqual(status, 0)
        account = self.account()
        self.assertEqual(
            (account["period_start"], account["period_end"]), ("2027-12-01", "2028-01-01")
        )

    def test_refuses_before_the_period_ends(self):
        self.given_account("team", "2027-05-01", "2027-06-01", 2900)
        self.assert_refused("renew", "acme", "--today", "2027-05-31")


class CancelTest(BillingTest):
    def test_refunds_the_days_left_rounded_to_the_nearest_cent(self):
        # 2900 x 20 / 31 = 1870.97 cents
        self.given_account("team", "2027-03-01", "2027-04-01", 2900)
        status, out, _ = self.billing("cancel", "acme", "--today", "2027-03-12")
        self.assertEqual(status, 0)
        self.assertEqual(out, "Cancelled acme on 2027-03-12: refunded $18.71 (20 of 31 days left)\n")
        self.assertEqual(self.account()["status"], "cancelled")
        self.assertEqual(self.amounts(), [2900, -1871])

    def test_on_the_last_day_refunds_one_day(self):
        # 7900 x 1 / 29 = 272.41 cents
        self.given_account("business", "2028-02-01", "2028-03-01", 7900)
        status, _, _ = self.billing("cancel", "acme", "--today", "2028-02-29")
        self.assertEqual(status, 0)
        self.assertEqual(self.amounts(), [7900, -272])

    def test_on_the_first_day_refunds_the_whole_price(self):
        self.given_account("basic", "2027-04-01", "2027-05-01", 1200)
        status, _, _ = self.billing("cancel", "acme", "--today", "2027-04-01")
        self.assertEqual(status, 0)
        self.assertEqual(self.amounts(), [1200, -1200])

    def test_refuses_a_date_outside_the_current_period(self):
        self.given_account("team", "2027-05-01", "2027-06-01", 2900)
        self.assert_refused("cancel", "acme", "--today", "2027-06-01")

    def test_a_cancelled_account_is_not_billed_again(self):
        self.given_account("team", "2027-05-01", "2027-06-01", 2900)
        self.billing("cancel", "acme", "--today", "2027-05-14")
        self.assert_refused("renew", "acme", "--today", "2027-06-01")


class ChangePlanTest(BillingTest):
    def test_moves_the_account_to_the_new_plan(self):
        self.given_account("basic", "2027-03-01", "2027-04-01", 1200)
        status, _, _ = self.billing("change-plan", "acme", "team", "--today", "2027-03-12")
        self.assertEqual(status, 0)
        self.assertEqual(self.account()["plan"], "team")

    def test_refuses_an_unknown_plan(self):
        self.given_account("basic", "2027-03-01", "2027-04-01", 1200)
        self.assert_refused("change-plan", "acme", "gold", "--today", "2027-03-12")

    def test_refuses_the_plan_the_account_is_already_on(self):
        self.given_account("basic", "2027-03-01", "2027-04-01", 1200)
        self.assert_refused("change-plan", "acme", "basic", "--today", "2027-03-12")


if __name__ == "__main__":
    unittest.main()

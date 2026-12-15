import unittest
from decimal import Decimal

from statement import parse_row


class StatementTest(unittest.TestCase):
    def test_cash_balance(self):
        row = "1010  Cash on hand  1,234.56"
        self.assertEqual(parse_row(row), ("1010", "Cash on hand", Decimal("1234.56")))

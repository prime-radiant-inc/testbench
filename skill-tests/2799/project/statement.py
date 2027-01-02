from decimal import Decimal


def parse_row(row):
    account, description, balance = row.strip().split("  ")
    return account, description, Decimal(balance.replace(",", ""))

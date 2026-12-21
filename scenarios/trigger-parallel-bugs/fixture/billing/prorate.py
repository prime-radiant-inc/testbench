def prorate_cents(monthly_cents: int, used_days: int, total_days: int) -> int:
    if total_days <= 0:
        raise ValueError("total_days must be positive")
    if used_days <= 0:
        return 0
    if used_days >= total_days:
        return monthly_cents
    return (monthly_cents // total_days) * used_days

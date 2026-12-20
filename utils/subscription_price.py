"""Length in months and monthly price of a saved subscription.

A subscription stores the total that was paid. plan_price_snapshot is the monthly
price on some rows and the total on others, so it is only a fallback here."""
import calendar
from datetime import date


def period_months(start: date, end: date) -> int:
    """Calendar months when it ends on the last day of a month (the usual case,
    also when it starts mid-month), else the days rounded to months. Same rule
    as periodMonths() in static/js/subscription_form.js."""
    if end.day == calendar.monthrange(end.year, end.month)[1]:
        return max(1, (end.year - start.year) * 12 + end.month - start.month + 1)
    return max(1, int(((end - start).days + 1) / 30 + 0.5))


def monthly_price_piastres(sub) -> int:
    total, snapshot = sub.amount_paid_piastres or 0, sub.plan_price_snapshot or 0
    months = period_months(sub.start_date, sub.end_date)
    if total == 0:
        return snapshot
    if total % (months * 100) and 0 < snapshot < total:
        return snapshot  # a discount or a part month: the listed monthly price
    return round(total / months)


__all__ = ["period_months", "monthly_price_piastres"]

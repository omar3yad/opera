"""Grace days after a subscription's last day (SUBSCRIPTION_GRACE_DAYS).

A subscription in grace keeps the status ACTIVE and its card until the grace ends."""
from datetime import date, timedelta

from config import get_settings
from utils.time import cairo_now


def grace_days() -> int:
    return max(get_settings().SUBSCRIPTION_GRACE_DAYS, 0)


def grace_cutoff(today: date) -> date:
    """The oldest end date that still lets the customer in today."""
    return today - timedelta(days=grace_days())


def grace_left(sub, today: date | None = None) -> int | None:
    """Days left after today in the grace period (0 = last one), None if not in it."""
    today = today or cairo_now().date()
    if sub is None or not sub.end_date or not (grace_cutoff(today) <= sub.end_date < today):
        return None
    status = getattr(sub.status, "value", sub.status)
    return (sub.end_date - grace_cutoff(today)).days if status == "ACTIVE" else None


def grace_until(sub) -> date:
    return sub.end_date + timedelta(days=grace_days())


def renewal_start(sub, today: date) -> date:
    """First day of the period that renews this subscription: right after it when it
    still runs or is in grace (so the grace days count in the new month), else today."""
    following = sub.end_date + timedelta(days=1)
    if sub.end_date >= today:
        return following
    same_month = (following.year, following.month) == (today.year, today.month)
    return following if grace_left(sub, today) is not None and same_month else today


__all__ = ["grace_days", "grace_cutoff", "grace_left", "grace_until", "renewal_start"]

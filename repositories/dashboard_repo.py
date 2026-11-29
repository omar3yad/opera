"""Read-only aggregates for the admin dashboard charts.

Pure SQLAlchemy ORM (works on PostgreSQL and SQLite). Timestamps are stored as
naive UTC; every grouping is done in Python on the Cairo local date/hour.
"""
from collections import OrderedDict
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from models.parking_session import ParkingSession, SessionStatus
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from utils.time import (
    CAIRO_TZ,
    UTC_TZ,
    cairo_date_to_utc_end,
    cairo_date_to_utc_start,
    cairo_now,
)

MIN_WINDOW_DAYS = 8  # always return enough days to compare today with yesterday and draw a 7-day trend


def _cairo(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC_TZ).astimezone(CAIRO_TZ)


class DashboardRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def overview(self, days: int) -> dict[str, Any]:
        days = max(1, min(int(days), 90))
        today = cairo_now().date()
        window = max(days, MIN_WINDOW_DAYS)
        win_start = today - timedelta(days=window - 1)
        range_start = today - timedelta(days=days - 1)
        win_start_utc = cairo_date_to_utc_start(win_start)
        end_utc = cairo_date_to_utc_end(today)
        not_deleted = ParkingSession.is_deleted == False  # noqa: E712

        # ---- one pass over the day grid ------------------------------------
        grid: "OrderedDict[date, dict[str, Any]]" = OrderedDict()
        for i in range(window):
            d = win_start + timedelta(days=i)
            grid[d] = {
                "date": d.isoformat(),
                "tickets": 0, "subs": 0, "lost": 0,
                "entries": 0, "exits": 0,
                "stay_minutes": 0, "stay_count": 0,
            }

        # exits -> money by exit day (+ average stay)
        exited = (await self.db.execute(
            select(
                ParkingSession.exit_time, ParkingSession.amount_charged,
                ParkingSession.status, ParkingSession.is_lost_card,
                ParkingSession.duration_minutes,
            ).where(
                not_deleted,
                ParkingSession.exit_time.is_not(None),
                ParkingSession.exit_time >= win_start_utc,
                ParkingSession.exit_time < end_utc,
            )
        )).all()
        for exit_time, amount, status, is_lost, minutes in exited:
            row = grid.get(_cairo(exit_time).date())
            if row is None:
                continue
            row["exits"] += 1
            amt = int(amount or 0)
            if is_lost or status == SessionStatus.LOST_CARD:
                row["lost"] += amt
            else:
                row["tickets"] += amt
                if minutes is not None:
                    row["stay_minutes"] += int(minutes)
                    row["stay_count"] += 1

        # entries -> counts by entry day; hourly profile + type mix only for the selected range
        range_start_utc = cairo_date_to_utc_start(range_start)
        entered = (await self.db.execute(
            select(ParkingSession.entry_time, ParkingSession.session_type).where(
                not_deleted,
                ParkingSession.entry_time >= win_start_utc,
                ParkingSession.entry_time < end_utc,
            )
        )).all()
        hourly = [0] * 24
        mix = {"REGULAR": 0, "SUBSCRIBER": 0, "CLUB": 0}
        for entry_time, stype in entered:
            local = _cairo(entry_time)
            row = grid.get(local.date())
            if row is not None:
                row["entries"] += 1
            if entry_time >= range_start_utc:
                hourly[local.hour] += 1
                mix[stype if stype in mix else "REGULAR"] += 1

        # subscription payments by paid day
        paid_at = func.coalesce(Subscription.paid_at, Subscription.created_at)
        subs_rows = (await self.db.execute(
            select(paid_at, Subscription.amount_paid_piastres).where(
                Subscription.amount_paid_piastres > 0,
                paid_at >= win_start_utc,
                paid_at < end_utc,
            )
        )).all()
        for ts, amount in subs_rows:
            row = grid.get(_cairo(ts).date())
            if row is not None:
                row["subs"] += int(amount or 0)

        daily = list(grid.values())

        # ---- today vs yesterday --------------------------------------------
        t_row, y_row = daily[-1], daily[-2]

        def total(r: dict[str, Any]) -> int:
            return r["tickets"] + r["subs"] + r["lost"]

        avg_stay_today = (t_row["stay_minutes"] // t_row["stay_count"]) if t_row["stay_count"] else 0

        # ---- expiring subscriptions (next 7 days) ---------------------------
        soon = today + timedelta(days=7)
        expiring = (await self.db.execute(
            select(
                Subscriber.full_name, Subscription.plate_number, Subscription.end_date,
            )
            .join(Subscriber, Subscriber.id == Subscription.subscriber_id)
            .where(
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.end_date >= today,
                Subscription.end_date <= soon,
            )
            .order_by(Subscription.end_date.asc())
            .limit(6)
        )).all()

        # ---- recent activity -------------------------------------------------
        last_event = func.coalesce(ParkingSession.exit_time, ParkingSession.entry_time)
        recent_rows = (await self.db.execute(
            select(
                ParkingSession.card_code, ParkingSession.plate_number, ParkingSession.session_type,
                ParkingSession.entry_time, ParkingSession.exit_time, ParkingSession.amount_charged,
            )
            .where(not_deleted)
            .order_by(last_event.desc())
            .limit(8)
        )).all()

        peak_hour = max(range(24), key=lambda h: hourly[h]) if any(hourly) else None
        return {
            "range": {"days": days, "start": range_start.isoformat(), "end": today.isoformat()},
            "daily": daily,
            "hourly": hourly,
            "peak_hour": peak_hour,
            "mix": mix,
            "totals": {
                "tickets": sum(r["tickets"] for r in daily[-days:]),
                "subs": sum(r["subs"] for r in daily[-days:]),
                "lost": sum(r["lost"] for r in daily[-days:]),
            },
            "today": {
                "revenue": total(t_row),
                "revenue_yesterday": total(y_row),
                "entries": t_row["entries"],
                "entries_yesterday": y_row["entries"],
                "exits": t_row["exits"],
                "avg_stay_minutes": avg_stay_today,
            },
            "expiring": [
                {"name": n, "plate": p, "end_date": e.isoformat(), "days_left": (e - today).days}
                for n, p, e in expiring
            ],
            "recent": [
                {
                    "card_code": c, "plate": p, "type": t or "REGULAR",
                    "entry_time": _cairo(en).strftime("%Y-%m-%dT%H:%M:%S"),
                    "exit_time": _cairo(ex).strftime("%Y-%m-%dT%H:%M:%S") if ex else None,
                    "amount": int(a) if a is not None else None,
                }
                for c, p, t, en, ex, a in recent_rows
            ],
        }

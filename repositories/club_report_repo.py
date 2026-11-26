"""Read-only reporting queries for club-member (عضو نادي) sessions.

Written with the SQLAlchemy ORM so they run on both PostgreSQL and SQLite.
Per-day grouping is done in Python on the Cairo local date (timestamps are
stored as naive UTC).
"""
from collections import OrderedDict
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select, func, and_
from sqlalchemy.ext.asyncio import AsyncSession

from models.parking_card import ParkingCard
from models.parking_session import ParkingSession, SessionType
from models.user import User
from utils.time import cairo_date_to_utc_start, cairo_date_to_utc_end, CAIRO_TZ, UTC_TZ

CLUB = SessionType.CLUB.value


def _to_cairo_date(dt: datetime) -> date:
    return dt.replace(tzinfo=UTC_TZ).astimezone(CAIRO_TZ).date()


class ClubReportRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _base(self):
        return [
            ParkingSession.session_type == CLUB,
            ParkingSession.is_deleted == False,  # noqa: E712
        ]

    async def kpis(self, start: date, end: date) -> dict[str, Any]:
        start_utc, end_utc = cairo_date_to_utc_start(start), cairo_date_to_utc_end(end)
        base = self._base()

        entries = (await self.db.execute(
            select(func.count(ParkingSession.id)).where(
                *base, ParkingSession.entry_time >= start_utc, ParkingSession.entry_time < end_utc
            )
        )).scalar() or 0
        exits = (await self.db.execute(
            select(func.count(ParkingSession.id)).where(
                *base, ParkingSession.exit_time.is_not(None),
                ParkingSession.exit_time >= start_utc, ParkingSession.exit_time < end_utc,
            )
        )).scalar() or 0
        avg_minutes = (await self.db.execute(
            select(func.avg(ParkingSession.duration_minutes)).where(
                *base, ParkingSession.status == "COMPLETED",
                ParkingSession.exit_time >= start_utc, ParkingSession.exit_time < end_utc,
                ParkingSession.duration_minutes.is_not(None),
            )
        )).scalar()
        lost = (await self.db.execute(
            select(func.count(ParkingSession.id)).where(
                *base, ParkingSession.is_lost_card == True,  # noqa: E712
                ParkingSession.exit_time >= start_utc, ParkingSession.exit_time < end_utc,
            )
        )).scalar() or 0
        return {
            "entries": int(entries),
            "exits": int(exits),
            "avg_minutes": int(round(avg_minutes)) if avg_minutes is not None else 0,
            "lost": int(lost),
        }

    async def currently_inside(self) -> list[dict[str, Any]]:
        rows = (await self.db.execute(
            select(ParkingSession, User.full_name)
            .join(User, User.id == ParkingSession.operator_id, isouter=True)
            .where(*self._base(), ParkingSession.exit_time.is_(None))
            .order_by(ParkingSession.entry_time.asc())
        )).all()
        now = datetime.utcnow()
        return [
            {
                "session_id": s.id,
                "card_code": s.card_code,
                "plate_number": s.plate_number,
                "entry_time": s.entry_time,
                "operator_name": name,
                "minutes_so_far": max(int((now - s.entry_time).total_seconds() // 60), 0),
            }
            for s, name in rows
        ]

    async def per_day(self, start: date, end: date) -> list[dict[str, Any]]:
        start_utc, end_utc = cairo_date_to_utc_start(start), cairo_date_to_utc_end(end)
        base = self._base()
        entry_times = (await self.db.execute(
            select(ParkingSession.entry_time).where(
                *base, ParkingSession.entry_time >= start_utc, ParkingSession.entry_time < end_utc
            )
        )).scalars().all()
        exited = (await self.db.execute(
            select(ParkingSession.exit_time, ParkingSession.duration_minutes).where(
                *base, ParkingSession.exit_time.is_not(None),
                ParkingSession.exit_time >= start_utc, ParkingSession.exit_time < end_utc,
            )
        )).all()

        days: "OrderedDict[date, dict[str, Any]]" = OrderedDict()
        d = start
        while d <= end:
            days[d] = {"day": d, "entries": 0, "exits": 0, "total_minutes": 0}
            d += timedelta(days=1)
        for t in entry_times:
            key = _to_cairo_date(t)
            if key in days:
                days[key]["entries"] += 1
        for t, minutes in exited:
            key = _to_cairo_date(t)
            if key in days:
                days[key]["exits"] += 1
                days[key]["total_minutes"] += int(minutes or 0)
        return list(days.values())

    async def per_card(self, start: date, end: date) -> list[dict[str, Any]]:
        """One row per club card (including cards with zero visits in the range)."""
        start_utc, end_utc = cairo_date_to_utc_start(start), cairo_date_to_utc_end(end)
        joined = and_(
            ParkingSession.card_id == ParkingCard.id,
            ParkingSession.session_type == CLUB,
            ParkingSession.is_deleted == False,  # noqa: E712
            ParkingSession.entry_time >= start_utc,
            ParkingSession.entry_time < end_utc,
        )
        rows = (await self.db.execute(
            select(
                ParkingCard.card_code,
                func.count(ParkingSession.id),
                func.coalesce(func.sum(ParkingSession.duration_minutes), 0),
                func.max(ParkingSession.entry_time),
            )
            .select_from(ParkingCard)
            .join(ParkingSession, joined, isouter=True)
            .where(ParkingCard.card_type == "CLUB")
            .group_by(ParkingCard.card_code)
            .order_by(ParkingCard.card_code.asc())
        )).all()
        return [
            {
                "card_code": code,
                "visits": int(visits or 0),
                "total_minutes": int(total or 0),
                "last_entry": last,
            }
            for code, visits, total, last in rows
        ]

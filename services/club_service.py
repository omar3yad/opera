"""Club-member (عضو نادي) capacity helpers.

The active club count always comes from the database: the app runs several
gunicorn workers, so nothing in memory is shared between them.
"""
from sqlalchemy import select, func, text
from sqlalchemy.ext.asyncio import AsyncSession

from models.parking_session import ParkingSession, SessionType

# Arbitrary constant key for the PostgreSQL advisory lock that serialises club entries.
CLUB_ENTRY_LOCK_KEY = 724001


class ClubService:
    def __init__(self, db: AsyncSession, settings):
        self.db = db
        self.settings = settings

    def limit(self) -> int:
        return int(self.settings.CLUB_MAX_ACTIVE)

    def _dialect(self) -> str:
        return self.db.get_bind().dialect.name

    async def lock_for_entry(self) -> None:
        """Serialise concurrent club entries (PostgreSQL only; released at commit/rollback)."""
        if self._dialect() == "postgresql":
            await self.db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": CLUB_ENTRY_LOCK_KEY})

    async def count_active(self) -> int:
        result = await self.db.execute(
            select(func.count(ParkingSession.id)).where(
                ParkingSession.session_type == SessionType.CLUB.value,
                ParkingSession.exit_time.is_(None),
                ParkingSession.is_deleted == False,  # noqa: E712
            )
        )
        return int(result.scalar() or 0)

    async def status(self) -> dict:
        active = await self.count_active()
        limit = self.limit()
        return {"active": active, "limit": limit, "available": max(limit - active, 0)}


__all__ = ["ClubService", "CLUB_ENTRY_LOCK_KEY"]

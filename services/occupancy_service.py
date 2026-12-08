"""Garage occupancy: cars inside vs. the capacity the admin sets."""
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.garage_settings import DEFAULT_GARAGE_CAPACITY, GarageSettings
from models.parking_session import ParkingSession, SessionStatus

MAX_GARAGE_CAPACITY = 100_000



class OccupancyService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_capacity(self) -> int:
        """Admin-set capacity (garage_settings row 1), or the default if unset.
        The table comes from migration b6c2e8f4a913: run it before deploying."""
        result = await self.db.execute(
            select(GarageSettings.capacity).where(GarageSettings.id == 1)
        )
        value = result.scalar_one_or_none()
        return int(value) if value else DEFAULT_GARAGE_CAPACITY

    async def set_capacity(self, capacity: int, admin_id: int) -> tuple[int, int]:
        """Save a new capacity; returns (old, new). The caller commits."""
        if capacity < 1 or capacity > MAX_GARAGE_CAPACITY:
            raise ValueError("capacity out of range")
        row = await self.db.get(GarageSettings, 1)
        if row is None:
            row = GarageSettings(id=1, capacity=capacity, updated_by_id=admin_id)
            self.db.add(row)
            old = DEFAULT_GARAGE_CAPACITY
        else:
            old = int(row.capacity)
            row.capacity = capacity
            row.updated_by_id = admin_id
        await self.db.flush()
        return old, capacity

    async def count_inside(self) -> int:
        result = await self.db.execute(
            select(func.count(ParkingSession.id)).where(
                ParkingSession.status == SessionStatus.ACTIVE,
                ParkingSession.is_deleted == False,  # noqa: E712
            )
        )
        return int(result.scalar() or 0)

    async def status(self) -> dict:
        inside = await self.count_inside()
        capacity = await self.get_capacity()
        pct = round(inside * 100 / max(capacity, 1))
        level = "full" if pct >= 90 else ("busy" if pct >= 70 else "ok")
        return {
            "inside": inside,
            "capacity": capacity,
            "available": max(capacity - inside, 0),
            "pct": pct,
            "level": level,
        }


__all__ = ["OccupancyService", "MAX_GARAGE_CAPACITY"]

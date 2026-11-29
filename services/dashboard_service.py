"""Builds the payload behind the admin dashboard (charts + live numbers)."""
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from config import get_settings
from repositories.dashboard_repo import DashboardRepository
from repositories.report_repo import ReportRepository
from services.club_service import ClubService
from services.report_service import ReportService


async def build_overview(db: AsyncSession, days: int) -> dict[str, Any]:
    data = await DashboardRepository(db).overview(days)
    stats = await ReportService(db, ReportRepository(db)).get_live_stats()
    club = await ClubService(db, get_settings()).status()
    data["live"] = {
        "active": stats.active_sessions,
        "capacity": stats.total_capacity,
        "open_shifts": stats.open_shifts,
        "club_active": club["active"],
        "club_limit": club["limit"],
    }
    return data


__all__ = ["build_overview"]

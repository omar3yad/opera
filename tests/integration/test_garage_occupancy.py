"""Admin-set garage capacity and the occupancy shown at the gates."""
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import AuditLog, GarageSettings
from models.parking_card import CardStatus, ParkingCard
from models.parking_session import ParkingSession, SessionStatus
from models.user import User, UserRole
from services.auth_service import AuthService
from services.occupancy_service import OccupancyService


async def login(db, auth_service, client, role=UserRole.ADMIN, gate=None, name="occ_admin"):
    user = User(username=name, full_name=name, role=role, gate_number=gate, is_active=True,
                hashed_password=auth_service.hash_password("pass12345"))
    db.add(user)
    await db.commit()
    await db.refresh(user)
    client.cookies.set("pgms_token", auth_service.create_access_token(user.id, user.role.value))
    return user


async def park(db, user_id, n, status=SessionStatus.ACTIVE):
    for i in range(n):
        card = ParkingCard(card_code=f"OCC_{status.value}_{i}", status=CardStatus.IN_USE)
        db.add(card)
        await db.flush()
        db.add(ParkingSession(card_id=card.id, card_code=card.card_code, gate_number=1, shift_id=1,
                              operator_id=user_id, entry_time=datetime.utcnow() - timedelta(minutes=5),
                              status=status))
    await db.commit()


@pytest.mark.asyncio
async def test_default_capacity_without_row(db_session: AsyncSession):
    st = await OccupancyService(db_session).status()
    assert st == {"inside": 0, "capacity": 1050, "available": 1050, "pct": 0, "level": "ok"}


@pytest.mark.asyncio
async def test_admin_sets_capacity_and_occupancy_follows(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    admin = await login(db_session, auth_service, async_client)
    await park(db_session, admin.id, 8)
    await park(db_session, admin.id, 3, status=SessionStatus.COMPLETED)

    res = await async_client.put("/api/v1/admin/garage/capacity", json={"capacity": 10})
    assert res.status_code == 200
    data = res.json()["data"]
    assert data == {"inside": 8, "capacity": 10, "available": 2, "pct": 80, "level": "busy"}

    row = (await db_session.execute(select(GarageSettings).where(GarageSettings.id == 1))).scalar_one()
    assert row.capacity == 10 and row.updated_by_id == admin.id
    log = (await db_session.execute(
        select(AuditLog).where(AuditLog.action == "GARAGE_CAPACITY_UPDATED"))).scalar_one()
    assert '"capacity": 10' in log.payload_after

    res = await async_client.put("/api/v1/admin/garage/capacity", json={"capacity": 8})
    assert res.json()["data"]["level"] == "full"

    live = (await async_client.get("/api/v1/admin/stats/live")).json()["data"]
    assert live["total_capacity"] == 8 and live["occupancy_pct"] == 100


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [0, -5, 1_000_000])
async def test_capacity_rejects_bad_values(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService, bad
):
    await login(db_session, auth_service, async_client)
    res = await async_client.put("/api/v1/admin/garage/capacity", json={"capacity": bad})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_operator_cannot_change_capacity(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    await login(db_session, auth_service, async_client, role=UserRole.OPERATOR, gate=2, name="occ_op")
    res = await async_client.put("/api/v1/admin/garage/capacity", json={"capacity": 5})
    assert res.status_code in (401, 403)


@pytest.mark.asyncio
async def test_admin_rates_page_shows_capacity_box(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    await login(db_session, auth_service, async_client)
    res = await async_client.get("/ui/admin/rates")
    assert res.status_code == 200
    assert "سعة الجراج" in res.text and 'id="capacity-input"' in res.text


@pytest.mark.asyncio
async def test_gate_screen_shows_occupancy_and_api_refreshes_it(async_client, db_session, auth_service):
    from tests.integration.test_ui_operator_routes import (
        open_operator_shift, setup_operator, setup_pricing_rule)
    op = await setup_operator(db_session, auth_service, async_client)
    await setup_pricing_rule(db_session)
    await open_operator_shift(db_session, op.id)
    db_session.add(GarageSettings(id=1, capacity=20))
    await db_session.commit()
    await park(db_session, op.id, 5)

    html = (await async_client.get("/ui/operator/dashboard")).text
    assert 'id="occ-pill"' in html and 'id="occ-pct"' in html
    assert ">25%<" in html and ">5</b> من <span id=\"occ-capacity\">20<" in html

    data = (await async_client.get("/ui/operator/api/recent-sessions")).json()
    assert data["occupancy"] == {"inside": 5, "capacity": 20, "available": 15, "pct": 25, "level": "ok"}

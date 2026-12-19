"""Sessions page, cars inside for more than 24 hours: the manager lets out some or all at once."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from models.audit_log import AuditLog
from models.parking_card import CardStatus, ParkingCard
from models.parking_session import ParkingSession, SessionStatus
from models.shift import Shift
from models.user import User, UserRole
from tests.integration.test_ui_subscriptions import setup_admin

URL = "/api/v1/admin/sessions/bulk-close"
PAGE = "/ui/admin/sessions?status=ACTIVE&long_stay=true"


async def _cars(db, auth, hours):
    op = User(full_name="عامل", username="ent", hashed_password=auth.hash_password("x1234"),
              role=UserRole.OPERATOR, gate_number=1, is_active=True)
    db.add(op)
    await db.flush()
    shift = Shift(operator_id=op.id, gate_number=1, started_at=datetime.utcnow(), opening_cash_egp=0)
    db.add(shift)
    await db.flush()
    ids = []
    for n, h in enumerate(hours):
        card = ParkingCard(card_code=f"9{n:03d}", status=CardStatus.IN_USE)
        db.add(card)
        await db.flush()
        s = ParkingSession(card_id=card.id, card_code=card.card_code, gate_number=1, shift_id=shift.id,
                           operator_id=op.id, entry_time=datetime.utcnow() - timedelta(hours=h))
        db.add(s)
        await db.flush()
        ids.append(s.id)
    await db.commit()
    return ids


@pytest.mark.asyncio
async def test_only_the_chosen_cars_leave(db_session, auth_service, async_client):
    admin_id = (await setup_admin(db_session, auth_service, async_client)).id
    a, b, kept, fresh = await _cars(db_session, auth_service, [30, 700, 50, 3])
    r = await async_client.post(URL, json={"session_ids": [a, b, b, fresh, 99999], "override_note": "جرد"})
    assert r.status_code == 200, r.text
    assert r.json() == {"closed": [a, b], "skipped": [fresh, 99999]}
    db_session.expire_all()
    for sid in (a, b):
        s = await db_session.get(ParkingSession, sid)
        assert (s.status, s.amount_charged, s.admin_override_by, s.admin_override_note) == (
            SessionStatus.COMPLETED, 0, admin_id, "جرد")
        assert (await db_session.get(ParkingCard, s.card_id)).status == CardStatus.AVAILABLE
    for sid in (kept, fresh):
        assert (await db_session.get(ParkingSession, sid)).status == SessionStatus.ACTIVE
    logs = (await db_session.execute(select(AuditLog.entity_id).where(
        AuditLog.action == "ADMIN_SESSION_CLOSED"))).scalars().all()
    assert sorted(logs) == sorted([a, b])
    # pressing again changes nothing
    assert (await async_client.post(URL, json={"session_ids": [a]})).json() == {"closed": [], "skipped": [a]}


@pytest.mark.asyncio
async def test_page_shows_every_long_stay_car_with_a_checkbox(db_session, auth_service, async_client):
    await setup_admin(db_session, auth_service, async_client)
    await _cars(db_session, auth_service, [30] * 130 + [2])
    html = (await async_client.get(PAGE)).text
    assert html.count('class="bulk-row"') == 130 and 'id="bulkAll"' in html
    html = (await async_client.get("/ui/admin/sessions?status=ACTIVE")).text
    assert "bulk-row" not in html and "bulk_close.js" not in html


@pytest.mark.asyncio
async def test_needs_an_admin(db_session, auth_service, async_client):
    ids = await _cars(db_session, auth_service, [30])
    assert (await async_client.post(URL, json={"session_ids": ids})).status_code in (401, 403)
    db_session.expire_all()
    assert (await db_session.get(ParkingSession, ids[0])).status == SessionStatus.ACTIVE

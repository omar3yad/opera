"""Entry / exit flow while cameras are off (the default). In Opera the
camera panel appears only after the admin enables the gate camera."""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from models.parking_card import ParkingCard, CardStatus
from models.parking_session import ParkingSession
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from models.subscription_plan import SubscriptionPlan
from models.user import User, UserRole
from tests.integration.test_ui_operator_routes import (
    open_operator_shift,
    setup_operator,
    setup_pricing_rule,
)


async def _make_card(db_session, code="5001"):
    card = ParkingCard(card_code=code, status=CardStatus.AVAILABLE)
    db_session.add(card)
    await db_session.commit()
    return card


async def _make_subscription(db_session, card, admin_id, *, start, end, status):
    plan = SubscriptionPlan(label="شهري", duration_days=30, price_piastres=50000, created_by=admin_id)
    sub_user = Subscriber(full_name="أحمد علي", plate_number="ص ب ع 123")
    db_session.add_all([plan, sub_user])
    await db_session.flush()
    sub = Subscription(
        subscriber_id=sub_user.id,
        plan_id=plan.id,
        card_id=card.id,
        plate_number=sub_user.plate_number,
        start_date=start,
        end_date=end,
        status=status,
        amount_paid_piastres=50000,
        plan_price_snapshot=50000,
        renewal_count=0,
    )
    db_session.add(sub)
    await db_session.commit()
    return sub


@pytest.mark.asyncio
async def test_entry_pos_dashboard_has_no_camera(async_client, db_session, auth_service):
    op = await setup_operator(db_session, auth_service, async_client)
    await setup_pricing_rule(db_session)
    await open_operator_shift(db_session, op.id)

    res = await async_client.get("/ui/operator/dashboard")
    assert res.status_code == 200
    html = res.text
    assert 'id="card-code-input"' in html
    assert 'id="pe-expired-box"' in html
    assert 'data-gate="1"' in html
    # cameras are off by default: no camera panel on the entry screen
    assert 'id="pe-camera"' not in html
    assert 'id="recent-sessions-tbody"' in html
    assert "جراج الأوبرا" in html


@pytest.mark.asyncio
async def test_entry_scan_creates_session_without_capture(async_client, db_session, auth_service):
    op = await setup_operator(db_session, auth_service, async_client)
    await setup_pricing_rule(db_session)
    await open_operator_shift(db_session, op.id)
    await _make_card(db_session, "5001")

    res = await async_client.post("/ui/operator/api/scan", json={"card_code": "5001"})
    data = res.json()
    assert res.status_code == 200, data
    assert data["success"] is True and data["type"] == "entry"
    assert data.get("plate_capture") is None

    # Optional plate typed on the POS is saved on the session
    res = await async_client.post(
        f"/ui/operator/api/sessions/{data['session_id']}/plate-override",
        json={"plate_number": "ن ج م 4455"},
    )
    assert res.json()["success"] is True
    db_session.expire_all()
    row = (await db_session.execute(select(ParkingSession).where(ParkingSession.id == data["session_id"]))).scalar_one()
    assert row.plate_number == "ن ج م 4455"


@pytest.mark.asyncio
async def test_lapsed_subscription_alerts_and_never_enters_as_visitor(async_client, db_session, auth_service):
    op = await setup_operator(db_session, auth_service, async_client)
    await setup_pricing_rule(db_session)
    await open_operator_shift(db_session, op.id)
    card = await _make_card(db_session, "5002")
    today = date.today()
    # Still marked ACTIVE (no restart has expired it yet) but the end date and the grace days have passed.
    await _make_subscription(
        db_session, card, op.id,
        start=today - timedelta(days=40), end=today - timedelta(days=8),
        status=SubscriptionStatus.ACTIVE,
    )

    res = await async_client.post("/ui/operator/api/scan", json={"card_code": "5002"})
    data = res.json()
    assert data["success"] is False
    assert data.get("expired_subscription") is True
    assert data["subscriber_name"] == "أحمد علي"

    # an old cached page may still send force_regular: it no longer opens a paid ticket
    res = await async_client.post("/ui/operator/api/scan", json={"card_code": "5002", "force_regular": True})
    data = res.json()
    assert data["success"] is False and data["expired_subscription"] is True
    assert (await db_session.execute(select(ParkingSession))).first() is None


@pytest.mark.asyncio
async def test_valid_subscription_enters_as_subscriber(async_client, db_session, auth_service):
    op = await setup_operator(db_session, auth_service, async_client)
    await setup_pricing_rule(db_session)
    await open_operator_shift(db_session, op.id)
    card = await _make_card(db_session, "5003")
    today = date.today()
    await _make_subscription(
        db_session, card, op.id,
        start=today - timedelta(days=1), end=today + timedelta(days=20),
        status=SubscriptionStatus.ACTIVE,
    )

    res = await async_client.post("/ui/operator/api/scan", json={"card_code": "5003"})
    data = res.json()
    assert data["success"] is True, data
    assert data["is_subscribed"] is True
    assert data["subscription"]["subscriber_name"] == "أحمد علي"


@pytest.mark.asyncio
async def test_exit_operator_cannot_use_entry_and_edge_routes_are_gone(async_client, db_session, auth_service):
    hashed = auth_service.hash_password("exitpass")
    user = User(full_name="Exit", username="exit1", hashed_password=hashed,
                role=UserRole.OPERATOR, gate_number=2, is_active=True)
    db_session.add(user)
    await db_session.commit()
    async_client.cookies.set("pgms_token", auth_service.create_access_token(user.id, user.role.value))

    res = await async_client.get("/ui/operator/entry", follow_redirects=False)
    assert res.status_code in (302, 303)

    res = await async_client.get("/ui/operator/api/sessions/1/plate")
    assert res.status_code in (404, 405)
    res = await async_client.get("/ui/admin/sessions/1/plate-image")
    assert res.status_code in (303, 401, 403, 404)

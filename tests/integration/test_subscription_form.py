"""New subscriber + first subscription on one page: atomic onboarding API,
live plate/card lookups, and the shared form for existing subscribers."""
from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.audit_log import AuditLog
from models.parking_card import CardStatus, ParkingCard
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from models.subscription_plan import SubscriptionPlan
from models.user import User, UserRole
from services.auth_service import AuthService
from tests.integration.test_ui_subscriptions import setup_admin
from utils.time import cairo_now

TODAY = cairo_now().date()


async def _base(db: AsyncSession, admin_id: int) -> SubscriptionPlan:
    plan = SubscriptionPlan(label="شهري", duration_days=30, price_piastres=150000, is_active=True, created_by=admin_id)
    db.add(plan)
    db.add_all([
        ParkingCard(card_code="S-100", status=CardStatus.AVAILABLE),
        ParkingCard(card_code="S-101", status=CardStatus.AVAILABLE),
        ParkingCard(card_code="S-LOST", status=CardStatus.LOST),
        ParkingCard(card_code="S-IN", status=CardStatus.IN_USE),
        ParkingCard(card_code="GYM-1", status=CardStatus.AVAILABLE, card_type="CLUB"),
    ])
    await db.commit()
    return plan


def _payload(plan_id, **kw):
    kw = dict(kw)
    if "plan_id" in kw:
        plan_id = kw.pop("plan_id")
    end = date(TODAY.year + (TODAY.month // 12), TODAY.month % 12 + 1, 1) - timedelta(days=1)
    body = {
        "full_name": "عمر أيمن", "plate_number": "ع م ر 321", "phone_number": "01012345678",
        "company_name": "شركة الأمل", "notes": "عميل جديد",
        "plan_id": plan_id, "card_code": "S-100",
        "start_date": TODAY.isoformat(), "end_date": end.isoformat(),
        "amount_paid_egp": 1500, "subscription_notes": "كاش",
    }
    body.update(kw)
    return body


async def _count(db, model):
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


@pytest.mark.asyncio
async def test_onboard_creates_subscriber_and_subscription_together(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    plan = await _base(db_session, admin.id)

    admin_id = admin.id
    r = await async_client.post("/api/v1/subscriptions/onboard", json=_payload(plan.id))
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["status"] == "ACTIVE"

    db_session.expire_all()
    sub = await db_session.get(Subscriber, data["subscriber_id"])
    assert sub.full_name == "عمر أيمن" and sub.company_name == "شركة الأمل" and sub.phone_number == "01012345678"
    s = await db_session.get(Subscription, data["subscription_id"])
    assert s.subscriber_id == sub.id and s.amount_paid_piastres == 150000 and s.collected_by == admin_id
    card = (await db_session.execute(select(ParkingCard).where(ParkingCard.card_code == "S-100"))).scalar_one()
    assert card.status == CardStatus.IN_USE
    actions = (await db_session.execute(select(AuditLog.action))).scalars().all()
    assert "SUBSCRIBER_CREATED" in actions and "SUBSCRIPTION_CREATED" in actions


@pytest.mark.asyncio
@pytest.mark.parametrize("override,status,field", [
    ({"card_code": "NOPE"}, 404, "card"),
    ({"card_code": "S-LOST"}, 409, "card"),
    ({"card_code": "S-IN"}, 409, "card"),
    ({"card_code": "GYM-1"}, 409, "card"),
    ({"end_date": (TODAY - timedelta(days=1)).isoformat()}, 422, "period"),
    ({"plan_id": 9999}, 404, "plan"),
])
async def test_onboard_failure_leaves_nothing_behind(override, status, field, async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    plan = await _base(db_session, admin.id)

    body = _payload(plan.id)
    body.update(override)
    r = await async_client.post("/api/v1/subscriptions/onboard", json=body)
    assert r.status_code == status, r.text
    body = r.json()
    assert body["field"] == field and isinstance(body["detail"], str) and body["detail"]
    db_session.expire_all()
    assert await _count(db_session, Subscriber) == 0       # no orphan subscriber
    assert await _count(db_session, Subscription) == 0


@pytest.mark.asyncio
async def test_onboard_duplicate_plate_ignores_spacing(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    plan = await _base(db_session, admin.id)
    first = await async_client.post("/api/v1/subscriptions/onboard", json=_payload(plan.id))
    assert first.status_code == 201

    r = await async_client.post("/api/v1/subscriptions/onboard",
                                json=_payload(plan.id, plate_number="عمر٣٢١", card_code="S-101", full_name="تاني"))
    assert r.status_code == 409
    assert r.json()["field"] == "plate"
    assert r.json()["subscriber_id"] == first.json()["data"]["subscriber_id"]
    assert "عمر أيمن" in r.json()["detail"]

    look = (await async_client.get("/api/v1/subscriptions/lookup/plate", params={"plate": " ع م ر  ٣٢١ "})).json()
    assert look["exists"] is True and look["subscriber"]["full_name"] == "عمر أيمن"
    look = (await async_client.get("/api/v1/subscriptions/lookup/plate", params={"plate": "س س 1"})).json()
    assert look["exists"] is False


@pytest.mark.asyncio
async def test_onboard_custom_price_and_future_start_reserves_card(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    plan = await _base(db_session, admin.id)
    start = TODAY + timedelta(days=5)
    r = await async_client.post("/api/v1/subscriptions/onboard", json=_payload(
        None, amount_paid_egp=999.5, start_date=start.isoformat(), end_date=(start + timedelta(days=30)).isoformat()))
    assert r.status_code == 201, r.text
    assert r.json()["data"]["status"] == "PENDING"
    s = await db_session.get(Subscription, r.json()["data"]["subscription_id"])
    assert s.amount_paid_piastres == 99950

    # PENDING keeps the card AVAILABLE, but nobody else may take it.
    look = (await async_client.get("/api/v1/subscriptions/lookup/card", params={"code": "S-100"})).json()
    assert look["ok"] is False and look["state"] == "taken"
    r2 = await async_client.post("/api/v1/subscriptions/onboard",
                                 json=_payload(plan.id, plate_number="ب ب 2", full_name="ب"))
    assert r2.status_code == 409 and r2.json()["field"] == "card"


@pytest.mark.asyncio
async def test_onboard_rejects_blank_fields(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    plan = await _base(db_session, admin.id)
    for override in ({"full_name": "   "}, {"plate_number": ""}, {"card_code": " "}, {"amount_paid_egp": -1}):
        r = await async_client.post("/api/v1/subscriptions/onboard", json=_payload(plan.id, **override))
        assert r.status_code == 422, override
    assert await _count(db_session, Subscriber) == 0


@pytest.mark.asyncio
async def test_card_lookup_states(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    plan = await _base(db_session, admin.id)
    await async_client.post("/api/v1/subscriptions/onboard", json=_payload(plan.id))

    async def state(code):
        return (await async_client.get("/api/v1/subscriptions/lookup/card", params={"code": code})).json()

    assert (await state("S-101"))["state"] == "available"
    assert (await state(" S-101 "))["ok"] is True
    assert (await state("NOPE"))["state"] == "not_found"
    taken = await state("S-100")
    assert taken["state"] == "taken" and "عمر أيمن" in taken["message"] and taken["subscriber_id"]
    assert (await state("S-IN"))["state"] == "inside"
    assert (await state("S-LOST"))["state"] == "lost"
    assert (await state("GYM-1"))["state"] == "club"
    assert (await state(""))["state"] == "empty"


@pytest.mark.asyncio
async def test_operator_cannot_onboard(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    plan = await _base(db_session, admin.id)
    op = User(username="op_x", full_name="op", role=UserRole.OPERATOR, gate_number=1, is_active=True,
              hashed_password=auth_service.hash_password("x" * 10))
    db_session.add(op)
    await db_session.commit()
    async_client.cookies.set("pgms_token", auth_service.create_access_token(op.id, op.role.value))
    r = await async_client.post("/api/v1/subscriptions/onboard", json=_payload(plan.id))
    assert r.status_code in (401, 403)
    r = await async_client.get("/api/v1/subscriptions/lookup/card", params={"code": "S-100"})
    assert r.status_code in (401, 403)
    assert await _count(db_session, Subscriber) == 0


@pytest.mark.asyncio
async def test_new_page_renders_single_form(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    await _base(db_session, admin.id)
    html = (await async_client.get("/ui/admin/subscribers/new")).text
    assert 'data-mode="new"' in html and f'data-today="{TODAY.isoformat()}"' in html
    assert 'id="f-name"' in html and 'id="f-plate"' in html and 'id="f-card"' in html
    assert 'id="f-months"' in html and 'id="f-start"' in html and 'name="plan"' not in html   # no package tiles
    assert '<option value="S-100">' in html and '<option value="GYM-1">' not in html   # no gym cards
    assert "subscription_form.js" in html


@pytest.mark.asyncio
async def test_existing_subscriber_page_prefills_and_redirects(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    plan = await _base(db_session, admin.id)
    sub = Subscriber(full_name="قديم", plate_number="ق د 9")
    db_session.add(sub)
    await db_session.flush()
    card = (await db_session.execute(select(ParkingCard).where(ParkingCard.card_code == "S-101"))).scalar_one()
    old = Subscription(subscriber_id=sub.id, plan_id=plan.id, card_id=card.id, plate_number=sub.plate_number,
                       status=SubscriptionStatus.EXPIRED, start_date=TODAY - timedelta(days=60),
                       end_date=TODAY - timedelta(days=30), amount_paid_piastres=120000, plan_price_snapshot=150000)
    db_session.add(old)
    await db_session.commit()

    html = (await async_client.get(f"/ui/admin/subscribers/{sub.id}/subscribe")).text
    assert 'data-mode="existing"' in html and 'value="S-101"' in html and "اشتراك جديد لـ قديم" in html

    # existing-mode submit goes through the regular create API
    r = await async_client.post("/api/v1/subscriptions/", json={
        "subscriber_id": sub.id, "plan_id": plan.id, "card_code": "S-101",
        "start_date": TODAY.isoformat(), "end_date": (TODAY - timedelta(days=2)).isoformat(), "amount_paid_egp": 10})
    assert r.status_code == 422
    r = await async_client.post("/api/v1/subscriptions/", json={
        "subscriber_id": sub.id, "plan_id": plan.id, "card_code": "S-101",
        "start_date": TODAY.isoformat(), "end_date": (TODAY + timedelta(days=10)).isoformat(), "amount_paid_egp": 10})
    assert r.status_code == 201, r.text

    # now that a subscription is running, "subscribe" sends you to renew
    r = await async_client.get(f"/ui/admin/subscribers/{sub.id}/subscribe", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith(f"/subscribers/{sub.id}/renew")

    html = (await async_client.get(f"/ui/admin/subscribers/{sub.id}?created=1")).text
    assert "تم تسجيل الاشتراك وتفعيل الكارت بنجاح" in html


@pytest.mark.asyncio
async def test_save_subscriber_only_keeps_company(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    await setup_admin(db_session, auth_service, async_client)
    r = await async_client.post("/api/v1/subscriptions/subscribers", json={
        "full_name": "عميل", "plate_number": "ل ل 5", "company_name": "شركة"})
    assert r.status_code == 201
    sub = await db_session.get(Subscriber, r.json()["data"]["id"])
    assert sub.company_name == "شركة"
    dup = await async_client.post("/api/v1/subscriptions/subscribers", json={"full_name": "x", "plate_number": "لل٥"})
    assert dup.status_code == 409 and "عميل" in dup.json()["detail"]


@pytest.mark.asyncio
async def test_onboard_without_package_uses_typed_price_and_dates(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    """The form has no package tiles: it sends plan_id=None, the typed price and the month-end date."""
    admin = await setup_admin(db_session, auth_service, async_client)
    await _base(db_session, admin.id)
    end = TODAY.replace(day=28) + timedelta(days=4)
    end = end - timedelta(days=end.day)                     # last day of this month
    r = await async_client.post("/api/v1/subscriptions/onboard",
                                json=_payload(None, end_date=end.isoformat(), amount_paid_egp=1750))
    assert r.status_code == 201, r.text
    s = (await db_session.execute(select(Subscription))).scalar_one()
    assert s.end_date == end and s.amount_paid_piastres == 175000 and s.plan_price_snapshot == 175000

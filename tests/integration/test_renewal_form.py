"""Renewal on the shared subscription form: page modes, and the server rules
that keep renewals from overlapping or sharing a card."""
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.audit_log import AuditLog
from models.parking_card import CardStatus, ParkingCard
from models.parking_session import ParkingSession
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from models.subscription_plan import SubscriptionPlan
from services.auth_service import AuthService
from tests.integration.test_ui_subscriptions import setup_admin
from utils.time import cairo_now

TODAY = cairo_now().date()
A, E, P, C = (SubscriptionStatus.ACTIVE, SubscriptionStatus.EXPIRED,
              SubscriptionStatus.PENDING, SubscriptionStatus.CANCELLED)


class World:
    pass


async def _world(db: AsyncSession, admin_id: int) -> World:
    w = World()
    w.plan = SubscriptionPlan(label="شهري", duration_days=30, price_piastres=150000, is_active=True, created_by=admin_id)
    w.old_plan = SubscriptionPlan(label="قديمة", duration_days=30, price_piastres=100000, is_active=False, created_by=admin_id)
    db.add_all([w.plan, w.old_plan])
    w.cards = {}
    for code, st in (("R-1", CardStatus.IN_USE), ("R-2", CardStatus.AVAILABLE), ("R-3", CardStatus.AVAILABLE),
                     ("R-LOST", CardStatus.LOST), ("R-OTHER", CardStatus.IN_USE)):
        c = ParkingCard(card_code=code, status=st)
        db.add(c)
        w.cards[code] = c
    w.sub = Subscriber(full_name="سامي", plate_number="س م 1")
    w.other = Subscriber(full_name="منى", plate_number="م ن 2")
    db.add_all([w.sub, w.other])
    await db.flush()
    w.ids = {code: c.id for code, c in w.cards.items()}
    w.sub_id, w.plan_id, w.old_plan_id = w.sub.id, w.plan.id, w.old_plan.id
    db.add(Subscription(subscriber_id=w.other.id, plan_id=w.plan.id, card_id=w.cards["R-OTHER"].id,
                        plate_number="م ن 2", status=A, start_date=TODAY - timedelta(days=5),
                        end_date=TODAY + timedelta(days=20), amount_paid_piastres=1, plan_price_snapshot=1))
    await db.commit()
    return w


async def _sub(db, w, status, start_off, end_off, card="R-1", plan=None):
    s = Subscription(subscriber_id=w.sub_id, plan_id=(plan.id if plan else w.plan_id), card_id=w.ids[card],
                     plate_number="س م 1", status=status, start_date=TODAY + timedelta(days=start_off),
                     end_date=TODAY + timedelta(days=end_off), amount_paid_piastres=150000, plan_price_snapshot=150000)
    db.add(s)
    await db.commit()
    return s


async def _renew(client, sub_id, **body):
    body.setdefault("amount_paid_egp", 1500)
    return await client.post(f"/api/v1/subscriptions/{sub_id}/renew", json=body)


# ------------------------------------------------------------------ API rules

@pytest.mark.asyncio
async def test_renew_active_continues_after_end_and_is_audited(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    s = await _sub(db_session, w, A, -20, 5)
    sid = s.id
    r = await _renew(async_client, sid)
    assert r.status_code == 201, r.text
    new = r.json()["data"]
    assert new["status"] == "PENDING" and new["start_date"] == (TODAY + timedelta(days=6)).isoformat()
    assert (await db_session.get(ParkingCard, w.ids["R-1"], populate_existing=True)).status == CardStatus.IN_USE
    actions = (await db_session.execute(select(AuditLog.action))).scalars().all()
    assert "SUBSCRIPTION_RENEWED" in actions            # audit row is now persisted

    # renewing the old one again would overlap the paid period
    again = await _renew(async_client, sid)
    assert again.status_code == 409 and "مجدد بالفعل" in again.json()["detail"]
    # renewing the latest (PENDING) one chains after it
    chain = await _renew(async_client, new["id"])
    assert chain.status_code == 201, chain.text
    assert chain.json()["data"]["start_date"] > new["end_date"]


@pytest.mark.asyncio
async def test_renew_expired_starts_today_and_can_change_card(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    s = await _sub(db_session, w, E, -60, -30)
    sid = s.id
    r = await _renew(async_client, sid, card_code="R-2", end_date=(TODAY + timedelta(days=10)).isoformat())
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["status"] == "ACTIVE" and data["start_date"] == TODAY.isoformat()
    assert data["card_id"] == w.ids["R-2"]
    assert (await db_session.get(ParkingCard, w.ids["R-2"], populate_existing=True)).status == CardStatus.IN_USE
    assert (await db_session.get(ParkingCard, w.ids["R-1"], populate_existing=True)).status == CardStatus.AVAILABLE  # old card freed


@pytest.mark.asyncio
async def test_old_card_not_freed_while_car_is_inside(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    s = await _sub(db_session, w, A, -29, 0)
    from models.shift import Shift
    from datetime import datetime
    shift = Shift(operator_id=admin.id, gate_number=1, started_at=datetime.utcnow(), opening_cash_egp=0)
    db_session.add(shift)
    await db_session.flush()
    db_session.add(ParkingSession(card_id=w.ids["R-1"], card_code="R-1", gate_number=1, shift_id=shift.id,
                                  operator_id=admin.id, entry_time=datetime.utcnow()))
    await db_session.commit()
    sid = s.id
    r = await _renew(async_client, sid, card_code="R-3", start_date=TODAY.isoformat(),
                     end_date=(TODAY + timedelta(days=30)).isoformat())
    assert r.status_code == 201, r.text
    assert (await db_session.get(ParkingCard, w.ids["R-1"], populate_existing=True)).status == CardStatus.IN_USE


@pytest.mark.asyncio
@pytest.mark.parametrize("body,status,field,text", [
    ({"card_code": "R-OTHER"}, 409, "card", "منى"),
    ({"card_code": "NOPE"}, 404, "card", "NOPE"),
    ({"plan_id": "OLD"}, 409, "plan", "متوقفة"),
    ({"plan_id": 9999}, 404, "plan", "غير موجودة"),
    ({"end_date": "PAST"}, 422, "period", "بعد"),
])
async def test_renew_rejections(body, status, field, text, async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    s = await _sub(db_session, w, E, -60, -30)
    body = dict(body)
    if body.get("plan_id") == "OLD":
        body["plan_id"] = w.old_plan_id
    if body.get("end_date") == "PAST":
        body["end_date"] = (TODAY - timedelta(days=3)).isoformat()
    sid = s.id
    r = await _renew(async_client, sid, **body)
    assert r.status_code == status, r.text
    assert r.json()["field"] == field and text in r.json()["detail"]
    assert len((await db_session.execute(select(Subscription).where(Subscription.subscriber_id == w.sub_id))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_renew_blocks_future_overlap_lost_card_and_cancelled(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    s = await _sub(db_session, w, A, -10, 10)
    sid = s.id
    r = await _renew(async_client, sid, start_date=(TODAY + timedelta(days=3)).isoformat(),
                     end_date=(TODAY + timedelta(days=40)).isoformat())
    assert r.status_code == 422 and r.json()["field"] == "period"

    s2 = await _sub(db_session, w, E, -90, -61, card="R-LOST")   # an older period: not the latest
    r = await _renew(async_client, s2.id)
    assert r.status_code == 409 and "أحدث" in r.json()["detail"]


@pytest.mark.asyncio
async def test_renew_lost_card_requires_new_card(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    s = await _sub(db_session, w, E, -60, -30, card="R-LOST")
    sid = s.id
    r = await _renew(async_client, sid)
    assert r.status_code == 409 and r.json()["field"] == "card" and "مفقود" in r.json()["detail"]
    sid = s.id
    r = await _renew(async_client, sid, card_code="R-2")
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_renew_cancelled_refused_and_custom_price(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    c = await _sub(db_session, w, C, -60, -30)
    r = await _renew(async_client, c.id)
    assert r.status_code == 409 and "ملغي" in r.json()["detail"]

    w2 = await _sub(db_session, w, E, -20, -1, card="R-2")
    r = await _renew(async_client, w2.id, use_custom_plan=True, amount_paid_egp=777.25)
    assert r.status_code == 201, r.text
    new = await db_session.get(Subscription, r.json()["data"]["id"], populate_existing=True)
    plan = await db_session.get(SubscriptionPlan, new.plan_id, populate_existing=True)
    assert "اشتراك مخصص" in plan.label and new.amount_paid_piastres == 77725 and new.plan_price_snapshot == 77725


@pytest.mark.asyncio
async def test_bulk_renew_skips_card_taken_by_someone_else(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    s = await _sub(db_session, w, E, -60, -30, card="R-OTHER")
    r = await async_client.post("/api/v1/subscriptions/bulk-renew", json={
        "subscription_ids": [s.id], "collected_by": admin.id, "start_mode": "auto"})
    assert r.status_code == 200, r.text
    assert r.json()["renewed_count"] == 0 and "منى" in " ".join(r.json()["errors"])


@pytest.mark.asyncio
async def test_create_subscription_audit_is_persisted(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    r = await async_client.post("/api/v1/subscriptions/", json={
        "subscriber_id": w.sub.id, "plan_id": w.plan.id, "card_code": "R-2",
        "start_date": TODAY.isoformat(), "end_date": (TODAY + timedelta(days=5)).isoformat(), "amount_paid_egp": 10})
    assert r.status_code == 201, r.text
    actions = (await db_session.execute(select(AuditLog.action))).scalars().all()
    assert "SUBSCRIPTION_CREATED" in actions


# ------------------------------------------------------------------ page

@pytest.mark.asyncio
async def test_renew_page_active(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    s = await _sub(db_session, w, A, -20, 5)
    html = (await async_client.get(f"/ui/admin/subscribers/{w.sub.id}/renew")).text
    assert 'data-mode="renew"' in html and f'data-subscription-id="{s.id}"' in html
    assert f'data-renew-start="{(TODAY + timedelta(days=6)).isoformat()}"' in html
    assert 'data-current-card="R-1"' in html and 'data-card-problem=""' in html
    assert "نفس الكارت" in html and "متبقٍ 5 يوم" in html and "تجديد اشتراك سامي" in html
    assert "subscription_form.js?v=10" in html


@pytest.mark.asyncio
async def test_renew_page_expired_card_taken_and_pending(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    await _sub(db_session, w, E, -60, -30, card="R-OTHER")
    html = (await async_client.get(f"/ui/admin/subscribers/{w.sub.id}/renew")).text
    assert f'data-renew-start="{TODAY.isoformat()}"' in html and "انتهى منذ 30 يوم" in html
    assert 'data-card-problem="1"' in html and "منى" in html     # must pick another card

    p = await _sub(db_session, w, P, 5, 35, card="R-2")
    html = (await async_client.get(f"/ui/admin/subscribers/{w.sub.id}/renew")).text
    assert f'data-subscription-id="{p.id}"' in html and "مدفوع مقدماً" in html
    assert f'data-renew-start="{(TODAY + timedelta(days=36)).isoformat()}"' in html


@pytest.mark.asyncio
async def test_renew_page_redirects_without_subscription(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)
    w = await _world(db_session, admin.id)
    r = await async_client.get(f"/ui/admin/subscribers/{w.sub.id}/renew", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/subscribe")
    await _sub(db_session, w, C, -60, -30)
    r = await async_client.get(f"/ui/admin/subscribers/{w.sub.id}/renew", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/subscribe")
    html = (await async_client.get(f"/ui/admin/subscribers/{w.sub.id}?created=renewed")).text
    assert "تم تجديد الاشتراك بنجاح" in html

"""The admin corrects a subscription or a subscriber."""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from models.audit_log import AuditLog
from models.parking_card import CardStatus, ParkingCard
from models.parking_session import ParkingSession
from models.settlement import SETTLEMENT_SUBSCRIPTIONS, MonthlySettlement
from models.shift import Shift
from models.subscriber import Subscriber
from models.subscription import Subscription
from models.user import User, UserRole
from tests.integration.test_renewal_form import A, C, E, P, TODAY, _sub, _world
from tests.integration.test_ui_subscriptions import setup_admin
from utils.subscription_price import monthly_price_piastres, period_months
from utils.time import cairo_now


def day(n):
    return (TODAY + timedelta(days=n)).isoformat()


async def _setup(db, auth, client):
    admin = await setup_admin(db, auth, client)
    return await _world(db, admin.id), admin.id


async def _edit(client, sub_id, **body):
    return await client.patch(f"/api/v1/subscriptions/{sub_id}", json=body)


async def _card(db, w, code):
    return (await db.get(ParkingCard, w.ids[code], populate_existing=True)).status


async def _get(db, sub_id):
    return await db.get(Subscription, sub_id, populate_existing=True)


@pytest.mark.asyncio
async def test_edit_details_and_audit(async_client, db_session, auth_service):
    w, admin_id = await _setup(db_session, auth_service, async_client)
    sid = (await _sub(db_session, w, A, -5, 10)).id
    r = await _edit(async_client, sid, amount_paid_egp=1200.5, collected_by=admin_id, notes=" خصم ", end_date=day(20))
    assert r.status_code == 200, r.text
    s = await _get(db_session, sid)
    assert (s.amount_paid_piastres, s.collected_by, s.notes, s.status) == (120050, admin_id, "خصم", A)
    assert s.end_date.isoformat() == day(20) and s.plan_id == w.plan_id
    logs = (await db_session.execute(select(AuditLog).where(AuditLog.action == "SUBSCRIPTION_UPDATED"))).scalars().all()
    assert len(logs) == 1 and "150000" in logs[0].payload_before and "120050" in logs[0].payload_after
    # Nothing changed: nothing logged.
    assert (await _edit(async_client, sid, amount_paid_egp=1200.5)).status_code == 200
    assert len((await db_session.execute(select(AuditLog))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_status_and_card_follow_the_dates(async_client, db_session, auth_service):
    w, _ = await _setup(db_session, auth_service, async_client)
    sid = (await _sub(db_session, w, P, 30, 60, card="R-2")).id
    for start, end, status, card in ((-1, 60, A, CardStatus.IN_USE), (3, 60, P, CardStatus.AVAILABLE),
                                     (0, 0, A, CardStatus.IN_USE), (-90, -60, E, CardStatus.AVAILABLE),
                                     (-90, 5, A, CardStatus.IN_USE)):
        r = await _edit(async_client, sid, start_date=day(start), end_date=day(end))
        assert r.status_code == 200, r.text
        s = await _get(db_session, sid)
        assert s.status == status and await _card(db_session, w, "R-2") == card
        assert (s.ended_at is not None) == (status == E)


@pytest.mark.asyncio
async def test_period_refusals(async_client, db_session, auth_service):
    w, _ = await _setup(db_session, auth_service, async_client)
    sid = (await _sub(db_session, w, A, -5, 5)).id
    nxt = (await _sub(db_session, w, P, 6, 30)).id
    old = (await _sub(db_session, w, E, -60, -30)).id
    assert (await _edit(async_client, sid, end_date=day(-6))).status_code == 422
    r = await _edit(async_client, sid, end_date=day(6))
    assert r.status_code == 422 and r.json()["field"] == "period"
    assert (await _edit(async_client, nxt, start_date=day(5))).status_code == 422
    assert (await _edit(async_client, old, end_date=day(0))).status_code == 422
    # History can be corrected without coming back to life.
    assert (await _edit(async_client, old, end_date=day(-1))).json()["data"]["status"] == "EXPIRED"
    assert (await _get(db_session, sid)).end_date.isoformat() == day(5)


@pytest.mark.asyncio
async def test_change_card(async_client, db_session, auth_service):
    w, _ = await _setup(db_session, auth_service, async_client)
    sid = (await _sub(db_session, w, A, -5, 5)).id
    nxt = (await _sub(db_session, w, P, 6, 30)).id
    for code, status in (("NOPE", 404), ("R-LOST", 409), ("R-OTHER", 409)):
        r = await _edit(async_client, sid, card_code=code)
        assert r.status_code == status and r.json()["field"] == "card", code
    assert (await _edit(async_client, sid, card_code="R-2")).status_code == 200
    assert await _card(db_session, w, "R-2") == CardStatus.IN_USE
    assert await _card(db_session, w, "R-1") == CardStatus.AVAILABLE
    # The paid next period moved to the new card with it.
    assert (await _get(db_session, nxt)).card_id == w.ids["R-2"]


@pytest.mark.asyncio
async def test_old_card_stays_in_use_while_the_car_is_inside(async_client, db_session, auth_service):
    w, admin_id = await _setup(db_session, auth_service, async_client)
    sid = (await _sub(db_session, w, A, -5, 5)).id
    shift = Shift(operator_id=admin_id, gate_number=1, started_at=datetime.utcnow(), opening_cash_egp=0)
    db_session.add(shift)
    await db_session.flush()
    db_session.add(ParkingSession(card_id=w.ids["R-1"], card_code="R-1", gate_number=1, shift_id=shift.id,
                                  operator_id=admin_id, entry_time=datetime.utcnow()))
    await db_session.commit()
    assert (await _edit(async_client, sid, card_code="R-2")).status_code == 200
    assert await _card(db_session, w, "R-1") == CardStatus.IN_USE


@pytest.mark.asyncio
async def test_expired_cannot_return_on_a_card_someone_else_has(async_client, db_session, auth_service):
    w, _ = await _setup(db_session, auth_service, async_client)
    sid = (await _sub(db_session, w, E, -60, -30, card="R-OTHER")).id
    assert (await _edit(async_client, sid, end_date=day(5))).status_code == 409
    r = await _edit(async_client, sid, end_date=day(5), card_code="R-2")
    assert r.status_code == 200 and r.json()["data"]["status"] == "ACTIVE"
    assert await _card(db_session, w, "R-OTHER") == CardStatus.IN_USE


@pytest.mark.asyncio
async def test_settled_money_is_locked_but_dates_are_not(async_client, db_session, auth_service):
    w, admin_id = await _setup(db_session, auth_service, async_client)
    sid = (await _sub(db_session, w, A, -5, 5)).id
    db_session.add(MonthlySettlement(
        kind=SETTLEMENT_SUBSCRIPTIONS, month=cairo_now().date().replace(day=1), system_total_piastres=150000,
        book_total_piastres=150000, difference_piastres=0, item_count=1, settled_by=admin_id,
        settled_at=datetime.utcnow(), covered_until=datetime.utcnow() + timedelta(minutes=1)))
    await db_session.commit()
    for body in ({"amount_paid_egp": 1}, {"collected_by": admin_id}):
        r = await _edit(async_client, sid, **body)
        assert r.status_code == 409 and "تسوية" in r.json()["detail"]
    assert (await _edit(async_client, sid, amount_paid_egp=1500, end_date=day(9))).status_code == 200
    page = (await async_client.get(f"/ui/admin/subscriptions/{sid}/edit")).text
    assert 'data-name="amount_paid_egp"' not in (await async_client.get(f"/ui/admin/subscribers/{w.sub_id}")).text
    assert 'data-settled="1"' in page and "تمت تسوية مبلغ هذا الاشتراك" in page


@pytest.mark.asyncio
async def test_other_refusals(async_client, db_session, auth_service):
    w, admin_id = await _setup(db_session, auth_service, async_client)
    sid = (await _sub(db_session, w, A, -5, 5)).id
    gone = (await _sub(db_session, w, C, -90, -60)).id
    assert (await _edit(async_client, gone, notes="x")).status_code == 409
    assert (await _edit(async_client, 9999, notes="x")).status_code == 404
    assert (await _edit(async_client, sid, plan_id=w.old_plan_id)).status_code == 409
    assert (await _edit(async_client, sid, collected_by=9999)).status_code == 422
    assert (await _edit(async_client, sid, amount_paid_egp=-1)).status_code == 422
    page = (await async_client.get(f"/ui/admin/subscribers/{w.sub_id}")).text
    assert f"/subscriptions/{sid}/edit" in page and f"/subscriptions/{gone}/edit" not in page
    # The values are edited in place, without a plan.
    for name in ("full_name", "company_name", "month_price", "months", "amount_paid_egp", "card_code", "start_date", "end_date", "collected_by"):
        assert f'data-name="{name}"' in page, name
    assert "plan_id" not in page
    form = (await async_client.get(f"/ui/admin/subscriptions/{sid}/edit")).text
    for bit in ('data-mode="edit"', 'data-current-card="R-1"', 'data-prefill-amount="1500"', 'data-settled=""',
                f'data-renew-start="{day(-5)}"', f'data-end="{day(5)}"', "حفظ التعديلات"):
        assert bit in form, bit
    assert "الباقة" not in form
    for bad in (gone, 9999):
        assert (await async_client.get(f"/ui/admin/subscriptions/{bad}/edit", follow_redirects=False)).status_code == 303

    clerk = User(username="clerk1", full_name="كاتب", hashed_password="x", role=UserRole.SUBSCRIPTIONS, is_active=True)
    db_session.add(clerk)
    await db_session.commit()
    async_client.cookies.set("pgms_token", auth_service.create_access_token(clerk.id, clerk.role.value))
    assert (await _edit(async_client, sid, notes="x")).status_code in (401, 403)
    page = await async_client.get(f"/ui/admin/subscribers/{w.sub_id}")
    assert page.status_code == 200 and f"/subscriptions/{sid}/edit" not in page.text


@pytest.mark.asyncio
async def test_edit_subscriber(async_client, db_session, auth_service):
    w, _ = await _setup(db_session, auth_service, async_client)
    sid = (await _sub(db_session, w, A, -5, 5)).id
    url = f"/api/v1/subscriptions/subscribers/{w.sub_id}"
    r = await async_client.patch(url, json={"full_name": "سامي فؤاد", "plate_number": "س م ٩", "company_name": "النور"})
    assert r.status_code == 200, r.text
    subscriber = await db_session.get(Subscriber, w.sub_id, populate_existing=True)
    assert (subscriber.full_name, subscriber.plate_number, subscriber.company_name) == ("سامي فؤاد", "س م 9", "النور")
    assert (await _get(db_session, sid)).plate_number == "س م 9"
    # Same car written without spaces belongs to someone else.
    assert (await async_client.patch(url, json={"plate_number": "من2"})).status_code == 409
    await db_session.rollback()  # only what was committed counts
    assert "SUBSCRIBER_UPDATED" in (await db_session.execute(select(AuditLog.action))).scalars().all()


@pytest.mark.asyncio
async def test_old_periods_can_be_entered(async_client, db_session, auth_service):
    w, _ = await _setup(db_session, auth_service, async_client)
    body = {"full_name": "قديم", "plate_number": "ق د 7", "card_code": "R-2", "amount_paid_egp": 100}
    r = await async_client.post("/api/v1/subscriptions/onboard", json={**body, "start_date": day(-90), "end_date": day(-40)})
    assert r.status_code == 201 and r.json()["data"]["status"] == "EXPIRED", r.text
    assert await _card(db_session, w, "R-2") == CardStatus.AVAILABLE  # over: the card stays free

    sid = (await _sub(db_session, w, E, -90, -60)).id
    url = f"/api/v1/subscriptions/{sid}/renew"
    r = await async_client.post(url, json={"amount_paid_egp": 5, "start_date": day(-60), "end_date": day(5)})
    assert r.status_code == 422  # overlaps the renewed period
    r = await async_client.post(url, json={"amount_paid_egp": 5, "start_date": day(-59), "end_date": day(5)})
    assert r.status_code == 201 and r.json()["data"]["status"] == "ACTIVE", r.text


@pytest.mark.parametrize("start,end,total,snapshot,months,price", [
    (date(2026, 12, 20), date(2027, 11, 30), 3000000, 3000000, 12, 250000),  # typed price x months
    (date(2027, 5, 1), date(2027, 12, 31), 1760000, 220000, 8, 220000),      # old system: the total
    (date(2026, 11, 25), date(2026, 12, 25), 150000, 150000, 1, 150000),
    (date(2026, 1, 1), date(2026, 3, 31), 700000, 240000, 3, 240000),        # discount: the listed price
    (date(2026, 1, 1), date(2026, 1, 31), 0, 220000, 1, 220000),
])
def test_monthly_price(start, end, total, snapshot, months, price):
    sub = Subscription(start_date=start, end_date=end, amount_paid_piastres=total, plan_price_snapshot=snapshot)
    assert (period_months(start, end), monthly_price_piastres(sub)) == (months, price)

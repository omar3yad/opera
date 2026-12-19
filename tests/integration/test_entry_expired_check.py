"""Entry gate: the "expired subscription" warning must not fire when the card
has a valid subscription today, even if older (expired) subscriptions on the
same card have bigger ids. The legacy import created exactly that order."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from models.parking_card import CardStatus, ParkingCard
from models.parking_session import ParkingSession
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from models.subscription_plan import SubscriptionPlan
from tests.integration.test_ui_operator_routes import open_operator_shift, setup_operator, setup_pricing_rule
from utils.time import cairo_now


async def _seed(db, op_id, subs):
    plan = SubscriptionPlan(label="اشتراك 3000", duration_days=30, price_piastres=300000, is_active=True, created_by=op_id)
    person = Subscriber(full_name="محمد شفيق عبدالحكيم", plate_number="ص د ع 2414")
    card = ParkingCard(card_code="3083", status=CardStatus.IN_USE)
    db.add_all([plan, person, card])
    await db.flush()
    today = cairo_now().date()
    for status, start_off, end_off in subs:   # inserted in this order -> ids ascending
        db.add(Subscription(
            subscriber_id=person.id, plan_id=plan.id, card_id=card.id, plate_number=person.plate_number,
            status=status, start_date=today + timedelta(days=start_off), end_date=today + timedelta(days=end_off),
            amount_paid_piastres=300000, plan_price_snapshot=300000,
        ))
    await db.commit()


async def _gate(db_session, auth_service, async_client):
    op = await setup_operator(db_session, auth_service, async_client)
    await setup_pricing_rule(db_session)
    await open_operator_shift(db_session, op.id)
    return op


@pytest.mark.asyncio
async def test_valid_subscription_with_small_id_is_not_expired(db_session, auth_service, async_client):
    op = await _gate(db_session, auth_service, async_client)
    E, A = SubscriptionStatus.EXPIRED, SubscriptionStatus.ACTIVE
    # valid one first (small id), then old history (bigger ids)
    await _seed(db_session, op.id, [(A, -13, 17), (E, -400, -370), (E, -45, -14)])

    data = (await async_client.post("/ui/operator/api/scan", json={"card_code": "3083"})).json()
    assert data["success"] is True, data
    assert not data.get("expired_subscription")
    assert data["is_subscribed"] is True

    db_session.expire_all()
    s = (await db_session.execute(select(ParkingSession))).scalar_one()
    assert s.session_type == "SUBSCRIBER"


@pytest.mark.asyncio
async def test_really_expired_card_still_warns(db_session, auth_service, async_client):
    op = await _gate(db_session, auth_service, async_client)
    E = SubscriptionStatus.EXPIRED
    # newest expiry has the smallest id: still detected by end date
    await _seed(db_session, op.id, [(E, -30, -1), (E, -400, -370)])

    data = (await async_client.post("/ui/operator/api/scan", json={"card_code": "3083"})).json()
    assert data["success"] is False and data["expired_subscription"] is True
    assert data["subscriber_name"] == "محمد شفيق عبدالحكيم"
    assert data["end_date"] and data["card_code"] == "3083"
    assert (await db_session.execute(select(ParkingSession))).first() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [SubscriptionStatus.EXPIRED, SubscriptionStatus.ACTIVE])
async def test_entry_form_and_api_refuse_ended_subscription(db_session, auth_service, async_client, status):
    op = await _gate(db_session, auth_service, async_client)
    await _seed(db_session, op.id, [(status, -36, -6)])   # past the grace days

    page = await async_client.post("/ui/operator/entry", data={"card_code": "3083", "force_regular": "1"})
    assert page.status_code == 200 and "اشتراك السيارة منتهي" in page.text
    assert "force_regular" not in page.text
    res = await async_client.post("/api/v1/sessions/", json={"card_code": "3083"})
    assert res.status_code == 409 and "Subscription expired" in res.text
    assert (await db_session.execute(select(ParkingSession))).first() is None


@pytest.mark.asyncio
async def test_renewal_that_starts_later_does_not_hide_the_expiry(db_session, auth_service, async_client):
    op = await _gate(db_session, auth_service, async_client)
    await _seed(db_session, op.id, [(SubscriptionStatus.EXPIRED, -30, -1), (SubscriptionStatus.PENDING, 2, 32)])
    data = (await async_client.post("/ui/operator/api/scan", json={"card_code": "3083"})).json()
    assert data["success"] is False and data["expired_subscription"] is True


@pytest.mark.asyncio
async def test_subscriber_already_inside_when_it_ends_still_leaves_free(db_session, auth_service, async_client):
    from sqlalchemy import update
    op = await _gate(db_session, auth_service, async_client)
    await _seed(db_session, op.id, [(SubscriptionStatus.ACTIVE, -30, 0)])
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "3083"})).json()["success"] is True
    await db_session.execute(update(Subscription).values(
        status=SubscriptionStatus.EXPIRED, end_date=cairo_now().date() - timedelta(days=6)))
    op.gate_number = 2
    await db_session.commit()
    out = (await async_client.post("/ui/operator/api/scan", json={"card_code": "3083"})).json()
    assert out["success"] is True and out["total_egp"] == "0", out

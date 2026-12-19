"""Five grace days after a subscription's last day: the customer still enters as a
subscriber, the entry gate says so, and the card stays theirs until the grace ends."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from models.parking_card import CardStatus, ParkingCard
from models.parking_session import ParkingSession
from models.subscription import Subscription, SubscriptionStatus
from repositories.subscription_repo import SubscriptionRepository
from tests.integration.test_entry_expired_check import _gate, _seed
from utils.grace import grace_left, renewal_start
from utils.time import cairo_now

A, E, P = SubscriptionStatus.ACTIVE, SubscriptionStatus.EXPIRED, SubscriptionStatus.PENDING


async def _scan(client, **extra):
    return (await client.post("/ui/operator/api/scan", json={"card_code": "3083", **extra})).json()


async def _sync(db):
    repo, today = SubscriptionRepository(db), cairo_now().date()
    await repo.bulk_expire_overdue(today)
    await repo.bulk_activate_pending(today)
    await db.commit()
    db.expire_all()
    subs = (await db.execute(select(Subscription).order_by(Subscription.id))).scalars().all()
    card = (await db.execute(select(ParkingCard))).scalar_one()
    return [s.status for s in subs], card.status


@pytest.mark.asyncio
@pytest.mark.parametrize("ended_days_ago,left", [(1, 4), (5, 0)])
async def test_grace_entry_is_free_and_shown(db_session, auth_service, async_client, ended_days_ago, left):
    op = await _gate(db_session, auth_service, async_client)
    await _seed(db_session, op.id, [(A, -31, -ended_days_ago)])
    assert await _sync(db_session) == ([A], CardStatus.IN_USE)

    data = await _scan(async_client)
    assert data["success"] is True and data["is_subscribed"] is True, data
    assert data["subscription"]["grace"]["days_left"] == left
    page = (await async_client.get(f"/ui/operator/entry/confirm/{data['session_id']}")).text
    assert "فترة سماح" in page


@pytest.mark.asyncio
async def test_no_grace_note_while_running(db_session, auth_service, async_client):
    op = await _gate(db_session, auth_service, async_client)
    await _seed(db_session, op.id, [(A, -20, 0)])
    data = await _scan(async_client)
    assert data["is_subscribed"] is True and "grace" not in data["subscription"]


@pytest.mark.asyncio
async def test_after_the_grace_entry_is_refused(db_session, auth_service, async_client):
    op = await _gate(db_session, auth_service, async_client)
    await _seed(db_session, op.id, [(A, -31, -6)])
    assert (await _scan(async_client))["expired_subscription"] is True
    assert await _sync(db_session) == ([E], CardStatus.AVAILABLE)
    assert (await _scan(async_client))["expired_subscription"] is True
    data = await _scan(async_client, force_regular=True)
    assert data["success"] is False and data["expired_subscription"] is True
    assert (await db_session.execute(select(ParkingSession))).first() is None


@pytest.mark.asyncio
async def test_paid_next_month_wins_over_the_grace(db_session, auth_service, async_client):
    op = await _gate(db_session, auth_service, async_client)
    await _seed(db_session, op.id, [(A, -31, -1), (P, 0, 30)])
    data = await _scan(async_client)
    assert data["is_subscribed"] is True and "grace" not in data["subscription"]
    assert await _sync(db_session) == ([E, A], CardStatus.IN_USE)


@pytest.mark.asyncio
async def test_card_is_freed_when_the_car_leaves_after_the_grace(db_session, auth_service, async_client):
    op = await _gate(db_session, auth_service, async_client)
    await _seed(db_session, op.id, [(A, -31, -5)])
    sid = (await _scan(async_client))["session_id"]
    sub = (await db_session.execute(select(Subscription))).scalar_one()
    sub.end_date -= timedelta(days=1)      # the next day: the grace is over
    await db_session.commit()
    assert await _sync(db_session) == ([E], CardStatus.IN_USE)   # the car is still inside

    res = (await async_client.post("/ui/operator/api/exit/confirm", json={"session_id": sid})).json()
    assert res["success"] is True, res
    db_session.expire_all()
    assert (await db_session.execute(select(ParkingCard))).scalar_one().status == CardStatus.AVAILABLE
    assert (await db_session.execute(select(ParkingSession))).scalar_one().amount_charged == 0


def test_dates():
    sub = SimpleNamespace(end_date=date(2026, 12, 31), status=A)
    assert [grace_left(sub, date(2026, 12, 31) + timedelta(days=n)) for n in range(7)] == [None, 4, 3, 2, 1, 0, None]
    assert renewal_start(sub, date(2026, 12, 20)) == date(2027, 1, 1)
    assert renewal_start(sub, date(2027, 1, 4)) == date(2027, 1, 1)    # in grace: the whole month
    assert renewal_start(sub, date(2027, 1, 6)) == date(2027, 1, 6)
    odd = SimpleNamespace(end_date=date(2026, 12, 29), status=A)
    assert renewal_start(odd, date(2027, 1, 2)) == date(2027, 1, 2)    # never a period already over

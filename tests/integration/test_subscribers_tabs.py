"""Subscribers page as the single place for subscriptions: status tabs filtered
in SQL (correct totals/pages), bulk renew from the list, and the old
"الاشتراكات" page moved to Reports."""
from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from models.parking_card import CardStatus, ParkingCard
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from models.subscription_plan import SubscriptionPlan
from repositories.subscriber_repo import SubscriberRepository
from services.auth_service import AuthService
from tests.integration.test_ui_subscriptions import setup_admin

TODAY = date.today()


async def _seed(db: AsyncSession, admin_id: int) -> dict:
    plan = SubscriptionPlan(label="شهري", duration_days=30, price_piastres=50000, is_active=True, created_by=admin_id)
    db.add(plan)
    await db.flush()

    made = {}

    async def person(key, subs):
        p = Subscriber(full_name=f"مشترك {key}", plate_number=f"PL-{key}", phone_number="0100")
        db.add(p)
        await db.flush()
        for i, (status, start_off, end_off) in enumerate(subs):
            card = ParkingCard(card_code=f"C-{key}-{i}", status=CardStatus.IN_USE)
            db.add(card)
            await db.flush()
            db.add(Subscription(
                subscriber_id=p.id, plan_id=plan.id, card_id=card.id, plate_number=p.plate_number,
                status=status, start_date=TODAY + timedelta(days=start_off), end_date=TODAY + timedelta(days=end_off),
                amount_paid_piastres=50000, plan_price_snapshot=50000,
            ))
        made[key] = p

    A, E, P, C = (SubscriptionStatus.ACTIVE, SubscriptionStatus.EXPIRED,
                  SubscriptionStatus.PENDING, SubscriptionStatus.CANCELLED)
    await person("active", [(A, -5, 25)])
    await person("expiring", [(A, -27, 3)])
    await person("renewed", [(A, -27, 3), (P, 4, 34)])          # already renewed: not "expiring"
    await person("expired", [(E, -60, -30)])
    await person("lapsed", [(A, -40, -2)])                       # ACTIVE but past end date
    await person("cancelled", [(E, -90, -60), (C, -50, -20)])
    await person("none", [])
    await db.commit()
    return made


@pytest.mark.asyncio
async def test_status_tabs_are_filtered_in_sql(db_session: AsyncSession, auth_service: AuthService, async_client: AsyncClient):
    admin = await setup_admin(db_session, auth_service, async_client)
    await _seed(db_session, admin.id)
    repo = SubscriberRepository(db_session)

    async def names(status):
        rows, total = await repo.get_filtered(status=status, today=TODAY, page=1, size=50)
        assert total == len(rows)
        return sorted(r.full_name.split()[-1] for r in rows)

    assert await names("active") == ["active", "expiring", "renewed"]
    assert await names("expiring") == ["expiring"]
    assert await names("expired") == ["expired", "lapsed"]
    assert await names("cancelled") == ["cancelled"]
    assert await names("no_subscription") == ["none"]

    counts = await repo.status_counts(today=TODAY)
    assert counts == {"all": 7, "active": 3, "expiring": 1, "expired": 2, "cancelled": 1, "no_subscription": 1}

    # pagination: totals reflect the filter, not the page
    rows, total = await repo.get_filtered(status="expired", today=TODAY, page=1, size=1)
    assert total == 2 and len(rows) == 1


@pytest.mark.asyncio
async def test_subscribers_page_tabs_and_actions(db_session: AsyncSession, auth_service: AuthService, async_client: AsyncClient):
    admin = await setup_admin(db_session, auth_service, async_client)
    await _seed(db_session, admin.id)

    res = await async_client.get("/ui/admin/subscribers?status=expiring")
    assert res.status_code == 200
    html = res.text
    assert "ينتهي خلال أسبوع" in html and 'aria-current="page"' in html
    assert "مشترك expiring" in html and "مشترك active" not in html
    assert 'class="sub-checkbox' in html            # bulk renew lives here now
    assert 'id="batchRenewModal"' in html
    assert "/renew" in html                         # per-row renew button

    res = await async_client.get("/ui/admin/subscribers?status=no_subscription")
    assert "/subscribe" in res.text and "+ اشتراك جديد" in res.text


@pytest.mark.asyncio
async def test_old_subscriptions_page_moved_to_reports(db_session: AsyncSession, auth_service: AuthService, async_client: AsyncClient):
    admin = await setup_admin(db_session, auth_service, async_client)
    await _seed(db_session, admin.id)

    res = await async_client.get("/ui/admin/subscriptions?status=ACTIVE&page=1", follow_redirects=False)
    assert res.status_code == 307
    assert res.headers["location"] == "/ui/admin/reports/subscriptions?status=ACTIVE&page=1"

    res = await async_client.get("/ui/admin/reports/subscriptions")
    assert res.status_code == 200
    assert "تقرير الاشتراكات" in res.text
    assert "sub-checkbox" not in res.text and "batchRenewModal" not in res.text


@pytest.mark.asyncio
async def test_sidebar_is_flat_and_clear(db_session: AsyncSession, auth_service: AuthService, async_client: AsyncClient):
    await setup_admin(db_session, auth_service, async_client)
    html = (await async_client.get("/ui/admin/subscribers")).text
    assert "المشتركين والاشتراكات" not in html
    assert 'href="/ui/admin/reports/subscriptions"' in html
    assert "أسعار الاشتراكات" in html and "أسعار الانتظار" in html
    assert 'href="/ui/admin/subscriptions"' not in html

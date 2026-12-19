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
    await person("lapsed", [(A, -40, -8)])                       # ACTIVE but past end date and grace
    await person("grace", [(A, -40, -2)])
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
    assert await names("grace") == ["grace"]
    assert await names("cancelled") == ["cancelled"]
    assert await names("no_subscription") == ["none"]

    counts = await repo.status_counts(today=TODAY)
    assert counts == {"all": 8, "active": 3, "expiring": 1, "grace": 1, "expired": 2, "cancelled": 1, "no_subscription": 1}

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


@pytest.mark.asyncio
async def test_subscribers_page_has_no_delete_and_shows_clear_states(db_session: AsyncSession, auth_service: AuthService, async_client: AsyncClient):
    admin = await setup_admin(db_session, auth_service, async_client)
    made = await _seed(db_session, admin.id)

    html = (await async_client.get("/ui/admin/subscribers")).text
    assert "deleteSubscriberBtn" not in html and "حذف" not in html
    assert "هيخلص" not in html
    # print + Excel keep the current filters
    res = await async_client.get("/ui/admin/subscribers?status=expired&search=PL")
    assert 'href="/ui/admin/subscribers/export.xlsx?search=PL&amp;status=expired"' in res.text
    assert 'href="/ui/admin/subscribers/print?search=PL&amp;status=expired"' in res.text
    # an ACTIVE subscription past its end date is shown as expired, not active
    assert "مشترك lapsed" in res.text and "ساري" not in res.text.split("<tbody")[1]

    detail = (await async_client.get(f"/ui/admin/subscribers/{made['active'].id}")).text
    assert "deleteSubscriberDetailBtn" not in detail and "deleteSubscriptionBtn" not in detail
    assert "حذف المشترك" not in detail


@pytest.mark.asyncio
async def test_subscription_ending_today_is_still_running(db_session: AsyncSession, auth_service: AuthService, async_client: AsyncClient):
    from services.subscriber_export_service import subscription_state

    class Cur:
        def __init__(self, status, end):
            self.status, self.end_date = status, end

    class Sub:
        def __init__(self, cur):
            self.active_subscription = cur

    A = SubscriptionStatus.ACTIVE
    assert subscription_state(Sub(Cur(A, TODAY)), TODAY) == ("expiring", 0)
    assert subscription_state(Sub(Cur(A, TODAY - timedelta(days=1))), TODAY) == ("grace", -1)
    assert subscription_state(Sub(Cur(A, TODAY - timedelta(days=6))), TODAY) == ("expired", -6)
    assert subscription_state(Sub(Cur(A, TODAY + timedelta(days=20))), TODAY) == ("active", 20)
    assert subscription_state(Sub(Cur(SubscriptionStatus.PENDING, TODAY + timedelta(days=40))), TODAY)[0] == "pending"
    assert subscription_state(Sub(None), TODAY) == ("none", None)


@pytest.mark.asyncio
async def test_subscribers_excel_and_print(db_session: AsyncSession, auth_service: AuthService, async_client: AsyncClient):
    import io

    import openpyxl

    admin = await setup_admin(db_session, auth_service, async_client)
    await _seed(db_session, admin.id)

    res = await async_client.get("/ui/admin/subscribers/export.xlsx?status=expired")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("application/vnd.openxmlformats")
    ws = openpyxl.load_workbook(io.BytesIO(res.content)).active
    names = [c.value for c in ws["B"] if c.value and str(c.value).startswith("مشترك ")]
    assert sorted(names) == ["مشترك expired", "مشترك lapsed"]
    assert any("الحالة: منتهي" in str(c.value) for c in ws["A"] if c.value)

    res = await async_client.get("/ui/admin/subscribers/print?status=no_subscription")
    assert res.status_code == 200
    assert "مشترك none" in res.text and "مشترك active" not in res.text
    assert 'href="/ui/admin/subscribers/export.xlsx?status=no_subscription"' in res.text
    assert "window.print()" in res.text

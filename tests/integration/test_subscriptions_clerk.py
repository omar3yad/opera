"""The subscriptions clerk (role SUBSCRIPTIONS): finds subscribers and renews them, nothing else."""
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from models.subscription import Subscription
from models.user import User, UserRole
from services.auth_service import AuthService
from tests.integration.test_renewal_form import A, _sub, _world


async def _setup(db: AsyncSession, auth: AuthService, client: AsyncClient):
    admin = User(username="boss", full_name="Boss", role=UserRole.ADMIN, is_active=True,
                 hashed_password=auth.hash_password("bosspass"))
    clerk = User(username="clerk", full_name="موظف الاشتراكات", role=UserRole.SUBSCRIPTIONS, is_active=True,
                 hashed_password=auth.hash_password("clerk123"))
    db.add_all([admin, clerk])
    await db.commit()
    w = await _world(db, admin.id)
    s = await _sub(db, w, A, -25, 3)
    client.cookies.set("pgms_token", auth.create_access_token(clerk.id, clerk.role.value))
    return admin.id, clerk.id, w, s.id


@pytest.mark.asyncio
async def test_clerk_can_find_and_renew(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin_id, clerk_id, w, sid = await _setup(db_session, auth_service, async_client)

    r = await async_client.get("/ui/admin/subscribers")
    assert r.status_code == 200
    html = r.text
    assert 'href="/ui/admin/subscribers/' in html
    for hidden in ("/ui/admin/dashboard", "/ui/admin/reports/revenue", "/ui/admin/operators",
                   "/ui/admin/subscribers/new", "deleteSubscriberBtn(this)", "selectAllSubs"):
        assert hidden not in html, hidden

    r = await async_client.get(f"/ui/admin/subscribers/{w.sub_id}")
    assert r.status_code == 200
    assert f"/ui/admin/subscribers/{w.sub_id}/renew" in r.text
    for hidden in ("deleteSubscriberDetailBtn(this)", "openCancelSubscriptionModal(this)",
                   'data-name="full_name"', 'data-name="card_code"', 'id="ie-save"', "deleteSubscriptionBtn(this)", f"/subscribers/{w.sub_id}/subscribe",
                   "آخر حركات الدخول والخروج"):
        assert hidden not in r.text, hidden

    r = await async_client.get(f"/ui/admin/subscribers/{w.sub_id}/renew")
    assert r.status_code == 200
    assert f'<option value="{clerk_id}"' in r.text and f'<option value="{admin_id}"' not in r.text

    # even if another collector is sent, the clerk is recorded as the one who took the money
    r = await async_client.post(f"/api/v1/subscriptions/{sid}/renew", json={"amount_paid_egp": 1500, "collected_by": admin_id})
    assert r.status_code == 201, r.text
    new = await db_session.get(Subscription, r.json()["data"]["id"], populate_existing=True)
    assert new.collected_by == clerk_id

    r = await async_client.get("/api/v1/subscriptions/lookup/card", params={"code": "R-2"})
    assert r.status_code == 200


@pytest.mark.asyncio
async def test_clerk_cannot_do_anything_else(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    _, _, w, sid = await _setup(db_session, auth_service, async_client)

    for url in ("/ui/admin/dashboard", "/ui/admin/subscribers/new", f"/ui/admin/subscribers/{w.sub_id}/subscribe",
                "/ui/admin/reports/revenue", "/ui/admin/operators", "/ui/admin/sessions", "/ui/admin/shifts",
                "/ui/admin/plans", "/ui/admin/cards", "/ui/admin/subscribers/import"):
        r = await async_client.get(url, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/ui/login"), (url, r.status_code)

    r = await async_client.get("/ui/operator/dashboard", follow_redirects=False)
    assert r.status_code != 200

    api = [
        ("patch", f"/api/v1/subscriptions/{sid}/cancel", {"reason": "x"}),
        ("delete", f"/api/v1/subscriptions/{sid}", None),
        ("delete", f"/api/v1/subscriptions/subscribers/{w.sub_id}", None),
        ("put", f"/api/v1/subscriptions/subscribers/{w.sub_id}", {"full_name": "x"}),
        ("post", "/api/v1/subscriptions/bulk-renew", {"subscription_ids": [sid], "collected_by": 1, "start_mode": "auto"}),
        ("post", "/api/v1/subscriptions/plans", {"label": "x", "duration_days": 30, "price_egp": 1}),
        ("get", "/api/v1/users/", None),
        ("get", "/api/v1/sessions/", None),
    ]
    for method, url, body in api:
        kw = {"json": body} if body is not None else {}
        r = await async_client.request(method.upper(), url, **kw)
        assert r.status_code in (401, 403, 405), (method, url, r.status_code)


@pytest.mark.asyncio
async def test_clerk_login_lands_on_subscribers(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    await _setup(db_session, auth_service, async_client)
    async_client.cookies.clear()
    r = await async_client.post("/ui/login", data={"username": "clerk", "password": "clerk123"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/ui/admin/subscribers"
    r = await async_client.get("/ui/login", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/ui/admin/subscribers"


@pytest.mark.asyncio
async def test_clerk_sees_what_they_collected_today(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    from datetime import datetime, timedelta
    from models.subscription import SubscriptionStatus
    admin_id, clerk_id, w, sid = await _setup(db_session, auth_service, async_client)

    r = await async_client.get("/ui/admin/subscribers")
    assert "الاشتراكات التي جددتها اليوم" in r.text

    assert (await async_client.post(f"/api/v1/subscriptions/{sid}/renew", json={"amount_paid_egp": 1350})).status_code == 201
    # not counted: collected by someone else, collected yesterday, cancelled
    base = dict(subscriber_id=w.other.id, plan_id=w.plan_id, card_id=w.ids["R-OTHER"], plate_number="م ن 2",
                start_date=datetime.utcnow().date(), end_date=datetime.utcnow().date() + timedelta(days=29),
                plan_price_snapshot=1, status=SubscriptionStatus.EXPIRED)
    db_session.add_all([
        Subscription(**base, amount_paid_piastres=77700, paid_at=datetime.utcnow(), collected_by=admin_id),
        Subscription(**base, amount_paid_piastres=88800, paid_at=datetime.utcnow() - timedelta(days=2), collected_by=clerk_id),
        Subscription(**{**base, "status": SubscriptionStatus.CANCELLED}, amount_paid_piastres=99900,
                     paid_at=datetime.utcnow(), collected_by=clerk_id),
    ])
    await db_session.commit()

    html = (await async_client.get("/ui/admin/subscribers")).text
    i = html.index("الاشتراكات التي جددتها اليوم")
    card = html[i:i + 1200]
    assert ">1</div>" in card and "1,350" in card
    for wrong in ("777", "888", "999", "2,127", "2,238", "2,349"):
        assert wrong not in card, wrong

    # the admin's page has no such card
    async_client.cookies.set("pgms_token", auth_service.create_access_token(admin_id, "admin"))
    assert "الاشتراكات التي جددتها اليوم" not in (await async_client.get("/ui/admin/subscribers")).text

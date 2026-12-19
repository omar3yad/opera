import pytest
from datetime import datetime, date, timedelta
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from models.user import User, UserRole
from models.parking_card import ParkingCard, CardStatus
from models.parking_session import ParkingSession, SessionStatus
from models.subscription_plan import SubscriptionPlan
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from services.auth_service import AuthService


async def setup_admin(db: AsyncSession, auth_service: AuthService, client: AsyncClient) -> User:
    admin = User(
        username="test_admin_ui",
        full_name="Admin UI Test",
        role=UserRole.ADMIN,
        is_active=True,
        hashed_password=auth_service.hash_password("adminpass123"),
    )
    db.add(admin)
    await db.commit()
    await db.refresh(admin)

    token = auth_service.create_access_token(admin.id, admin.role.value)
    client.cookies.set("pgms_token", token)
    return admin


@pytest.mark.asyncio
async def test_admin_dashboard_with_sub_stats(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)

    plan = SubscriptionPlan(
        label="Monthly VIP",
        duration_days=30,
        price_piastres=60000,
        is_active=True,
        created_by=admin.id,
    )
    db_session.add(plan)
    await db_session.flush()

    sub = Subscriber(
        full_name="Dashboard Test User",
        plate_number="س ص ع ١ ٢ ٣ ٤",
        phone_number="01011111111",
    )
    db_session.add(sub)
    await db_session.flush()

    card = ParkingCard(card_code="CARD-DASH-1", status=CardStatus.IN_USE)
    db_session.add(card)
    await db_session.flush()

    # Expiring subscription within 3 days
    subscription = Subscription(
        subscriber_id=sub.id,
        plan_id=plan.id,
        card_id=card.id,
        plate_number=sub.plate_number,
        status=SubscriptionStatus.ACTIVE,
        start_date=date.today() - timedelta(days=27),
        end_date=date.today() + timedelta(days=3),
        amount_paid_piastres=60000,
        plan_price_snapshot=60000,
    )
    db_session.add(subscription)
    await db_session.commit()

    response = await async_client.get("/ui/admin/dashboard")
    assert response.status_code == 200
    assert "لوحة التحكم" in response.text
    assert "اشتراكات تنتهي قريباً" in response.text


@pytest.mark.asyncio
async def test_admin_plans_page(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)

    plan = SubscriptionPlan(
        label="Standard Annual",
        duration_days=365,
        price_piastres=500000,
        is_active=True,
        created_by=admin.id,
    )
    db_session.add(plan)
    await db_session.commit()

    response = await async_client.get("/ui/admin/plans")
    assert response.status_code == 200
    assert "Standard Annual" in response.text
    assert "إنشاء خطة جديدة" in response.text


@pytest.mark.asyncio
async def test_admin_subscribers_list_and_filter(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)

    sub = Subscriber(
        full_name="Mahmoud Hassan",
        plate_number="ق ر ش ٩ ٨ ٧",
        phone_number="01234567890",
    )
    db_session.add(sub)
    await db_session.commit()

    response = await async_client.get("/ui/admin/subscribers")
    assert response.status_code == 200
    assert "Mahmoud Hassan" in response.text
    assert "ق ر ش ٩ ٨ ٧" in response.text


@pytest.mark.asyncio
async def test_admin_subscriber_new_page(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    await setup_admin(db_session, auth_service, async_client)

    response = await async_client.get("/ui/admin/subscribers/new")
    assert response.status_code == 200
    assert "مشترك جديد" in response.text
    assert "رقم اللوحة" in response.text


@pytest.mark.asyncio
async def test_admin_subscriber_detail_page(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)

    plan = SubscriptionPlan(
        label="Quarterly Business",
        duration_days=90,
        price_piastres=150000,
        is_active=True,
        created_by=admin.id,
    )
    db_session.add(plan)
    await db_session.flush()

    sub = Subscriber(
        full_name="Sara Ibrahim",
        plate_number="أ ب ج ١ ١ ١",
        phone_number="01122334455",
    )
    db_session.add(sub)
    await db_session.flush()

    card = ParkingCard(card_code="CARD-SARA-1", status=CardStatus.IN_USE)
    db_session.add(card)
    await db_session.flush()

    subscription = Subscription(
        subscriber_id=sub.id,
        plan_id=plan.id,
        card_id=card.id,
        plate_number=sub.plate_number,
        status=SubscriptionStatus.ACTIVE,
        start_date=date.today(),
        end_date=date.today() + timedelta(days=90),
        amount_paid_piastres=150000,
        plan_price_snapshot=150000,
    )
    db_session.add(subscription)
    await db_session.commit()

    response = await async_client.get(f"/ui/admin/subscribers/{sub.id}")
    assert response.status_code == 200
    assert "Sara Ibrahim" in response.text
    assert "Quarterly Business" in response.text
    assert "CARD-SARA-1" in response.text


@pytest.mark.asyncio
async def test_admin_subscriber_subscribe_page(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)

    sub = Subscriber(
        full_name="Tarek Zaki",
        plate_number="ط ر ق ٥ ٥ ٥",
    )
    card = ParkingCard(card_code="CARD-AVAIL-1", status=CardStatus.AVAILABLE)
    plan = SubscriptionPlan(
        label="Monthly Basic",
        duration_days=30,
        price_piastres=30000,
        is_active=True,
        created_by=admin.id,
    )
    db_session.add_all([sub, card, plan])
    await db_session.commit()

    response = await async_client.get(f"/ui/admin/subscribers/{sub.id}/subscribe")
    assert response.status_code == 200
    assert "اشتراك جديد لـ Tarek Zaki" in response.text
    assert "CARD-AVAIL-1" in response.text
    assert "Monthly Basic" not in response.text and 'id="f-months"' in response.text   # no package tiles


@pytest.mark.asyncio
async def test_admin_subscriber_renew_page(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)

    plan = SubscriptionPlan(
        label="Monthly Standard",
        duration_days=30,
        price_piastres=40000,
        is_active=True,
        created_by=admin.id,
    )
    db_session.add(plan)
    await db_session.flush()

    sub = Subscriber(
        full_name="Kareem Adel",
        plate_number="ك ر م ٧ ٧ ٧",
    )
    db_session.add(sub)
    await db_session.flush()

    card = ParkingCard(card_code="CARD-KRM-1", status=CardStatus.IN_USE)
    db_session.add(card)
    await db_session.flush()

    subscription = Subscription(
        subscriber_id=sub.id,
        plan_id=plan.id,
        card_id=card.id,
        plate_number=sub.plate_number,
        status=SubscriptionStatus.ACTIVE,
        start_date=date.today() - timedelta(days=28),
        end_date=date.today() + timedelta(days=2),
        amount_paid_piastres=40000,
        plan_price_snapshot=40000,
    )
    db_session.add(subscription)
    await db_session.commit()

    response = await async_client.get(f"/ui/admin/subscribers/{sub.id}/renew")
    assert response.status_code == 200
    assert "تجديد اشتراك Kareem Adel" in response.text and 'data-mode="renew"' in response.text
    assert "Kareem Adel" in response.text


@pytest.mark.asyncio
async def test_admin_subscriptions_log_page(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)

    plan = SubscriptionPlan(
        label="Log Plan",
        duration_days=30,
        price_piastres=45000,
        is_active=True,
        created_by=admin.id,
    )
    db_session.add(plan)
    await db_session.flush()

    sub = Subscriber(
        full_name="Log Subscriber",
        plate_number="ل و ج ١ ٢ ٣",
    )
    db_session.add(sub)
    await db_session.flush()

    card = ParkingCard(card_code="CARD-LOG-1", status=CardStatus.IN_USE)
    db_session.add(card)
    await db_session.flush()

    subscription = Subscription(
        subscriber_id=sub.id,
        plan_id=plan.id,
        card_id=card.id,
        plate_number=sub.plate_number,
        status=SubscriptionStatus.ACTIVE,
        start_date=date.today(),
        end_date=date.today() + timedelta(days=30),
        amount_paid_piastres=45000,
        plan_price_snapshot=45000,
    )
    db_session.add(subscription)
    await db_session.commit()

    response = await async_client.get("/ui/admin/reports/subscriptions")
    assert response.status_code == 200
    assert "Log Subscriber" in response.text
    assert "Log Plan" in response.text


@pytest.mark.asyncio
async def test_admin_subscribers_and_subscriptions_empty_query_params(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    await setup_admin(db_session, auth_service, async_client)

    # Empty query params should not cause 422 Unprocessable Entity
    resp1 = await async_client.get("/ui/admin/subscribers?page=1&size=20&search=&status=&plan_id=&expiring_days=&card_code=")
    assert resp1.status_code == 200

    resp2 = await async_client.get("/ui/admin/reports/subscriptions?page=1&size=20&status=&plan_id=&card_code=")
    assert resp2.status_code == 200

    resp3 = await async_client.get("/api/v1/subscriptions/subscribers?page=1&size=20&search=&status=&plan_id=&expiring_days=")
    assert resp3.status_code == 200

    resp4 = await async_client.get("/api/v1/subscriptions/?page=1&size=20&status=&plan_id=&card_code=")
    assert resp4.status_code == 200


@pytest.mark.asyncio
async def test_card_code_filter_and_display_in_tables(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin = await setup_admin(db_session, auth_service, async_client)

    plan = SubscriptionPlan(
        label="Test VIP Plan",
        duration_days=30,
        price_piastres=50000,
        is_active=True,
        created_by=admin.id,
    )
    db_session.add(plan)
    await db_session.flush()

    sub1 = Subscriber(full_name="User Alpha", plate_number="أ ب ج ١ ١ ١", phone_number="01011111111")
    sub2 = Subscriber(full_name="User Beta", plate_number="د هـ و ٢ ٢ ٢", phone_number="01022222222")
    db_session.add_all([sub1, sub2])
    await db_session.flush()

    card1 = ParkingCard(card_code="CARD-SPECIAL-777", status=CardStatus.IN_USE)
    card2 = ParkingCard(card_code="CARD-OTHER-888", status=CardStatus.IN_USE)
    db_session.add_all([card1, card2])
    await db_session.flush()

    s1 = Subscription(
        subscriber_id=sub1.id,
        plan_id=plan.id,
        card_id=card1.id,
        plate_number=sub1.plate_number,
        status=SubscriptionStatus.ACTIVE,
        start_date=date.today(),
        end_date=date.today() + timedelta(days=30),
        amount_paid_piastres=50000,
        plan_price_snapshot=50000,
    )
    s2 = Subscription(
        subscriber_id=sub2.id,
        plan_id=plan.id,
        card_id=card2.id,
        plate_number=sub2.plate_number,
        status=SubscriptionStatus.ACTIVE,
        start_date=date.today(),
        end_date=date.today() + timedelta(days=30),
        amount_paid_piastres=50000,
        plan_price_snapshot=50000,
    )
    db_session.add_all([s1, s2])
    await db_session.commit()

    # 1. Test /ui/admin/reports/subscriptions (moved from /ui/admin/subscriptions)
    # Displays card code
    resp_subs = await async_client.get("/ui/admin/reports/subscriptions")
    assert resp_subs.status_code == 200
    assert "CARD-SPECIAL-777" in resp_subs.text
    assert "CARD-OTHER-888" in resp_subs.text
    assert "كود الكارت" in resp_subs.text

    # Filter subscriptions by card_code
    resp_subs_filtered = await async_client.get("/ui/admin/reports/subscriptions?card_code=SPECIAL-777")
    assert resp_subs_filtered.status_code == 200
    assert "User Alpha" in resp_subs_filtered.text
    assert "CARD-SPECIAL-777" in resp_subs_filtered.text
    assert "User Beta" not in resp_subs_filtered.text

    # 2. Test /ui/admin/subscribers
    # Displays card code
    resp_users = await async_client.get("/ui/admin/subscribers")
    assert resp_users.status_code == 200
    assert "CARD-SPECIAL-777" in resp_users.text
    assert "CARD-OTHER-888" in resp_users.text
    assert "كود الكارت" in resp_users.text

    # Filter subscribers by card_code
    resp_users_filtered = await async_client.get("/ui/admin/subscribers?card_code=SPECIAL-777")
    assert resp_users_filtered.status_code == 200
    assert "User Alpha" in resp_users_filtered.text
    assert "CARD-SPECIAL-777" in resp_users_filtered.text
    assert "User Beta" not in resp_users_filtered.text


@pytest.mark.asyncio
async def test_subscriptions_report_sort_paid_column_and_inactive_filters(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    admin = await setup_admin(db_session, auth_service, async_client)
    old_plan = SubscriptionPlan(label="Closed Plan", duration_days=30, price_piastres=10000,
                                is_active=False, created_by=admin.id)
    left = User(username="left_clerk", full_name="Left Clerk", role=UserRole.OPERATOR, gate_number=1,
                is_active=False, hashed_password="x")
    db_session.add_all([old_plan, left])
    await db_session.flush()

    today = date.today()
    for name, start in (("Early Sub", today - timedelta(days=20)), ("Late Sub", today)):
        s = Subscriber(full_name=name, plate_number=f"ا ب {len(name)}{start.day}")
        card = ParkingCard(card_code=f"CARD-{name}", status=CardStatus.IN_USE)
        db_session.add_all([s, card])
        await db_session.flush()
        db_session.add(Subscription(
            subscriber_id=s.id, plan_id=old_plan.id, card_id=card.id, plate_number=s.plate_number,
            status=SubscriptionStatus.ACTIVE, start_date=start, end_date=start + timedelta(days=30),
            amount_paid_piastres=10000, plan_price_snapshot=10000, collected_by=left.id,
            paid_at=datetime(2026, 3, 5, 10, 0),
        ))
    await db_session.commit()

    asc = (await async_client.get("/ui/admin/reports/subscriptions?sort=start_asc")).text
    assert asc.index("Early Sub") < asc.index("Late Sub")
    desc = (await async_client.get("/ui/admin/reports/subscriptions?sort=start_desc")).text
    assert desc.index("Late Sub") < desc.index("Early Sub")

    # Payment-day column, no delete button, closed plan + inactive clerk still filterable.
    assert "تاريخ الدفع" in asc and "2026-03-05" in asc
    assert "deleteSubscriptionBtn" not in asc
    assert "Closed Plan (موقوفة)" in asc
    assert "Left Clerk (موقوف)" in asc


async def _seed_report(db: AsyncSession, admin: User):
    """Three subscriptions: two new (A, B) and one renewal of A."""
    plan_a = SubscriptionPlan(label="Plan A", duration_days=30, price_piastres=240000, is_active=True, created_by=admin.id)
    plan_b = SubscriptionPlan(label="Plan B", duration_days=30, price_piastres=370000, is_active=True, created_by=admin.id)
    db.add_all([plan_a, plan_b])
    await db.flush()
    today = date.today()
    ahmed = Subscriber(full_name="Ahmed Report", plate_number="د ق 3264", phone_number="01001234567")
    mona = Subscriber(full_name="Mona Report", plate_number="س ع 8344", phone_number="01119998887")
    c1, c2, c3 = (ParkingCard(card_code=f"RC-{i}", status=CardStatus.IN_USE) for i in (1, 2, 3))
    db.add_all([ahmed, mona, c1, c2, c3])
    await db.flush()
    first = Subscription(subscriber_id=ahmed.id, plan_id=plan_a.id, card_id=c1.id, plate_number=ahmed.plate_number,
                         status=SubscriptionStatus.EXPIRED, start_date=today - timedelta(days=40),
                         end_date=today - timedelta(days=10), amount_paid_piastres=240000, plan_price_snapshot=240000)
    db.add(first)
    await db.flush()
    db.add_all([
        Subscription(subscriber_id=ahmed.id, plan_id=plan_a.id, card_id=c2.id, plate_number=ahmed.plate_number,
                     status=SubscriptionStatus.ACTIVE, start_date=today - timedelta(days=10),
                     end_date=today + timedelta(days=20), amount_paid_piastres=240000, plan_price_snapshot=240000,
                     previous_subscription_id=first.id, renewal_count=1),
        Subscription(subscriber_id=mona.id, plan_id=plan_b.id, card_id=c3.id, plate_number=mona.plate_number,
                     status=SubscriptionStatus.ACTIVE, start_date=today, end_date=today + timedelta(days=30),
                     amount_paid_piastres=370000, plan_price_snapshot=370000),
    ])
    await db.commit()
    return plan_a, plan_b


@pytest.mark.asyncio
async def test_subscriptions_report_search_kind_summary(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    admin = await setup_admin(db_session, auth_service, async_client)
    plan_a, plan_b = await _seed_report(db_session, admin)
    url = "/ui/admin/reports/subscriptions"

    # Search: name, plate typed without spaces in Arabic-Indic digits, phone, card code.
    for q in ("mona", "سع٨٣٤٤", "0111999", "RC-3"):
        html = (await async_client.get(url, params={"q": q})).text
        assert "Mona Report" in html and "Ahmed Report" not in html, q
    # Old ?card_code= links still work.
    html = (await async_client.get(url, params={"card_code": "RC-3"})).text
    assert "Mona Report" in html and "Ahmed Report" not in html

    # Kind filter.
    html = (await async_client.get(url, params={"kind": "renewal"})).text
    assert "Ahmed Report" in html and "Mona Report" not in html

    # Summary over all rows: 2 new (2,400 + 3,700), 1 renewal (2,400), per plan.
    html = (await async_client.get(url)).text
    assert "6,100 ج.م" in html and "2,400 ج.م" in html
    assert "Plan A" in html and "4,800 ج.م" in html and "3,700 ج.م" in html

    # Western digits everywhere (no Arabic-Indic counters).
    report_area = html.split('id="pageSizeSelect"')[0]
    assert not any(d in report_area.split("تقرير الاشتراكات</h1>")[1] for d in "٠١٢٣٤٥٦٧٨٩")
    assert "صفحة <strong class=\"text-white font-mono\">1</strong>" in html

    # Status filter has no English labels.
    assert "(ACTIVE)" not in html


@pytest.mark.asyncio
async def test_subscriptions_report_sorts_pages_and_links_keep_filters(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    admin = await setup_admin(db_session, auth_service, async_client)
    await _seed_report(db_session, admin)
    url = "/ui/admin/reports/subscriptions"

    html = (await async_client.get(url, params={"sort": "amount_desc"})).text
    assert html.index("Mona Report") < html.index("Ahmed Report")
    html = (await async_client.get(url, params={"sort": "end_asc"})).text
    body = html.split("<tbody")[1]
    assert body.index("Ahmed Report") < body.index("Mona Report")
    # Unknown sort is ignored, not an error.
    assert (await async_client.get(url, params={"sort": "drop_table"})).status_code == 200

    # Page past the end shows the last page; links keep every filter and the sort.
    html = (await async_client.get(url, params={"size": 1, "page": 99, "kind": "new", "sort": "start_asc", "date_from": ""})).text
    assert "صفحة <strong class=\"text-white font-mono\">2</strong>" in html
    assert "page=1" not in html  # first page link drops page=1
    assert "kind=new" in html and "sort=start_asc" in html and "size=1" in html
    assert 'data-url="/ui/admin/reports/subscriptions?kind=new&amp;date_from=&amp;sort=start_asc&amp;size=1&amp;page=PAGE_N"' in html
    # Excel link carries filters and sort, not the page.
    assert "/ui/admin/reports/subscriptions/export.xlsx?kind=new&amp;sort=start_asc" in html

    # Subscriber name is a real link (Ctrl+Click / new tab work).
    assert 'href="/ui/admin/subscribers/' in html


@pytest.mark.asyncio
async def test_subscriptions_report_defaults_to_2026_until_today(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    from utils.time import cairo_now
    await setup_admin(db_session, auth_service, async_client)
    url = "/ui/admin/reports/subscriptions"
    today = cairo_now().date().isoformat()

    # Opened plainly: payment days from 1 Jan 2026 to today.
    html = (await async_client.get(url)).text
    assert 'name="date_from" value="2026-01-01"' in html
    assert f'name="date_to" value="{today}"' in html

    # "All days" (empty date_from) is respected, and its links stay "all days".
    html = (await async_client.get(url, params={"date_from": ""})).text
    assert 'name="date_from" value=""' in html
    assert 'name="date_to" value=""' in html

    # Dates in the link win over the default.
    html = (await async_client.get(url, params={"date_from": "2026-03-01", "date_to": "2026-03-31"})).text
    assert 'name="date_from" value="2026-03-01"' in html


@pytest.mark.asyncio
async def test_subscriptions_report_excel(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    import io, os, openpyxl
    admin = await setup_admin(db_session, auth_service, async_client)
    await _seed_report(db_session, admin)
    url = "/ui/admin/reports/subscriptions/export.xlsx"

    resp = await async_client.get(url, params={"sort": "amount_desc"})
    assert resp.status_code == 200
    assert "spreadsheetml" in resp.headers["content-type"]
    if os.environ.get("SAVE_XLSX"):
        open(os.environ["SAVE_XLSX"], "wb").write(resp.content)
    wb = openpyxl.load_workbook(io.BytesIO(resp.content))
    ws = wb["الاشتراكات"]
    assert ws.sheet_view.rightToLeft
    cells = [[c.value for c in row] for row in ws.iter_rows()]
    header = next(i for i, r in enumerate(cells) if r[0] == "م")
    data = cells[header + 1: header + 3]
    # One row per subscriber (latest renewal), page order (amount high to low).
    assert [r[1] for r in data] == ["Mona Report", "Ahmed Report"]
    assert data[0][6] == "جديد" and data[0][12] == 3700 and data[0][13] == 1 and data[0][14] == 3700
    # Ahmed paid twice: the row is his renewal, with both payments counted.
    assert data[1][6] == "تجديد" and data[1][12] == 2400 and data[1][13] == 2 and data[1][14] == 4800
    total = cells[header + 3]
    assert total[0].startswith("الإجمالي (2 مشترك") and total[13] == 3 and total[14] == 8500
    assert "الترتيب: المبلغ (تنازلي)" in str(cells[2][0])
    plans = [[c.value for c in row] for row in wb["حسب الباقة"].iter_rows()]
    assert any(r[1] == "Plan A" and r[2] == 2 and r[3] == 4800 for r in plans)

    # Filters apply, like the page.
    resp = await async_client.get(url, params={"kind": "renewal"})
    ws = openpyxl.load_workbook(io.BytesIO(resp.content))["الاشتراكات"]
    names = [r[1].value for r in ws.iter_rows() if isinstance(r[0].value, int)]
    assert names == ["Ahmed Report"]

    # The report page links to it with the page's filters.
    html = (await async_client.get("/ui/admin/reports/subscriptions", params={"kind": "new", "date_from": ""})).text
    assert "/ui/admin/reports/subscriptions/export.xlsx?kind=new" in html


@pytest.mark.asyncio
async def test_subscriptions_csv_uses_report_filters(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    admin = await setup_admin(db_session, auth_service, async_client)
    await _seed_report(db_session, admin)
    resp = await async_client.get("/api/v1/subscriptions/export/csv", params={"q": "ahmed", "kind": "renewal"})
    assert resp.status_code == 200
    assert "Ahmed Report" in resp.text and "Mona Report" not in resp.text
    assert resp.text.count("Ahmed Report") == 1


@pytest.mark.asyncio
async def test_subscribers_select_all_across_pages(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    """"Select all" returns every renewable subscription matching the filters, not just one page."""
    admin = await setup_admin(db_session, auth_service, async_client)
    plan = SubscriptionPlan(label="Bulk Plan", duration_days=30, price_piastres=240000, is_active=True, created_by=admin.id)
    db_session.add(plan)
    await db_session.flush()
    for i in range(5):
        s = Subscriber(full_name=f"Bulk {i}", plate_number=f"ب ل ك {i}")
        db_session.add(s)
        card = ParkingCard(card_code=f"BULK-{i}", status=CardStatus.IN_USE)
        db_session.add(card)
        await db_session.flush()
        db_session.add(Subscription(
            subscriber_id=s.id, plan_id=plan.id, card_id=card.id, plate_number=s.plate_number,
            status=SubscriptionStatus.CANCELLED if i == 4 else SubscriptionStatus.EXPIRED,
            start_date=date.today() - timedelta(days=60), end_date=date.today() - timedelta(days=30),
            amount_paid_piastres=240000, plan_price_snapshot=240000,
        ))
    db_session.add(Subscriber(full_name="Bulk none", plate_number="ب ل ك ٩"))
    await db_session.commit()

    page = await async_client.get("/ui/admin/subscribers?search=Bulk&size=2")
    assert page.status_code == 200 and 'id="selectAllBar"' in page.text

    res = await async_client.get("/ui/admin/subscribers/selectable?search=Bulk&page=1&size=2")
    assert res.status_code == 200
    items = res.json()["items"]
    assert sorted(i["name"] for i in items) == ["Bulk 0", "Bulk 1", "Bulk 2", "Bulk 3"]
    assert all(i["price"] == 2400 and i["plan"] == "Bulk Plan" for i in items)

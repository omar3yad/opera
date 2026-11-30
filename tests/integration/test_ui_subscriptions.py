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
    assert "Monthly Basic" in response.text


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

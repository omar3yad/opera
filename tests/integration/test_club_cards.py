"""Club-member (عضو نادي) cards: free entry/exit, capacity limit, guards."""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select

from config import get_settings
from models.parking_card import ParkingCard, CardStatus
from models.parking_session import ParkingSession, SessionStatus
from models.subscription import SubscriptionStatus
from models.user import User, UserRole
from tests.integration.test_elnady_pos_entry import _make_subscription
from tests.integration.test_ui_operator_routes import (
    open_operator_shift,
    setup_operator,
    setup_pricing_rule,
)


async def _card(db_session, code, card_type="REGULAR"):
    card = ParkingCard(card_code=code, status=CardStatus.AVAILABLE, card_type=card_type)
    db_session.add(card)
    await db_session.commit()
    return card


async def _exit_operator(db_session, auth_service, async_client):
    """Switch the client to a gate-2 operator with an open shift."""
    from models.shift import Shift

    user = User(
        full_name="Exit Op",
        username="exitop",
        hashed_password=auth_service.hash_password("x1234"),
        role=UserRole.OPERATOR,
        gate_number=2,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    db_session.add(Shift(operator_id=user.id, gate_number=2, started_at=datetime.utcnow(), opening_cash_egp=0))
    await db_session.commit()
    async_client.cookies.set("pgms_token", auth_service.create_access_token(user.id, user.role.value))
    return user


async def _admin(db_session, auth_service, async_client):
    user = User(
        full_name="Admin",
        username="adminx",
        hashed_password=auth_service.hash_password("x1234"),
        role=UserRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    await db_session.commit()
    async_client.cookies.set("pgms_token", auth_service.create_access_token(user.id, user.role.value))
    return user


@pytest.fixture
def club_limit(monkeypatch):
    def _set(n):
        monkeypatch.setattr(get_settings(), "CLUB_MAX_ACTIVE", n)
    return _set


async def _setup_entry(db_session, auth_service, async_client):
    op = await setup_operator(db_session, auth_service, async_client)
    await setup_pricing_rule(db_session)
    await open_operator_shift(db_session, op.id)
    return op


@pytest.mark.asyncio
async def test_club_entry_creates_club_session(async_client, db_session, auth_service):
    await _setup_entry(db_session, auth_service, async_client)
    await _card(db_session, "C001", "CLUB")

    res = await async_client.post("/ui/operator/api/scan", json={"card_code": "C001"})
    data = res.json()
    assert data["success"] is True, data

    db_session.expire_all()
    s = (await db_session.execute(select(ParkingSession))).scalar_one()
    assert s.session_type == "CLUB"
    assert s.is_subscribed is False
    card = (await db_session.execute(select(ParkingCard).where(ParkingCard.card_code == "C001"))).scalar_one()
    assert card.status == CardStatus.IN_USE


@pytest.mark.asyncio
async def test_club_exit_is_free_and_frees_card(async_client, db_session, auth_service):
    await _setup_entry(db_session, auth_service, async_client)
    await _card(db_session, "C002", "CLUB")
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "C002"})).json()["success"]

    await _exit_operator(db_session, auth_service, async_client)
    res = await async_client.post("/ui/operator/api/scan", json={"card_code": "C002"})
    data = res.json()
    assert data["success"] is True, data
    assert data["total_egp"] == "0"

    db_session.expire_all()
    s = (await db_session.execute(select(ParkingSession))).scalar_one()
    assert s.amount_charged == 0 and s.is_paid is True and s.status == SessionStatus.COMPLETED
    assert s.pricing_rule_id is None and s.session_type == "CLUB"
    card = (await db_session.execute(select(ParkingCard).where(ParkingCard.card_code == "C002"))).scalar_one()
    assert card.status == CardStatus.AVAILABLE


@pytest.mark.asyncio
async def test_club_capacity_limit(async_client, db_session, auth_service, club_limit):
    club_limit(2)
    await _setup_entry(db_session, auth_service, async_client)
    for code in ("C101", "C102", "C103"):
        await _card(db_session, code, "CLUB")

    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "C101"})).json()["success"]
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "C102"})).json()["success"]

    res = await async_client.post("/ui/operator/api/scan", json={"card_code": "C103"})
    data = res.json()
    assert data["success"] is False
    assert "الأقصى لعربيات النادي" in data["error"]

    # nothing was created for the refused card, and it is still free
    db_session.expire_all()
    c3 = (await db_session.execute(select(ParkingCard).where(ParkingCard.card_code == "C103"))).scalar_one()
    assert c3.status == CardStatus.AVAILABLE
    n = len((await db_session.execute(select(ParkingSession))).scalars().all())
    assert n == 2

    # one club car leaves -> the third can enter
    await _exit_operator(db_session, auth_service, async_client)
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "C101"})).json()["success"]
    await _setup_entry_again(db_session, auth_service, async_client)
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "C103"})).json()["success"]


async def _setup_entry_again(db_session, auth_service, async_client):
    """Back to the entry operator created earlier (its shift is still open)."""
    op = (await db_session.execute(select(User).where(User.username == "operator1"))).scalar_one()
    async_client.cookies.set("pgms_token", auth_service.create_access_token(op.id, op.role.value))


@pytest.mark.asyncio
async def test_regular_cards_enter_when_club_is_full(async_client, db_session, auth_service, club_limit):
    club_limit(1)
    await _setup_entry(db_session, auth_service, async_client)
    await _card(db_session, "C201", "CLUB")
    await _card(db_session, "R201", "REGULAR")

    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "C201"})).json()["success"]
    res = await async_client.post("/ui/operator/api/scan", json={"card_code": "R201"})
    assert res.json()["success"] is True

    db_session.expire_all()
    s = (await db_session.execute(select(ParkingSession).where(ParkingSession.card_code == "R201"))).scalar_one()
    assert s.session_type == "REGULAR"


@pytest.mark.asyncio
async def test_subscription_on_club_card_is_refused(async_client, db_session, auth_service):
    admin = await _admin(db_session, auth_service, async_client)
    await _card(db_session, "C301", "CLUB")

    from models.subscriber import Subscriber
    from models.subscription_plan import SubscriptionPlan

    plan = SubscriptionPlan(label="شهري", duration_days=30, price_piastres=50000, created_by=admin.id)
    sub_user = Subscriber(full_name="Test", plate_number="أ ب ج 111")
    db_session.add_all([plan, sub_user])
    await db_session.commit()

    res = await async_client.post(
        "/api/v1/subscriptions/",
        json={
            "subscriber_id": sub_user.id,
            "plan_id": plan.id,
            "card_code": "C301",
            "start_date": date.today().isoformat(),
            "amount_paid_egp": 500,
        },
    )
    assert res.status_code == 409, res.text
    assert "كارت نادي" in res.json()["detail"]

    from models.subscription import Subscription
    assert (await db_session.execute(select(Subscription))).scalars().all() == []


@pytest.mark.asyncio
async def test_card_type_change_rules(db_session, auth_service):
    from services.card_service import CardService
    from services.exceptions import CardTypeChangeNotAllowedError

    admin = User(full_name="A", username="a1", hashed_password="x", role=UserRole.ADMIN, is_active=True)
    db_session.add(admin)
    await db_session.commit()
    svc = CardService(db_session)

    # plain card: can switch both ways
    card = await _card(db_session, "T001")
    card = await svc.set_card_type(card, "CLUB", admin.id)
    assert card.card_type == "CLUB"
    card = await svc.set_card_type(card, "REGULAR", admin.id)
    assert card.card_type == "REGULAR"

    # card with an active subscription cannot become CLUB
    sub_card = await _card(db_session, "T002")
    today = date.today()
    await _make_subscription(
        db_session, sub_card, admin.id,
        start=today - timedelta(days=1), end=today + timedelta(days=20),
        status=SubscriptionStatus.ACTIVE,
    )
    with pytest.raises(CardTypeChangeNotAllowedError):
        await svc.set_card_type(sub_card, "CLUB", admin.id)


@pytest.mark.asyncio
async def test_card_type_change_blocked_while_inside(async_client, db_session, auth_service):
    from services.card_service import CardService
    from services.exceptions import CardTypeChangeNotAllowedError

    await _setup_entry(db_session, auth_service, async_client)
    card = await _card(db_session, "T010")
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "T010"})).json()["success"]

    db_session.expire_all()
    card = (await db_session.execute(select(ParkingCard).where(ParkingCard.card_code == "T010"))).scalar_one()
    with pytest.raises(CardTypeChangeNotAllowedError):
        await CardService(db_session).set_card_type(card, "CLUB", 1)


@pytest.mark.asyncio
async def test_lost_club_card_pays_only_penalty(async_client, db_session, auth_service):
    from services.pricing_service import PricingService  # noqa: F401  (ensures module import)

    op = await _setup_entry(db_session, auth_service, async_client)
    await _card(db_session, "C401", "CLUB")
    data = (await async_client.post("/ui/operator/api/scan", json={"card_code": "C401"})).json()
    assert data["success"]

    # push the entry 5 hours back so an hourly charge would be non-zero
    s = (await db_session.execute(select(ParkingSession))).scalar_one()
    s.entry_time = datetime.utcnow() - timedelta(hours=5)
    await db_session.commit()

    await _exit_operator(db_session, auth_service, async_client)
    res = await async_client.post(
        f"/ui/operator/lost-card/confirm/{s.id}", follow_redirects=False
    )
    assert res.status_code in (200, 303), res.text[:200]

    db_session.expire_all()
    s = (await db_session.execute(select(ParkingSession))).scalar_one()
    assert s.is_lost_card is True
    assert s.amount_charged == 2000  # lost_card_penalty of the test pricing rule, no hourly part
    assert s.session_type == "CLUB"


@pytest.mark.asyncio
async def test_subscriber_entry_is_typed_subscriber(async_client, db_session, auth_service):
    op = await _setup_entry(db_session, auth_service, async_client)
    card = await _card(db_session, "S001")
    today = date.today()
    await _make_subscription(
        db_session, card, op.id,
        start=today - timedelta(days=1), end=today + timedelta(days=20),
        status=SubscriptionStatus.ACTIVE,
    )
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "S001"})).json()["success"]
    db_session.expire_all()
    s = (await db_session.execute(select(ParkingSession))).scalar_one()
    assert s.session_type == "SUBSCRIBER" and s.is_subscribed is True


# --------------------------------------------------------------------------
# Phase 3: operator screens / APIs
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_scan_entry_json_flags_club(async_client, db_session, auth_service):
    await _setup_entry(db_session, auth_service, async_client)
    await _card(db_session, "C501", "CLUB")
    data = (await async_client.post("/ui/operator/api/scan", json={"card_code": "C501"})).json()
    assert data["success"] is True
    assert data["is_club"] is True and data["session_type"] == "CLUB"
    assert data["club"]["active"] == 1 and data["club"]["limit"] == get_settings().CLUB_MAX_ACTIVE


@pytest.mark.asyncio
async def test_scan_exit_json_club_is_free(async_client, db_session, auth_service):
    await _setup_entry(db_session, auth_service, async_client)
    await _card(db_session, "C502", "CLUB")
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "C502"})).json()["success"]
    await _exit_operator(db_session, auth_service, async_client)
    data = (await async_client.post("/ui/operator/api/scan", json={"card_code": "C502"})).json()
    assert data["success"] is True
    assert data["is_club"] is True and data["total_egp"] == "0"
    assert data["rate_label"] == "عضو نادي (مجاني)"


@pytest.mark.asyncio
async def test_entry_dashboard_shows_club_counter(async_client, db_session, auth_service):
    await _setup_entry(db_session, auth_service, async_client)
    html = (await async_client.get("/ui/operator/dashboard")).text
    assert 'id="pe-club-active"' in html and 'id="entry-club-pill"' in html


@pytest.mark.asyncio
async def test_club_status_endpoint_and_recent_sessions_type(async_client, db_session, auth_service):
    await _setup_entry(db_session, auth_service, async_client)
    await _card(db_session, "C503", "CLUB")
    await async_client.post("/ui/operator/api/scan", json={"card_code": "C503"})
    st = (await async_client.get("/ui/operator/api/club-status")).json()
    assert st["active"] == 1 and st["available"] == st["limit"] - 1
    rows = (await async_client.get("/ui/operator/api/recent-sessions")).json()["sessions"]
    assert rows[0]["session_type"] == "CLUB"


@pytest.mark.asyncio
async def test_converted_expired_subscription_card_gets_no_expired_prompt(async_client, db_session, auth_service):
    op = await _setup_entry(db_session, auth_service, async_client)
    card = await _card(db_session, "C504")
    today = date.today()
    await _make_subscription(
        db_session, card, op.id,
        start=today - timedelta(days=40), end=today - timedelta(days=2),
        status=SubscriptionStatus.EXPIRED,
    )
    card.card_type = "CLUB"
    await db_session.commit()

    data = (await async_client.post("/ui/operator/api/scan", json={"card_code": "C504"})).json()
    assert data["success"] is True, data
    assert data.get("expired_subscription") is None
    assert data["is_club"] is True


@pytest.mark.asyncio
async def test_club_receipt_is_free(async_client, db_session, auth_service):
    await _setup_entry(db_session, auth_service, async_client)
    await _card(db_session, "C505", "CLUB")
    await async_client.post("/ui/operator/api/scan", json={"card_code": "C505"})
    await _exit_operator(db_session, auth_service, async_client)
    data = (await async_client.post("/ui/operator/api/scan", json={"card_code": "C505"})).json()
    res = await async_client.get(data["receipt_url"])
    assert res.status_code == 200
    assert "عضو نادي" in res.text


# --------------------------------------------------------------------------
# Phase 4: admin card management
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_card_type_api_ok_and_conflict(async_client, db_session, auth_service):
    await _admin(db_session, auth_service, async_client)
    await _card(db_session, "A001")

    res = await async_client.patch("/api/v1/cards/A001/type", json={"card_type": "CLUB"})
    assert res.status_code == 200 and res.json()["data"]["card_type"] == "CLUB"

    # card now inside the garage -> cannot be switched back
    await _card(db_session, "A002", "CLUB")
    db_session.add(ParkingSession(
        card_id=(await db_session.execute(select(ParkingCard.id).where(ParkingCard.card_code == "A002"))).scalar_one(),
        card_code="A002", gate_number=1, shift_id=1, operator_id=1,
        entry_time=datetime.utcnow(), session_type="CLUB",
    ))
    await db_session.commit()
    res = await async_client.patch("/api/v1/cards/A002/type", json={"card_type": "REGULAR"})
    assert res.status_code == 409


@pytest.mark.asyncio
async def test_bulk_type_partial_success(async_client, db_session, auth_service):
    await _admin(db_session, auth_service, async_client)
    await _card(db_session, "B001")
    await _card(db_session, "B002")
    res = await async_client.post(
        "/api/v1/cards/bulk-type",
        json={"card_codes": ["B001", "B002", "NOPE9"], "card_type": "CLUB"},
    )
    body = res.json()
    assert res.status_code == 200
    assert sorted(body["updated"]) == ["B001", "B002"]
    assert body["errors"] and body["errors"][0]["card_code"] == "NOPE9"


@pytest.mark.asyncio
async def test_create_cards_as_club_and_list_filter(async_client, db_session, auth_service):
    await _admin(db_session, auth_service, async_client)
    res = await async_client.post("/api/v1/cards/range", json={"start_number": 1, "end_number": 3, "prefix": "GYM", "card_type": "CLUB"})
    assert res.status_code == 201
    await _card(db_session, "REG1")

    res = await async_client.get("/api/v1/cards/?card_type=CLUB")
    assert res.json()["total"] == 3
    res = await async_client.get("/api/v1/cards/?card_type=REGULAR")
    assert res.json()["total"] == 1


@pytest.mark.asyncio
async def test_admin_cards_page_filters_and_shows_types(async_client, db_session, auth_service):
    await _admin(db_session, auth_service, async_client)
    await _card(db_session, "GYM1", "CLUB")
    await _card(db_session, "REG9", "REGULAR")

    html = (await async_client.get("/ui/admin/cards?card_type=CLUB")).text
    assert "GYM1" in html and "REG9" not in html
    assert "كروت النادي" in html
    # status badge now renders (was never shown before: uppercase vs lowercase enum value)
    assert "متاح" in html

    html = (await async_client.get("/ui/admin/cards?status=available")).text
    assert "GYM1" in html and "REG9" in html


# --------------------------------------------------------------------------
# Phase 4: admin card management
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_admin_card_type_api(async_client, db_session, auth_service):
    await _admin(db_session, auth_service, async_client)
    await _card(db_session, "A001")

    res = await async_client.patch("/api/v1/cards/A001/type", json={"card_type": "CLUB"})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["card_type"] == "CLUB"

    res = await async_client.get("/api/v1/cards/?card_type=CLUB")
    assert [c["card_code"] for c in res.json()["data"]] == ["A001"]
    res = await async_client.get("/api/v1/cards/?card_type=REGULAR")
    assert res.json()["data"] == []


@pytest.mark.asyncio
async def test_admin_card_type_conflict_while_inside(async_client, db_session, auth_service):
    op = await setup_operator(db_session, auth_service, async_client)
    await setup_pricing_rule(db_session)
    await open_operator_shift(db_session, op.id)
    await _card(db_session, "A002")
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "A002"})).json()["success"]

    await _admin(db_session, auth_service, async_client)
    res = await async_client.patch("/api/v1/cards/A002/type", json={"card_type": "CLUB"})
    assert res.status_code == 409
    assert "مينفعش" in res.json()["detail"]


@pytest.mark.asyncio
async def test_admin_bulk_type_partial_success(async_client, db_session, auth_service):
    op = await setup_operator(db_session, auth_service, async_client)
    await setup_pricing_rule(db_session)
    await open_operator_shift(db_session, op.id)
    await _card(db_session, "B001")
    await _card(db_session, "B002")
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "B002"})).json()["success"]

    await _admin(db_session, auth_service, async_client)
    res = await async_client.post(
        "/api/v1/cards/bulk-type",
        json={"card_codes": ["B001", "B002", "NOPE9"], "card_type": "CLUB"},
    )
    body = res.json()
    assert body["updated"] == ["B001"]
    assert {e["card_code"] for e in body["errors"]} == {"B002", "NOPE9"}


@pytest.mark.asyncio
async def test_create_cards_as_club(async_client, db_session, auth_service):
    await _admin(db_session, auth_service, async_client)
    res = await async_client.post("/api/v1/cards/range", json={"start_number": 901, "end_number": 903, "card_type": "CLUB"})
    assert res.status_code == 201, res.text
    res = await async_client.post("/api/v1/cards/", json={"card_code": "SINGLE1", "card_type": "CLUB"})
    assert res.json()["data"]["card_type"] == "CLUB"
    res = await async_client.post("/api/v1/cards/bulk", json={"card_codes": ["BL1", "BL2"], "card_type": "REGULAR"})
    assert res.status_code == 201

    db_session.expire_all()
    clubs = (await db_session.execute(select(ParkingCard).where(ParkingCard.card_type == "CLUB"))).scalars().all()
    assert {c.card_code for c in clubs} == {"901", "902", "903", "SINGLE1"}


@pytest.mark.asyncio
async def test_admin_cards_page_filters_by_type(async_client, db_session, auth_service):
    await _admin(db_session, auth_service, async_client)
    await _card(db_session, "CLUBX1", "CLUB")
    await _card(db_session, "REGX1", "REGULAR")

    html = (await async_client.get("/ui/admin/cards?card_type=CLUB")).text
    assert "CLUBX1" in html and "REGX1" not in html
    assert "حد عربيات النادي" in html

    html = (await async_client.get("/ui/admin/cards?status=available")).text
    assert "CLUBX1" in html and "REGX1" in html

"""Club-member (عضو جيم) cards: free entry/exit, capacity limit, guards."""
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select


@pytest.fixture
def club_reports_on(monkeypatch):
    """The gym report pages answer 404 unless CLUB_ENABLED is on."""
    monkeypatch.setattr(get_settings(), "CLUB_ENABLED", True)


@pytest.fixture(autouse=True)
def _club_ui_enabled(monkeypatch):
    """Gym/club UI is hidden by default in Opera (CLUB_ENABLED=False); these
    tests cover the feature itself, so switch its UI on."""
    from config import get_settings
    from main import templates
    monkeypatch.setitem(templates.env.globals, "club_enabled", True)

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
    assert "الأقصى لسيارات الجيم" in data["error"]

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
    assert "كارت جيم" in res.json()["detail"]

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
    assert data["rate_label"] == "عضو جيم (مجاني)"


@pytest.mark.asyncio
async def test_entry_dashboard_shows_club_counter(async_client, db_session, auth_service):
    await _setup_entry(db_session, auth_service, async_client)
    html = (await async_client.get("/ui/operator/dashboard")).text
    assert 'id="pe-club-active"' in html and 'id="entry-club-pill"' in html
    assert "سيارات الجيم" in html and "نادي" not in html.replace("جراج الأوبرا", "")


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
    assert "عضو جيم" in res.text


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
    assert "كروت الجيم" in html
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
    assert "لا يمكن" in res.json()["detail"]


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
    assert "حد سيارات الجيم" in html

    html = (await async_client.get("/ui/admin/cards?status=available")).text
    assert "CLUBX1" in html and "REGX1" in html


# --------------------------------------------------------------------------
# Phase 5: reports
# --------------------------------------------------------------------------

async def _mixed_sessions(db_session, admin_id):
    """2 paid regular, 1 subscriber, 2 club sessions, all completed 'now'."""
    from models.shift import Shift

    shift = Shift(operator_id=admin_id, gate_number=2, started_at=datetime.utcnow(), opening_cash_egp=0)
    db_session.add(shift)
    await db_session.commit()
    now = datetime.utcnow()
    specs = [
        ("R1", "REGULAR", False, 3000), ("R2", "REGULAR", False, 2000),
        ("S1", "SUBSCRIBER", True, 0),
        ("K1", "CLUB", False, 0), ("K2", "CLUB", False, 0),
    ]
    for code, stype, subscribed, amount in specs:
        card = await _card(db_session, code, "CLUB" if stype == "CLUB" else "REGULAR")
        db_session.add(ParkingSession(
            card_id=card.id, card_code=code, status=SessionStatus.COMPLETED, gate_number=2,
            shift_id=shift.id, operator_id=admin_id, exit_operator_id=admin_id, exit_shift_id=shift.id,
            entry_time=now - timedelta(hours=2), exit_time=now, duration_minutes=120,
            amount_charged=amount, is_paid=True, is_subscribed=subscribed, session_type=stype,
        ))
    await db_session.commit()
    return shift


@pytest.mark.asyncio
async def test_service_type_report_has_club_row_and_unchanged_money(db_session):
    from repositories.report_repo import ReportRepository

    admin = User(full_name="A", username="a2", hashed_password="x", role=UserRole.ADMIN, is_active=True)
    db_session.add(admin)
    await db_session.commit()
    await _mixed_sessions(db_session, admin.id)

    rows = await ReportRepository(db_session).get_revenue_by_service_type(None, None)
    by = {r["service_type"]: r for r in rows}
    assert len(rows) == 4
    assert by["tickets"]["session_count"] == 2 and by["tickets"]["total_piastres"] == 5000
    assert by["club"]["session_count"] == 2 and by["club"]["total_piastres"] == 0
    assert by["lost_cards"]["session_count"] == 0


@pytest.mark.asyncio
async def test_sessions_page_session_type_filter(async_client, db_session, auth_service):
    admin = await _admin(db_session, auth_service, async_client)
    await _mixed_sessions(db_session, admin.id)

    html = (await async_client.get("/ui/admin/sessions?session_type=CLUB&size=100")).text
    assert "K1" in html and "K2" in html
    assert "R1" not in html and "S1" not in html


@pytest.mark.asyncio
async def test_club_report_page_and_csv(club_reports_on, async_client, db_session, auth_service):
    admin = await _admin(db_session, auth_service, async_client)
    await _mixed_sessions(db_session, admin.id)
    await _card(db_session, "K9", "CLUB")  # club card with zero visits

    res = await async_client.get("/ui/admin/reports/club")
    assert res.status_code == 200
    assert "K1" in res.text and "K9" in res.text  # per-card lists cards with 0 visits

    for kind, needle in (("per_card", "K9"), ("per_day", "عدد الدخول")):
        res = await async_client.get(f"/api/v1/admin/reports/club/export/csv?type={kind}")
        assert res.status_code == 200
        assert "text/csv" in res.headers["content-type"]
        assert needle in res.text


@pytest.mark.asyncio
async def test_club_report_lists_cars_inside(club_reports_on, async_client, db_session, auth_service):
    await _setup_entry(db_session, auth_service, async_client)
    await _card(db_session, "K7", "CLUB")
    assert (await async_client.post("/ui/operator/api/scan", json={"card_code": "K7"})).json()["success"]
    await _admin(db_session, auth_service, async_client)
    html = (await async_client.get("/ui/admin/reports/club")).text
    assert "K7" in html and "سيارات الجيم داخل الجراج الآن" in html


@pytest.mark.asyncio
async def test_shift_summary_counts_club_but_not_money(db_session, auth_service):
    from services.audit_service import AuditService
    from services.shift_service import ShiftService

    admin = User(full_name="A", username="a3", hashed_password="x", role=UserRole.ADMIN, is_active=True)
    db_session.add(admin)
    await db_session.commit()
    shift = await _mixed_sessions(db_session, admin.id)

    summary = await ShiftService(db_session, AuditService(db_session))._compute_summary(shift, None)
    assert summary.club_sessions == 2
    assert summary.computed_total_piastres == 5000


@pytest.mark.asyncio
async def test_admin_dashboard_and_session_detail_show_club(async_client, db_session, auth_service):
    admin = await _admin(db_session, auth_service, async_client)
    await _mixed_sessions(db_session, admin.id)
    html = (await async_client.get("/ui/admin/dashboard")).text
    assert '"club_active"' in html and '"club_limit"' in html   # gym occupancy feeds the dashboard meter
    sid = (await db_session.execute(select(ParkingSession.id).where(ParkingSession.card_code == "K1"))).scalar_one()
    assert "عضو جيم" in (await async_client.get(f"/ui/admin/sessions/{sid}")).text


# --------------------------------------------------------------------------
# Phase 5: reports
# --------------------------------------------------------------------------

async def _mixed_day(db_session, auth_service, async_client):
    """2 regular paid exits, 1 subscriber exit, 2 club exits (1 more club still inside)."""
    op = await _setup_entry(db_session, auth_service, async_client)
    exit_user = await _exit_operator(db_session, auth_service, async_client)
    entry_token = auth_service.create_access_token(op.id, op.role.value)
    exit_token = auth_service.create_access_token(exit_user.id, exit_user.role.value)

    for code in ("R1", "R2"):
        await _card(db_session, code)
    for code in ("K1", "K2", "K3"):
        await _card(db_session, code, "CLUB")
    sub_card = await _card(db_session, "S1")
    today = date.today()
    await _make_subscription(
        db_session, sub_card, op.id,
        start=today - timedelta(days=1), end=today + timedelta(days=20),
        status=SubscriptionStatus.ACTIVE,
    )

    async_client.cookies.set("pgms_token", entry_token)
    for code in ("R1", "R2", "S1", "K1", "K2", "K3"):
        assert (await async_client.post("/ui/operator/api/scan", json={"card_code": code})).json()["success"]

    # make regular sessions chargeable (3h) so revenue is non-zero
    for s in (await db_session.execute(select(ParkingSession).where(ParkingSession.card_code.in_(["R1", "R2"])))).scalars():
        s.entry_time = datetime.utcnow() - timedelta(hours=3)
    await db_session.commit()

    async_client.cookies.set("pgms_token", exit_token)
    for code in ("R1", "R2", "S1", "K1", "K2"):
        assert (await async_client.post("/ui/operator/api/scan", json={"card_code": code})).json()["success"]
    return op, exit_user


@pytest.mark.asyncio
async def test_service_type_report_excludes_club_from_tickets(db_session, async_client, auth_service):
    await _mixed_day(db_session, auth_service, async_client)
    from repositories.report_repo import ReportRepository

    rows = await ReportRepository(db_session).get_revenue_by_service_type(None, None)
    by = {r["service_type"]: r for r in rows}
    assert set(by) == {"tickets", "subscriptions", "lost_cards", "club"}
    assert by["tickets"]["session_count"] == 2          # only the 2 REGULAR exits
    assert by["tickets"]["total_piastres"] > 0
    assert by["club"]["session_count"] == 2             # K1, K2 (K3 is still inside)
    assert by["club"]["total_piastres"] == 0


@pytest.mark.asyncio
async def test_session_type_filter_on_admin_sessions_page(db_session, async_client, auth_service):
    await _mixed_day(db_session, auth_service, async_client)
    await _admin(db_session, auth_service, async_client)

    html = (await async_client.get("/ui/admin/sessions?session_type=CLUB")).text
    assert "K1" in html and "K2" in html and "K3" in html
    assert "R1" not in html and "S1" not in html


@pytest.mark.asyncio
async def test_club_report_page_and_csv(club_reports_on, db_session, async_client, auth_service):
    await _mixed_day(db_session, auth_service, async_client)
    await _card(db_session, "UNUSED", "CLUB")  # club card with 0 visits must still be listed
    await _admin(db_session, auth_service, async_client)

    res = await async_client.get("/ui/admin/reports/club")
    assert res.status_code == 200
    html = res.text
    assert "تقرير أعضاء الجيم" in html
    assert "K3" in html            # still inside
    assert "UNUSED" in html        # per-card table lists zero-visit cards

    res = await async_client.get("/api/v1/admin/reports/club/export/csv?type=per_card")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/csv")
    assert "K1" in res.text and "UNUSED" in res.text

    res = await async_client.get("/api/v1/admin/reports/club/export/csv?type=per_day")
    assert res.status_code == 200 and "\n" in res.text


@pytest.mark.asyncio
async def test_club_report_kpis(db_session, async_client, auth_service):
    await _mixed_day(db_session, auth_service, async_client)
    from repositories.club_report_repo import ClubReportRepository
    from utils.time import cairo_now

    today = cairo_now().date()
    k = await ClubReportRepository(db_session).kpis(today, today)
    assert k["entries"] == 3 and k["exits"] == 2 and k["lost"] == 0
    inside = await ClubReportRepository(db_session).currently_inside()
    assert [r["card_code"] for r in inside] == ["K3"]


@pytest.mark.asyncio
async def test_shift_summary_counts_club_without_changing_money(db_session, async_client, auth_service):
    op, exit_user = await _mixed_day(db_session, auth_service, async_client)
    from models.shift import Shift
    from services.audit_service import AuditService
    from services.shift_service import ShiftService

    shift = (await db_session.execute(select(Shift).where(Shift.operator_id == exit_user.id))).scalar_one()
    summary = await ShiftService(db_session, AuditService(db_session))._compute_summary(shift, None)
    assert summary.club_sessions == 2
    # money = the two regular tickets only
    reg = (await db_session.execute(
        select(ParkingSession).where(ParkingSession.session_type == "REGULAR")
    )).scalars().all()
    assert summary.computed_total_piastres == sum(s.amount_charged or 0 for s in reg) > 0


@pytest.mark.asyncio
async def test_admin_dashboard_shows_club_tile(db_session, async_client, auth_service):
    await _admin(db_session, auth_service, async_client)
    html = (await async_client.get("/ui/admin/dashboard")).text
    assert '"club_limit"' in html and '"CLUB"' in html


# --------------------------------------------------------------------------
# Admin dashboard (charts) + grouped sidebar
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_dashboard_overview_api_numbers(db_session, async_client, auth_service):
    await _mixed_day(db_session, auth_service, async_client)
    await _admin(db_session, auth_service, async_client)

    res = await async_client.get("/api/v1/admin/dashboard/overview?days=7")
    assert res.status_code == 200, res.text
    d = res.json()["data"]
    assert d["range"]["days"] == 7 and len(d["daily"]) >= 8
    today = d["daily"][-1]
    assert today["entries"] == 6 and today["exits"] == 5
    assert today["tickets"] > 0 and today["lost"] == 0
    assert d["today"]["revenue"] == today["tickets"] + today["subs"] + today["lost"]
    assert d["mix"] == {"REGULAR": 2, "SUBSCRIBER": 1, "CLUB": 3}
    assert sum(d["hourly"]) == 6
    assert d["live"]["club_active"] == 1 and d["live"]["active"] == 1
    assert len(d["recent"]) <= 8 and {r["type"] for r in d["recent"]} == {"REGULAR", "SUBSCRIBER", "CLUB"}

    assert (await async_client.get("/api/v1/admin/dashboard/overview?days=500")).status_code == 422


@pytest.mark.asyncio
async def test_dashboard_page_embeds_data_safely(db_session, async_client, auth_service):
    await _admin(db_session, auth_service, async_client)
    await _card(db_session, "XSS1")
    # a plate containing a script-closing tag must never break out of the JSON <script>
    s = ParkingSession(
        card_id=1, card_code="XSS1", gate_number=1, shift_id=1, operator_id=1,
        entry_time=datetime.utcnow(), plate_number="</script><b>x", session_type="REGULAR",
    )
    from models.shift import Shift
    db_session.add(Shift(operator_id=1, gate_number=1, started_at=datetime.utcnow(), opening_cash_egp=0))
    await db_session.commit()
    db_session.add(s)
    await db_session.commit()

    res = await async_client.get("/ui/admin/dashboard?days=30")
    assert res.status_code == 200
    html = res.text
    assert 'id="dash-data"' in html and "admin_charts.js" in html
    assert "</script><b>x" not in html          # escaped inside the JSON payload
    assert '"days": 30' in html or '"days":30' in html


@pytest.mark.asyncio
async def test_sidebar_groups_open_on_active_child(db_session, async_client, auth_service):
    await _admin(db_session, auth_service, async_client)
    html = (await async_client.get("/ui/admin/reports/subscriptions")).text
    # the reports group is rendered open and marks the current page
    i = html.index('data-group="reports"')
    assert "open" in html[i - 40:i]
    assert 'aria-current="page"' in html
    html = (await async_client.get("/ui/admin/dashboard")).text
    i = html.index('data-group="reports"')
    assert "open" not in html[i - 40:i]
    for label in ("المشتركين", "أسعار الاشتراكات", "تقرير الاشتراكات", "تقرير أعضاء الجيم", "تقرير الإيرادات"):
        assert label in html



@pytest.mark.asyncio
async def test_club_hidden_when_disabled(async_client, db_session, auth_service, monkeypatch):
    """CLUB_ENABLED=false (Opera): no gym report pages, no gym option when adding cards or filtering."""
    from main import templates
    monkeypatch.setitem(templates.env.globals, "club_enabled", False)
    monkeypatch.setattr(get_settings(), "CLUB_ENABLED", False)
    from tests.integration.test_ui_admin_routes import setup_admin
    await setup_admin(db_session, auth_service, async_client)

    assert (await async_client.get("/ui/admin/reports/club")).status_code == 404
    assert (await async_client.get("/api/v1/admin/reports/club/export/csv?type=per_day")).status_code == 404
    assert 'id="new-cards-club"' not in (await async_client.get("/ui/admin/cards")).text
    assert 'value="CLUB"' not in (await async_client.get("/ui/admin/sessions")).text

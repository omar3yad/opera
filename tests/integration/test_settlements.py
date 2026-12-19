"""Monthly settlement (تسوية) of parking and subscriptions."""
from datetime import date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import AuditLog, MonthlySettlement
from models.parking_card import CardStatus, ParkingCard
from models.parking_session import ParkingSession, SessionStatus
from models.shift import Shift
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from models.subscription_plan import SubscriptionPlan
from models.user import User, UserRole
from services.auth_service import AuthService
from services.settlement_service import (
    SETTLEMENT_PARKING,
    SETTLEMENT_SUBSCRIPTIONS,
    SettlementService,
    add_months,
    current_month,
    parse_money_to_piastres,
    SettlementError,
)
from utils.time import cairo_to_utc

LAST = add_months(current_month(), -1)


@pytest.fixture(autouse=True)
def no_cutoff_margin(monkeypatch):
    """Tests settle right after creating rows; in real use the last seconds wait for the next settlement."""
    import services.settlement_service as ss
    monkeypatch.setattr(ss, "CUTOFF_MARGIN", timedelta(0))

BEFORE = add_months(current_month(), -2)


def cairo(month: date, day: int, hour: int) -> datetime:
    """UTC datetime of a Cairo wall-clock time."""
    return cairo_to_utc(datetime(month.year, month.month, day, hour, 0))


async def make_user(db, name, role=UserRole.OPERATOR, gate=2):
    u = User(username=name, full_name=name, role=role, gate_number=gate if role == UserRole.OPERATOR else None,
             is_active=True, hashed_password="x")
    db.add(u)
    await db.commit()
    await db.refresh(u)
    return u


async def login_admin(db, auth_service, client):
    admin = User(username="boss", full_name="المدير", role=UserRole.ADMIN, is_active=True,
                 hashed_password=auth_service.hash_password("pass12345"))
    db.add(admin)
    await db.commit()
    await db.refresh(admin)
    client.cookies.set("pgms_token", auth_service.create_access_token(admin.id, admin.role.value))
    return admin


_card_no = 0


def later() -> datetime:
    """A moment clearly after a settlement made just now (SQLite keeps whole seconds)."""
    return datetime.utcnow() + timedelta(seconds=5)


async def make_shift(db, operator, started, ended, amounts):
    """A shift with one exited car per amount (piastres)."""
    global _card_no
    shift = Shift(operator_id=operator.id, gate_number=2, started_at=started, ended_at=ended)
    db.add(shift)
    await db.flush()
    for a in amounts:
        _card_no += 1
        card = ParkingCard(card_code=f"SET{_card_no}", status=CardStatus.AVAILABLE)
        db.add(card)
        await db.flush()
        db.add(ParkingSession(
            card_id=card.id, card_code=card.card_code, gate_number=2, shift_id=shift.id,
            exit_shift_id=shift.id, operator_id=operator.id, entry_time=started,
            exit_time=started + timedelta(hours=1), status=SessionStatus.COMPLETED,
            amount_charged=a,
        ))
    await db.commit()
    return shift


async def make_subscription(db, admin, collector, paid_at, amount, created_at=None):
    global _card_no
    _card_no += 1
    plan = (await db.execute(select(SubscriptionPlan))).scalars().first()
    if plan is None:
        plan = SubscriptionPlan(label="شهر", duration_days=30, price_piastres=amount, created_by=admin.id)
        db.add(plan)
        await db.flush()
    card = ParkingCard(card_code=f"SUB{_card_no}", status=CardStatus.IN_USE)
    sub = Subscriber(full_name=f"مشترك {_card_no}", plate_number=f"ا ب {_card_no}")
    db.add_all([card, sub])
    await db.flush()
    s = Subscription(
        subscriber_id=sub.id, plan_id=plan.id, card_id=card.id, plate_number=sub.plate_number,
        start_date=paid_at.date(), end_date=paid_at.date() + timedelta(days=30),
        status=SubscriptionStatus.ACTIVE, amount_paid_piastres=amount, plan_price_snapshot=amount,
        paid_at=paid_at, collected_by=collector.id if collector else None,
    )
    if created_at is not None:
        s.created_at = created_at
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return s


def test_money_parsing():
    assert parse_money_to_piastres("1,250.5") == 125050
    assert parse_money_to_piastres("٣٠٠") == 30000
    assert parse_money_to_piastres("  ") is None
    with pytest.raises(SettlementError):
        parse_money_to_piastres("abc")
    with pytest.raises(SettlementError):
        parse_money_to_piastres("-5")


@pytest.mark.asyncio
async def test_parking_month_counts_shift_by_the_day_it_ended(db_session: AsyncSession):
    ahmed = await make_user(db_session, "أحمد")
    mahmoud = await make_user(db_session, "محمود", gate=3)
    # Opened on the last night of BEFORE, closed in LAST: belongs to LAST.
    last_day = (LAST - timedelta(days=1)).day
    await make_shift(db_session, ahmed, cairo(BEFORE, last_day, 22), cairo(LAST, 1, 6), [10000, 5000])
    await make_shift(db_session, ahmed, cairo(LAST, 3, 8), cairo(LAST, 3, 16), [20000])
    await make_shift(db_session, mahmoud, cairo(LAST, 4, 8), cairo(LAST, 4, 16), [7000])
    # Opened on the last night of LAST, closed at midnight: belongs to the next month.
    last_day = (current_month() - timedelta(days=1)).day
    await make_shift(db_session, mahmoud, cairo(LAST, last_day, 16), cairo(current_month(), 1, 0), [88800])
    # Ended the month before: not in LAST.
    await make_shift(db_session, mahmoud, cairo(BEFORE, 2, 8), cairo(BEFORE, 2, 16), [99900])

    view = await SettlementService(db_session).month_view(SETTLEMENT_PARKING, LAST)
    assert view.system_total_piastres == 42000
    assert view.item_count == 3
    by_name = {p.name: p for p in view.people}
    assert by_name["أحمد"].system_piastres == 35000 and by_name["أحمد"].item_count == 2
    assert by_name["محمود"].system_piastres == 7000
    assert view.blockers == []
    before = await SettlementService(db_session).month_view(SETTLEMENT_PARKING, BEFORE)
    assert before.system_total_piastres == 99900


@pytest.mark.asyncio
async def test_open_shift_waits_and_current_month_can_be_settled(db_session: AsyncSession):
    ahmed = await make_user(db_session, "أحمد")
    open_shift = await make_shift(db_session, ahmed, cairo(LAST, 5, 8), None, [1000])
    await make_shift(db_session, ahmed, cairo(LAST, 4, 8), cairo(LAST, 4, 16), [2000])
    svc = SettlementService(db_session)
    # A shift still open can only end in the current month, so LAST does not wait for it.
    view = await svc.month_view(SETTLEMENT_PARKING, LAST)
    assert view.open_shifts == 0 and view.blockers == [] and view.system_total_piastres == 2000
    first = await svc.settle(SETTLEMENT_PARKING, LAST, ahmed.id, "20", {}, {}, None)
    assert first.system_total_piastres == 2000 and first.item_count == 1
    assert (await svc.month_view(SETTLEMENT_PARKING, LAST)).fully_settled

    # The current month can be settled before it ends; the open shift does not
    # block: it is left out until it closes.
    this = current_month()
    await make_shift(db_session, ahmed, cairo(this, 1, 0) - timedelta(hours=1),
                     datetime.utcnow() - timedelta(seconds=30), [500])
    view = await svc.month_view(SETTLEMENT_PARKING, this)
    assert not view.is_finished and view.blockers == []
    assert view.open_shifts == 1 and view.system_total_piastres == 500
    await svc.settle(SETTLEMENT_PARKING, this, ahmed.id, "5", {}, {}, None)

    # Nothing new until the open shift closes; then it is settled on its own.
    assert (await svc.month_view(SETTLEMENT_PARKING, this)).blockers
    open_shift.ended_at = later()
    await db_session.commit()
    view = await svc.month_view(SETTLEMENT_PARKING, this)
    assert view.open_shifts == 0 and view.system_total_piastres == 1000 and view.blockers == []
    assert view.settled_total_piastres == 500


@pytest.mark.asyncio
async def test_settle_parking_via_page_then_cancel(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    admin = await login_admin(db_session, auth_service, async_client)
    ahmed = await make_user(db_session, "أحمد")
    mahmoud = await make_user(db_session, "محمود", gate=3)
    await make_shift(db_session, ahmed, cairo(LAST, 3, 8), cairo(LAST, 3, 16), [182400 * 100 // 100])
    await make_shift(db_session, mahmoud, cairo(LAST, 4, 8), cairo(LAST, 4, 16), [50000])
    m = LAST.strftime("%Y-%m")

    page = await async_client.get(f"/ui/admin/reports/revenue/settlement?month={m}")
    assert page.status_code == 200
    assert "تسوية الانتظار" in page.text and "أحمد" in page.text and "اعتماد تسوية" in page.text
    # The book boxes start with the system's numbers.
    assert f'name="book_{ahmed.id}"' in page.text and 'value="1824"' in page.text and 'value="500"' in page.text

    res = await async_client.post(
        "/ui/admin/reports/revenue/settlement",
        data={"month": m, f"book_{ahmed.id}": "1,800", f"book_{mahmoud.id}": "500",
              f"note_{ahmed.id}": "اتخصم من المرتب", "book_total": "", "note": "تمام"},
        follow_redirects=False,
    )
    assert res.status_code == 303 and "ok=" in res.headers["location"]

    s = (await db_session.execute(select(MonthlySettlement))).scalar_one()
    assert s.kind == SETTLEMENT_PARKING and s.month == LAST
    assert s.system_total_piastres == 232400
    assert s.book_total_piastres == 230000
    assert s.difference_piastres == -2400
    lines = {l.user_name: l for l in s.lines}
    assert lines["أحمد"].difference_piastres == -2400 and lines["أحمد"].note == "اتخصم من المرتب"
    assert lines["محمود"].difference_piastres == 0

    page = await async_client.get(f"/ui/admin/reports/revenue/settlement?month={m}")
    assert "لا يوجد جديد للتسوية" in page.text and "عجز 24" in page.text

    printed = await async_client.get(f"/ui/admin/settlements/{s.id}/print")
    assert printed.status_code == 200 and "المحاسب" in printed.text

    # Settling again with nothing new is refused.
    again = await async_client.post("/ui/admin/reports/revenue/settlement",
                                    data={"month": m, "book_total": "2324"}, follow_redirects=False)
    assert "error=" in again.headers["location"]

    # Cancel needs a reason.
    res = await async_client.post(f"/ui/admin/settlements/{s.id}/cancel", data={"reason": " "},
                                  follow_redirects=False)
    assert "error=" in res.headers["location"]
    res = await async_client.post(f"/ui/admin/settlements/{s.id}/cancel", data={"reason": "رقم غلط"},
                                  follow_redirects=False)
    assert "ok=" in res.headers["location"]
    await db_session.refresh(s)
    assert s.cancelled_at is not None and s.cancelled_by == admin.id

    # Month is open again and can be settled with only a total.
    res = await async_client.post("/ui/admin/reports/revenue/settlement",
                                  data={"month": m, "book_total": "2324"}, follow_redirects=False)
    assert "ok=" in res.headers["location"]
    live = await SettlementService(db_session).get_live(SETTLEMENT_PARKING, LAST)
    assert live.difference_piastres == 0 and live.id != s.id

    actions = {a.action for a in (await db_session.execute(select(AuditLog))).scalars().all()}
    assert {"SETTLEMENT_CREATED", "SETTLEMENT_CANCELLED"} <= actions


@pytest.mark.asyncio
async def test_settle_needs_a_book_amount(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    await login_admin(db_session, auth_service, async_client)
    ahmed = await make_user(db_session, "أحمد")
    await make_shift(db_session, ahmed, cairo(LAST, 3, 8), cairo(LAST, 3, 16), [1000])
    res = await async_client.post("/ui/admin/reports/revenue/settlement",
                                  data={"month": LAST.strftime("%Y-%m")}, follow_redirects=False)
    assert "error=" in res.headers["location"]
    assert (await db_session.execute(select(MonthlySettlement))).first() is None


@pytest.mark.asyncio
async def test_subscriptions_settlement_and_lock(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    admin = await login_admin(db_session, auth_service, async_client)
    clerk = await make_user(db_session, "موظف الاشتراكات", role=UserRole.SUBSCRIPTIONS)
    s1 = await make_subscription(db_session, admin, clerk, cairo(LAST, 10, 12), 220000)
    await make_subscription(db_session, admin, clerk, cairo(LAST, 11, 12), 300000)
    await make_subscription(db_session, admin, None, cairo(LAST, 12, 12), 100000)
    other = await make_subscription(db_session, admin, clerk, cairo(BEFORE, 12, 12), 999900)

    view = await SettlementService(db_session).month_view(SETTLEMENT_SUBSCRIPTIONS, LAST)
    assert view.system_total_piastres == 620000 and view.item_count == 3
    assert {p.name for p in view.people} == {"موظف الاشتراكات", "غير محدد"}

    page = await async_client.get(f"/ui/admin/reports/subscriptions/settlement?month={LAST:%Y-%m}")
    assert page.status_code == 200 and "تسوية الاشتراكات" in page.text

    res = await async_client.post("/ui/admin/reports/subscriptions/settlement",
                                  data={"month": LAST.strftime("%Y-%m"), "book_total": "6200"},
                                  follow_redirects=False)
    assert "ok=" in res.headers["location"]

    # A subscription paid in the settled month can't be deleted...
    res = await async_client.delete(f"/api/v1/subscriptions/{s1.id}")
    assert res.status_code == 409 and "تمت تسويته" in res.json()["detail"]
    res = await async_client.delete(f"/api/v1/subscriptions/subscribers/{s1.subscriber_id}")
    assert res.status_code == 409
    # ...but one from an open month can.
    res = await async_client.delete(f"/api/v1/subscriptions/{other.id}")
    assert res.status_code == 204


@pytest.mark.asyncio
async def test_report_pages_show_settlement_tab(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    await login_admin(db_session, auth_service, async_client)
    for url in ("/ui/admin/reports/revenue", "/ui/admin/reports/subscriptions"):
        res = await async_client.get(url)
        assert res.status_code == 200
        assert url + "/settlement" in res.text


@pytest.mark.asyncio
async def test_settlement_pages_need_admin(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    op = User(username="op", full_name="op", role=UserRole.OPERATOR, gate_number=2, is_active=True,
              hashed_password=auth_service.hash_password("pass12345"))
    db_session.add(op)
    await db_session.commit()
    await db_session.refresh(op)
    async_client.cookies.set("pgms_token", auth_service.create_access_token(op.id, op.role.value))
    res = await async_client.get("/ui/admin/reports/revenue/settlement", follow_redirects=False)
    assert res.status_code in (303, 403)
    res = await async_client.get("/ui/admin/reports/nope/settlement", follow_redirects=False)
    assert res.status_code in (303, 403, 404)


@pytest.mark.asyncio
async def test_month_print_and_excel_before_and_after_settling(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    import io
    import openpyxl

    await login_admin(db_session, auth_service, async_client)
    ahmed = await make_user(db_session, "أحمد")
    await make_shift(db_session, ahmed, cairo(LAST, 3, 8), cairo(LAST, 3, 16), [182400])
    m = LAST.strftime("%Y-%m")

    page = await async_client.get(f"/ui/admin/reports/revenue/settlement?month={m}")
    assert f"/settlement/print?month={m}" in page.text and f"/settlement/export.xlsx?month={m}" in page.text

    printed = await async_client.get(f"/ui/admin/reports/revenue/settlement/print?month={m}")
    assert printed.status_code == 200
    assert "نسخة مراجعة" in printed.text and "أحمد" in printed.text and "تفصيل الورديات" in printed.text

    xl = await async_client.get(f"/ui/admin/reports/revenue/settlement/export.xlsx?month={m}")
    assert xl.status_code == 200 and xl.headers["content-type"].startswith("application/vnd.openxml")
    wb = openpyxl.load_workbook(io.BytesIO(xl.content))
    rows = list(wb["التسوية"].iter_rows(values_only=True))
    assert ("أحمد", 1, 1824, None, None, None) in rows
    assert wb["الورديات"].max_row == 2

    await async_client.post(
        "/ui/admin/reports/revenue/settlement",
        data={"month": m, f"book_{ahmed.id}": "1800", "book_total": "", "note": ""},
        follow_redirects=False,
    )
    printed = await async_client.get(f"/ui/admin/reports/revenue/settlement/print?month={m}")
    assert "نسخة مراجعة" not in printed.text and "عجز 24" in printed.text
    wb = openpyxl.load_workbook(io.BytesIO(
        (await async_client.get(f"/ui/admin/reports/revenue/settlement/export.xlsx?month={m}")).content))
    assert ("أحمد", 1, 1824, 1800, -24, None) in list(wb["التسوية"].iter_rows(values_only=True))

    sub = await async_client.get(f"/ui/admin/reports/subscriptions/settlement/export.xlsx?month={m}")
    assert sub.status_code == 200


@pytest.mark.asyncio
async def test_subscriptions_settle_mid_month_then_settle_the_new_ones(
    async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService
):
    """Settle before the month ends; renewals added afterwards are settled by a
    second settlement, and only the newest settlement can be cancelled."""
    admin = await login_admin(db_session, auth_service, async_client)
    clerk = await make_user(db_session, "محمد احمد", role=UserRole.SUBSCRIPTIONS)
    month = current_month()
    m = month.strftime("%Y-%m")
    paid = datetime.utcnow() - timedelta(minutes=5)
    old = await make_subscription(db_session, admin, clerk, paid, 220000, created_at=paid)
    await make_subscription(db_session, admin, clerk, paid, 100000, created_at=paid)

    res = await async_client.post("/ui/admin/reports/subscriptions/settlement",
                                  data={"month": m, "book_total": "3200"}, follow_redirects=False)
    assert "ok=" in res.headers["location"]
    svc = SettlementService(db_session)
    first = await svc.get_live(SETTLEMENT_SUBSCRIPTIONS, month)
    assert first.system_total_piastres == 320000 and first.covered_from is None

    # As if the first settlement was made a minute ago (SQLite keeps whole seconds).
    first.covered_until -= timedelta(minutes=1)
    await db_session.commit()

    # Later the clerk enters a renewal: it shows as new, not settled.
    new = await make_subscription(db_session, admin, clerk, paid, 50000,
                                  created_at=datetime.utcnow() - timedelta(seconds=30))
    view = await svc.month_view(SETTLEMENT_SUBSCRIPTIONS, month)
    assert view.system_total_piastres == 50000 and view.item_count == 1 and view.blockers == []
    page = await async_client.get(f"/ui/admin/reports/subscriptions/settlement?month={m}")
    assert "جديد لم تتم تسويته" in page.text and "اعتماد تسوية جديدة" in page.text

    # The new one can still be deleted; the settled one can't.
    assert (await async_client.delete(f"/api/v1/subscriptions/{old.id}")).status_code == 409
    strip = {x["value"]: x["status"] for x in await svc.month_strip(SETTLEMENT_SUBSCRIPTIONS, month)}
    assert strip[m] == "partial"

    # Settle again: only the new money.
    res = await async_client.post("/ui/admin/reports/subscriptions/settlement",
                                  data={"month": m, "book_total": "500"}, follow_redirects=False)
    assert "ok=" in res.headers["location"]
    live = await svc.live_settlements(SETTLEMENT_SUBSCRIPTIONS, month)
    assert [x.system_total_piastres for x in live] == [320000, 50000]
    assert live[1].covered_from == first.covered_until
    assert (await async_client.delete(f"/api/v1/subscriptions/{new.id}")).status_code == 409
    page = await async_client.get(f"/ui/admin/reports/subscriptions/settlement?month={m}")
    assert "تسوية 2" in page.text and "إجمالي ما تمت تسويته" in page.text

    # Only the newest can be cancelled; cancelling it makes its money new again.
    res = await async_client.post(f"/ui/admin/settlements/{first.id}/cancel", data={"reason": "x"},
                                  follow_redirects=False)
    assert "error=" in res.headers["location"]
    res = await async_client.post(f"/ui/admin/settlements/{live[1].id}/cancel", data={"reason": "رقم غلط"},
                                  follow_redirects=False)
    assert "ok=" in res.headers["location"]
    view = await svc.month_view(SETTLEMENT_SUBSCRIPTIONS, month)
    assert view.system_total_piastres == 50000 and len(view.settlements) == 1

    # Each settlement has its own print and Excel.
    assert (await async_client.get(f"/ui/admin/settlements/{first.id}/print")).status_code == 200
    xl = await async_client.get(f"/ui/admin/settlements/{first.id}/export.xlsx")
    assert xl.status_code == 200 and xl.headers["content-type"].startswith("application/vnd.openxml")

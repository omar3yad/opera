"""Manual collection (تحصيل يدوي) on the exit gate: the worker records money
taken in the shift with the reason, and it counts in the shift's money:
the shift summary, the admin shifts totals and the monthly settlement."""
from datetime import datetime

import pytest
from sqlalchemy import select

from models.manual_collection import ManualCollection
from models.shift import Shift
from models.user import User, UserRole
from repositories.admin_shift_repo import AdminShiftRepository
from services.audit_service import AuditService
from services.settlement_service import SettlementService
from services.shift_service import ShiftService
from utils.time import cairo_now

API = "/ui/operator/api/manual-collections"


async def _user(db, auth_service, username, gate, role=UserRole.OPERATOR):
    user = User(full_name=f"عامل {username}", username=username, hashed_password=auth_service.hash_password("x1234"),
                role=role, gate_number=gate, is_active=True)
    db.add(user)
    await db.commit()
    return user


async def _exit_worker(db, auth_service, client, username="exit1"):
    user = await _user(db, auth_service, username, 2)
    shift = Shift(operator_id=user.id, gate_number=2, started_at=datetime.utcnow(), opening_cash_egp=0)
    db.add(shift)
    await db.commit()
    client.cookies.set("pgms_token", auth_service.create_access_token(user.id, user.role.value))
    return user, shift


@pytest.mark.asyncio
async def test_exit_worker_adds_manual_collection_and_it_counts(async_client, db_session, auth_service):
    user, shift = await _exit_worker(db_session, auth_service, async_client)
    user_id, shift_id = user.id, shift.id

    # the exit screen has the button and the dialog
    html = (await async_client.get("/ui/operator/dashboard")).text
    assert "تحصيل يدوي" in html and 'id="mc-modal"' in html and "manual_collection.js" in html

    res = await async_client.post(API, json={"amount_egp": "75", "note": "  غرامة   تأخير  "})
    data = res.json()
    assert res.status_code == 200 and data["success"], data
    assert data["total_piastres"] == 7500 and data["items"][0]["note"] == "غرامة تأخير"
    # Arabic digits and decimals are accepted
    data = (await async_client.post(API, json={"amount_egp": "١٢٫٥", "note": "رسوم إضافية"})).json()
    assert data["success"] and data["total_piastres"] == 8750

    # shown on the screen after reload
    html = (await async_client.get("/ui/operator/dashboard")).text
    assert "غرامة تأخير" in html and "رسوم إضافية" in html

    # counted in the shift summary, the admin totals and the settlement
    db_session.expire_all()
    shift = await db_session.get(Shift, shift_id)
    summary = await ShiftService(db_session, AuditService(db_session))._compute_summary(shift, None)
    assert summary.computed_total_piastres == 8750 and summary.manual_total_piastres == 8750
    assert (await AdminShiftRepository(db_session).get_shift_session_totals([shift_id]))[shift_id] == 8750

    # closing the shift without a cash count: the closing cash includes it
    assert (await async_client.post("/ui/operator/shift/end", follow_redirects=False)).status_code == 303
    db_session.expire_all()
    closed = await db_session.get(Shift, shift_id, populate_existing=True)
    assert closed.ended_at is not None and closed.closing_cash_egp == 8750
    # a settlement takes the shift once it is closed
    people, _ = await SettlementService(db_session).compute_parking(cairo_now().date().replace(day=1))
    assert [p.system_piastres for p in people if p.user_id == user_id] == [8750]


@pytest.mark.asyncio
async def test_manual_collection_validation(async_client, db_session, auth_service):
    await _exit_worker(db_session, auth_service, async_client)
    for body, word in (
        ({"amount_egp": "", "note": "سبب"}, "المبلغ"),
        ({"amount_egp": "0", "note": "سبب"}, "المبلغ"),
        ({"amount_egp": "-5", "note": "سبب"}, "المبلغ"),
        ({"amount_egp": "abc", "note": "سبب"}, "المبلغ"),
        ({"amount_egp": "60000", "note": "سبب"}, "كبير"),
        ({"amount_egp": "50", "note": ""}, "سبب"),
        ({"amount_egp": "50", "note": "ab"}, "سبب"),
        ({"amount_egp": "50", "note": "x" * 301}, "طويل"),
    ):
        res = await async_client.post(API, json=body)
        assert res.status_code == 400 and word in res.json()["error"], (body, res.json())
    assert (await db_session.execute(select(ManualCollection))).scalars().all() == []


@pytest.mark.asyncio
async def test_entry_gate_and_no_shift_are_refused(async_client, db_session, auth_service):
    entry = await _user(db_session, auth_service, "entry1", 1)
    db_session.add(Shift(operator_id=entry.id, gate_number=1, started_at=datetime.utcnow(), opening_cash_egp=0))
    await db_session.commit()
    async_client.cookies.set("pgms_token", auth_service.create_access_token(entry.id, entry.role.value))
    assert (await async_client.post(API, json={"amount_egp": "50", "note": "سبب ما"})).status_code == 403
    assert "mc-modal" not in (await async_client.get("/ui/operator/dashboard")).text

    exit_no_shift = await _user(db_session, auth_service, "exit2", 2)
    async_client.cookies.set("pgms_token", auth_service.create_access_token(exit_no_shift.id, exit_no_shift.role.value))
    res = await async_client.post(API, json={"amount_egp": "50", "note": "سبب ما"})
    assert res.status_code == 400 and "وردية" in res.json()["error"]


@pytest.mark.asyncio
async def test_worker_cancels_own_entry_only_while_shift_open(async_client, db_session, auth_service):
    user, shift = await _exit_worker(db_session, auth_service, async_client)
    user_id, shift_id, role = user.id, shift.id, user.role.value
    first = (await async_client.post(API, json={"amount_egp": "500", "note": "خطأ في المبلغ"})).json()["item"]["id"]
    await async_client.post(API, json={"amount_egp": "50", "note": "المبلغ الصحيح"})

    data = (await async_client.post(f"{API}/{first}/cancel")).json()
    assert data["success"] and data["total_piastres"] == 5000
    assert [i["cancelled"] for i in data["items"]] == [False, True]
    db_session.expire_all()
    row = await db_session.get(ManualCollection, first)
    assert row.cancelled_at is not None and row.cancelled_by == user_id   # kept for the admin
    assert (await AdminShiftRepository(db_session).get_shift_session_totals([shift_id]))[shift_id] == 5000

    # another worker cannot cancel it
    other, _ = await _exit_worker(db_session, auth_service, async_client, "exit3")
    second = (await db_session.execute(select(ManualCollection).where(ManualCollection.cancelled_at.is_(None)))).scalar_one()
    assert (await async_client.post(f"{API}/{second.id}/cancel")).status_code == 404

    # after the shift is closed, the worker cannot cancel it either
    async_client.cookies.set("pgms_token", auth_service.create_access_token(user_id, role))
    await async_client.post("/ui/operator/shift/end", follow_redirects=False)
    async_client.cookies.set("pgms_token", auth_service.create_access_token(user_id, role))
    res = await async_client.post(f"{API}/{second.id}/cancel")
    assert res.status_code == 400 and "مغلقة" in res.json()["error"]


@pytest.mark.asyncio
async def test_admin_shift_detail_lists_manual_collections(async_client, db_session, auth_service):
    user, shift = await _exit_worker(db_session, auth_service, async_client)
    shift_id = shift.id
    first = (await async_client.post(API, json={"amount_egp": "40", "note": "غرامة تأخير"})).json()["item"]["id"]
    await async_client.post(API, json={"amount_egp": "15", "note": "إدخال خاطئ"})
    db_session.expire_all()
    wrong = (await db_session.execute(select(ManualCollection).where(ManualCollection.note == "إدخال خاطئ"))).scalar_one()
    await async_client.post(f"{API}/{wrong.id}/cancel")

    admin = await _user(db_session, auth_service, "boss", None, UserRole.ADMIN)
    async_client.cookies.set("pgms_token", auth_service.create_access_token(admin.id, admin.role.value))
    html = (await async_client.get(f"/ui/admin/shifts/{shift_id}")).text
    assert "التحصيل اليدوي في الوردية" in html
    assert "غرامة تأخير" in html and "إدخال خاطئ" in html and "ألغاه العامل" in html
    assert "منها تحصيل يدوي" in html and first

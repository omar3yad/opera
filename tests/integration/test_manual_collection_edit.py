"""The admin corrects a worker's manual collection."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from models.audit_log import AuditLog
from models.manual_collection import ManualCollection
from models.settlement import SETTLEMENT_PARKING, MonthlySettlement
from models.shift import Shift
from models.user import UserRole
from services.audit_service import AuditService
from services.shift_service import ShiftService
from tests.integration.test_manual_collection import API, _exit_worker, _user
from utils.time import cairo_now

EDIT = "/api/v1/admin/manual-collections"


async def _setup(db, auth, client, close):
    user, shift = await _exit_worker(db, auth, client)
    worker_token, shift_id = client.cookies.get("pgms_token"), shift.id
    await client.post(API, json={"amount_egp": "205", "note": "غرامة تأخير"})
    if close:
        await client.post("/ui/operator/shift/end", follow_redirects=False)
    admin = await _user(db, auth, "boss", None, UserRole.ADMIN)
    client.cookies.set("pgms_token", auth.create_access_token(admin.id, admin.role.value))
    admin_id = admin.id
    db.expire_all()
    mc = (await db.execute(select(ManualCollection))).scalar_one()
    return shift_id, mc.id, admin_id, worker_token


async def _state(db, shift_id):
    db.expire_all()
    shift = await db.get(Shift, shift_id)
    return await ShiftService(db, AuditService(db))._compute_summary(shift, shift.closing_cash_egp)


@pytest.mark.asyncio
@pytest.mark.parametrize("close", [False, True])
async def test_edit_changes_the_shift_without_a_false_difference(async_client, db_session, auth_service, close):
    shift_id, mc, _, _ = await _setup(db_session, auth_service, async_client, close)
    res = await async_client.patch(f"{EDIT}/{mc}", json={"amount_egp": "٢٥", "note": "غرامة"})
    assert res.status_code == 200, res.text
    s = await _state(db_session, shift_id)
    assert s.computed_total_piastres == s.manual_total_piastres == 2500
    assert s.discrepancy_piastres == (0 if close else None)
    log = (await db_session.execute(select(AuditLog).where(AuditLog.action == "MANUAL_COLLECTION_EDIT"))).scalar_one()
    assert "20500" in log.payload_before and "2500" in log.payload_after
    html = (await async_client.get(f"/ui/admin/shifts/{shift_id}")).text
    assert "mc-edit-modal" in html and "عدّله عامل boss" in html and "205" in html


@pytest.mark.asyncio
async def test_a_real_cash_count_is_left_alone(async_client, db_session, auth_service):
    shift_id, mc, _, _ = await _setup(db_session, auth_service, async_client, True)
    (await db_session.get(Shift, shift_id)).closing_cash_egp = 20000
    await db_session.commit()
    await async_client.patch(f"{EDIT}/{mc}", json={"amount_egp": "200", "note": "غرامة"})
    assert (await _state(db_session, shift_id)).discrepancy_piastres == 0


@pytest.mark.asyncio
async def test_refusals(async_client, db_session, auth_service):
    shift_id, mc, admin_id, worker_token = await _setup(db_session, auth_service, async_client, True)
    for body in ({"amount_egp": "0", "note": "غرامة"}, {"amount_egp": "nan", "note": "غرامة"},
                 {"amount_egp": "inf", "note": "غرامة"}, {"amount_egp": "10", "note": ""}):
        assert (await async_client.patch(f"{EDIT}/{mc}", json=body)).status_code == 400, body
    assert (await async_client.patch(f"{EDIT}/999", json={"amount_egp": "5", "note": "غرامة"})).status_code == 404

    good = {"amount_egp": "10", "note": "غرامة"}
    admin_token = async_client.cookies.get("pgms_token")
    async_client.cookies.set("pgms_token", worker_token)
    assert (await async_client.patch(f"{EDIT}/{mc}", json=good)).status_code in (401, 403)
    async_client.cookies.set("pgms_token", admin_token)

    # Opened in an earlier month: the settlement of the month it ENDED in locks it.
    (await db_session.get(Shift, shift_id)).started_at -= timedelta(days=40)
    db_session.add(MonthlySettlement(
        kind=SETTLEMENT_PARKING, month=cairo_now().date().replace(day=1), system_total_piastres=20500,
        book_total_piastres=20500, difference_piastres=0, item_count=1, settled_by=admin_id, settled_at=datetime.utcnow(),
        covered_until=datetime.utcnow() + timedelta(minutes=1)))
    await db_session.commit()
    res = await async_client.patch(f"{EDIT}/{mc}", json=good)
    assert res.status_code == 409 and "تسوية" in res.json()["detail"]
    assert (await _state(db_session, shift_id)).manual_total_piastres == 20500

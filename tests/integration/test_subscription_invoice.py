"""Printable A4 receipt of a subscription period."""
import os

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from models.user import User, UserRole
from services.auth_service import AuthService
from tests.integration.test_renewal_form import A, _sub, _world


async def _users(db, auth):
    admin = User(username="boss", full_name="Boss", role=UserRole.ADMIN, is_active=True, hashed_password=auth.hash_password("x1234"))
    clerk = User(username="clerk", full_name="محمد احمد", role=UserRole.SUBSCRIPTIONS, is_active=True, hashed_password=auth.hash_password("x1234"))
    op = User(username="gate", full_name="Gate", role=UserRole.OPERATOR, gate_number=1, is_active=True, hashed_password=auth.hash_password("x1234"))
    db.add_all([admin, clerk, op])
    await db.commit()
    return admin, clerk, op


@pytest.mark.asyncio
async def test_clerk_renews_then_prints_receipt(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    admin, clerk, op = await _users(db_session, auth_service)
    w = await _world(db_session, admin.id)
    old = await _sub(db_session, w, A, -25, 3)
    async_client.cookies.set("pgms_token", auth_service.create_access_token(clerk.id, clerk.role.value))

    r = await async_client.post(f"/api/v1/subscriptions/{old.id}/renew", json={"amount_paid_egp": 1350})
    assert r.status_code == 201, r.text
    new_id = r.json()["data"]["id"]

    r = await async_client.get(f"/ui/admin/subscriptions/{new_id}/invoice")
    assert r.status_code == 200
    html = r.text
    for part in ("/static/logo.png", "garage4u", "إيصال اشتراك", "تجديد اشتراك", f"SUB-{new_id:06d}",
                 "سامي", "R-1", "1,350", "1,500", "خصم", "150", "محمد احمد", "توقيع المشترك",
                 "خدمة المشتركين", "01000858599"):
        assert part in html, part
    if os.environ.get("INVOICE_PREVIEW"):
        open(os.environ["INVOICE_PREVIEW"], "w", encoding="utf-8").write(html)

    # the subscriber page links to it right after the renewal
    r = await async_client.get(f"/ui/admin/subscribers/{w.sub_id}?created=renewed&sub={new_id}")
    assert f"/ui/admin/subscriptions/{new_id}/invoice?print=1" in r.text

    # the admin can print it too; a gate operator can't
    async_client.cookies.set("pgms_token", auth_service.create_access_token(admin.id, admin.role.value))
    assert (await async_client.get(f"/ui/admin/subscriptions/{old.id}/invoice")).status_code == 200
    async_client.cookies.set("pgms_token", auth_service.create_access_token(op.id, op.role.value))
    r = await async_client.get(f"/ui/admin/subscriptions/{new_id}/invoice", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/ui/login")


@pytest.mark.asyncio
async def test_public_receipt_link_for_the_customer(async_client: AsyncClient, db_session: AsyncSession, auth_service: AuthService):
    import re
    admin, clerk, _ = await _users(db_session, auth_service)
    w = await _world(db_session, admin.id)
    w.sub.phone_number = "01012345678"
    await db_session.commit()
    s = await _sub(db_session, w, A, -25, 3)
    sid = s.id

    async_client.cookies.set("pgms_token", auth_service.create_access_token(clerk.id, clerk.role.value))
    html = (await async_client.get(f"/ui/admin/subscriptions/{sid}/invoice")).text
    assert "https://wa.me/201012345678?text=" in html and "01012345678" in html
    assert "opera.garage4u.io" not in html and "المدة" not in html
    path = re.search(r'"(/r/[^"]+)"', html).group(1)

    async_client.cookies.clear()
    r = await async_client.get(path)
    assert r.status_code == 200 and r.headers["x-robots-tag"].startswith("noindex")
    pub = r.text
    if os.environ.get("INVOICE_PUBLIC_PREVIEW"):
        open(os.environ["INVOICE_PUBLIC_PREVIEW"], "w", encoding="utf-8").write(pub)
    for part in ("سامي", "R-1", "1,500", "garage4u", f"SUB-{sid:06d}", "010•••••678", "tel:01000858599"):
        assert part in pub, part
    for hidden in ("01012345678", "wa.me", "رجوع لملف المشترك", "Boss"):
        assert hidden not in pub, hidden

    # a changed number or signature is refused
    other = path.replace(f"/r/{sid}.", f"/r/{sid + 1}.")
    assert (await async_client.get(other)).status_code == 404
    assert (await async_client.get(f"/r/{sid}.AAAAAAAAAAAAAAAA")).status_code == 404
    assert (await async_client.get(f"/r/{sid}")).status_code == 404

"""Opera: admin-managed cameras (off by default), remote edge config, test
captures, and the third (exit) gate.

Own app instance with in-memory SQLite + LocalEventBus, like
test_edge_plate_capture, so nothing touches a real database.
"""
import base64
import json
import time
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.testclient import TestClient

import models  # noqa: F401
from config import Settings, get_settings
from database import Base, get_db
from models.audit_log import AuditLog
from models.camera import CameraSystem, GateCamera
from models.parking_card import CardStatus, ParkingCard
from models.parking_session import ParkingSession
from models.shift import Shift
from models.user import User, UserRole
from routes.edge_ws import router as edge_ws_router
from routes.ui_cameras import router as ui_cameras_router
from routes.ui_operator import router as ui_operator_router
from services.auth_service import AuthService
from services.camera_service import CameraService
from services.edge_hub import EdgeHub
from services.event_bus import LocalEventBus
from utils.jinja import create_jinja2_environment

EDGE_TOKEN = "e" * 40
FAKE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 40
FAKE_JPEG_B64 = base64.b64encode(FAKE_JPEG).decode()


def _build(tmp_path, monkeypatch, token=EDGE_TOKEN):
    settings = Settings(
        DATABASE_URL=f"sqlite+aiosqlite:///{tmp_path}/opera_test.db",
        SECRET_KEY="a" * 32,
        ENVIRONMENT="development",
        EDGE_API_TOKEN=token,
        PLATE_POLL_MAX_WAIT_S=3.0,
        PLATE_IMAGE_DIR=str(tmp_path / "plates"),
    )
    # File DB (not :memory:) so a connection dropped on websocket close keeps the data.
    engine = create_async_engine(settings.DATABASE_URL, connect_args={"check_same_thread": False})
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with factory() as db:
            await CameraService(db, settings).ensure_defaults()
        bus = LocalEventBus()
        hub = EdgeHub(bus, presence_ttl_s=settings.EDGE_PRESENCE_TTL_S)

        async def presence(conn, gates, online):
            async with factory() as db:
                svc = CameraService(db, settings)
                if online:
                    await svc.mark_presence(gates, conn.conn_id, conn.node_id, conn.version)
                else:
                    await svc.clear_presence(gates, conn.conn_id)

        async def config():
            async with factory() as db:
                return await CameraService(db, settings).agent_config()

        hub.presence_hook = presence
        hub.config_provider = config
        app.state.edge_hub = hub
        await hub.start()
        yield
        await hub.stop()
        await bus.stop()
        await engine.dispose()

    async def override_get_db():
        async with factory() as session:
            yield session

    app = FastAPI(lifespan=lifespan)
    app.state.templates = create_jinja2_environment(settings)
    app.include_router(ui_operator_router)
    app.include_router(ui_cameras_router)
    app.include_router(edge_ws_router)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    monkeypatch.setattr("routes.edge_ws.get_settings", lambda: settings)
    monkeypatch.setattr("routes.edge_ws.AsyncSessionLocal", factory)
    monkeypatch.setattr("routes.ui_operator.get_settings", lambda: settings)
    return app, settings, factory


async def _user(factory, settings, username, role, gate, shift=True):
    async with factory() as db:
        user = User(full_name=username, username=username, hashed_password="x", role=role,
                    gate_number=gate, is_active=True)
        db.add(user)
        await db.flush()
        if shift:
            db.add(Shift(operator_id=user.id, gate_number=gate, started_at=datetime.utcnow(), opening_cash_egp=0))
        await db.commit()
        return AuthService(settings).create_access_token(user.id, user.role.value)


@pytest.fixture
def env(tmp_path, monkeypatch):
    app, settings, factory = _build(tmp_path, monkeypatch)
    with TestClient(app) as client:
        call = client.portal.call

        async def seed_cards():
            async with factory() as db:
                db.add_all([ParkingCard(card_code=f"CARD-{i}", status=CardStatus.AVAILABLE) for i in range(1, 6)])
                await db.commit()

        call(seed_cards)
        tokens = {
            "admin": call(_user, factory, settings, "admin", UserRole.ADMIN, None, False),
            "entry": call(_user, factory, settings, "entry", UserRole.OPERATOR, 1),
            "exit2": call(_user, factory, settings, "exit2", UserRole.OPERATOR, 3),
        }

        def as_(who):
            client.cookies.set("pgms_token", tokens[who])
            return client

        async def db_get(fn):
            async with factory() as db:
                return await fn(db)

        yield SimpleNamespace(client=client, as_=as_, db=lambda fn: call(db_get, fn), settings=settings)


def connect_edge(client, remote=True):
    ctx = client.websocket_connect("/ws/edge", headers={"Authorization": f"Bearer {EDGE_TOKEN}"})
    ws = ctx.__enter__()
    ws.send_json({"event": "HELLO", "node_id": "opera-edge", "gates": [], "version": "2.0.0",
                  "remote_config": remote})
    ack = ws.receive_json()
    assert ack["event"] == "HELLO_ACK"
    cfg = ws.receive_json() if remote else None
    return ctx, ws, ack, cfg


def configure_gate(client, gate, enabled=True):
    r = client.post(f"/ui/admin/cameras/{gate}", json={
        "snapshot_url": f"http://192.168.1.10/cam{gate}", "auth_mode": "digest",
        "username": "admin", "password": "s3cret-pass",
    })
    assert r.status_code == 200, r.text
    if enabled:
        assert client.post(f"/ui/admin/cameras/{gate}", json={"enabled": True}).status_code == 200


# --------------------------------------------------------------------- tests

def test_cameras_are_off_by_default_and_entry_still_works(env):
    c = env.as_("entry")
    r = c.post("/ui/operator/api/scan", json={"card_code": "CARD-1"})
    body = r.json()
    assert r.status_code == 200 and body["success"] and body["type"] == "entry"
    assert body["plate_capture"] is None

    sess = env.db(lambda db: _first_session(db))
    assert sess.plate_capture_status is None

    sys_row = env.db(lambda db: db.get(CameraSystem, 1))
    assert sys_row.master_enabled is False
    cams = env.db(lambda db: _all_cams(db))
    assert [(x.gate_number, x.direction, x.enabled) for x in cams] == [
        (1, "ENTRY", False), (2, "EXIT", False), (3, "EXIT", False)]


async def _first_session(db):
    return (await db.execute(select(ParkingSession).limit(1))).scalars().first()


async def _all_cams(db):
    return (await db.execute(select(GateCamera).order_by(GateCamera.gate_number))).scalars().all()


def test_admin_page_and_status_render(env):
    c = env.as_("admin")
    page = c.get("/ui/admin/cameras")
    assert page.status_code == 200
    assert "كاميرا بوابة الدخول" in page.text and "كاميرا بوابة الخروج 2" in page.text
    st = c.get("/ui/admin/cameras/status").json()
    assert st["system"]["master_enabled"] is False
    assert {x["state"] for x in st["cameras"]} == {"NOT_CONFIGURED"}


def test_operator_cannot_reach_camera_admin(env):
    c = env.as_("entry")
    r = c.post("/ui/admin/cameras/system", json={"master_enabled": True}, follow_redirects=False)
    assert r.status_code in (303, 401, 403)
    sys_row = env.db(lambda db: db.get(CameraSystem, 1))
    assert sys_row.master_enabled is False


def test_enable_requires_url_and_validates(env):
    c = env.as_("admin")
    r = c.post("/ui/admin/cameras/1", json={"enabled": True})
    assert r.status_code == 400
    r = c.post("/ui/admin/cameras/1", json={"snapshot_url": "rtsp://bad"})
    assert r.status_code == 400
    r = c.post("/ui/admin/cameras/system", json={"capture_timeout_s": 99})
    assert r.status_code == 400


def test_edge_gets_remote_config_and_live_updates(env):
    c = env.as_("admin")
    ctx, ws, ack, cfg = connect_edge(c)
    try:
        assert ack["gates"] == [1, 2, 3]
        assert cfg["event"] == "CONFIG" and cfg["cameras"] == []

        configure_gate(c, 1, enabled=True)
        # one CONFIG per save (url save + enable)
        ws.receive_json()
        cfg = ws.receive_json()
        cam = cfg["cameras"][0]
        assert cam["gate_id"] == 1 and cam["url"] == "http://192.168.1.10/cam1"
        assert cam["password"] == "s3cret-pass"
        assert cam["enabled"] is False  # master switch still off

        assert c.post("/ui/admin/cameras/system", json={"master_enabled": True}).status_code == 200
        cfg = ws.receive_json()
        assert cfg["master_enabled"] is True and cfg["cameras"][0]["enabled"] is True

        st = c.get("/ui/admin/cameras/status").json()
        assert st["agent"]["node_id"] == "opera-edge"
        assert st["cameras"][0]["state"] == "ONLINE"
        assert st["cameras"][1]["state"] == "NOT_CONFIGURED"
    finally:
        ctx.__exit__(None, None, None)

    # disconnect clears presence (processed asynchronously on the server)
    for _ in range(40):
        st = c.get("/ui/admin/cameras/status").json()
        if st["cameras"][0]["state"] == "OFFLINE":
            break
        time.sleep(0.05)
    assert st["cameras"][0]["state"] == "OFFLINE"


def test_password_never_reaches_audit_log(env):
    c = env.as_("admin")
    configure_gate(c, 2, enabled=False)
    logs = env.db(lambda db: _audit(db))
    assert logs and all("s3cret-pass" not in (l.payload_after or "") + (l.payload_before or "") for l in logs)
    # blank password keeps the stored one
    c.post("/ui/admin/cameras/2", json={"password": ""})
    cam = env.db(lambda db: CameraService(db, env.settings).get_camera(2))
    assert cam.password == "s3cret-pass"


async def _audit(db):
    return (await db.execute(select(AuditLog).where(AuditLog.entity_type == "gate_camera"))).scalars().all()


def test_enabled_entry_camera_triggers_capture(env):
    c = env.as_("admin")
    ctx, ws, _, _ = connect_edge(c)
    try:
        configure_gate(c, 1)
        c.post("/ui/admin/cameras/system", json={"master_enabled": True})
        for _ in range(3):
            ws.receive_json()  # CONFIG pushes

        c = env.as_("entry")
        body = c.post("/ui/operator/api/scan", json={"card_code": "CARD-2"}).json()
        assert body["plate_capture"]["status"] == "PENDING"
        trig = ws.receive_json()
        assert trig["event"] == "TRIGGER_CAPTURE" and trig["gate_id"] == 1 and trig["skip_ocr"] is False

        ws.send_json({"event": "CAPTURE_RESULT", "session_id": trig["session_id"], "gate_id": 1,
                      "capture_type": "entry", "status": "SUCCESS", "plate_number": "ق ص 123",
                      "confidence": 0.8, "image_webp_b64": FAKE_JPEG_B64})
        assert ws.receive_json()["accepted"] is True
        res = c.get(body["plate_capture"]["poll_url"]).json()
        assert res["status"] == "SUCCESS" and res["plate_number"]
    finally:
        ctx.__exit__(None, None, None)


def test_admin_test_capture_roundtrip(env):
    c = env.as_("admin")
    ctx, ws, _, _ = connect_edge(c)
    try:
        configure_gate(c, 3, enabled=False)
        ws.receive_json()
        r = c.post("/ui/admin/cameras/3/test")
        assert r.status_code == 200, r.text
        assert r.json()["test"]["status"] == "PENDING"
        trig = ws.receive_json()
        assert trig["capture_type"] == "test" and trig["gate_id"] == 3 and trig["session_id"] == 0
        assert trig["skip_ocr"] is True  # exit camera: no OCR

        ws.send_json({"event": "CAPTURE_RESULT", "session_id": 0, "gate_id": 3, "capture_type": "test",
                      "status": "SUCCESS", "image_webp_b64": FAKE_JPEG_B64, "timings_ms": {"total": 321.0}})
        assert ws.receive_json()["accepted"] is True

        t = c.get("/ui/admin/cameras/3/test").json()["test"]
        assert t["status"] == "SUCCESS" and t["ms"] == 321.0 and t["image_url"]
        img = c.get(t["image_url"])
        assert img.status_code == 200 and img.content == FAKE_JPEG
    finally:
        ctx.__exit__(None, None, None)


def test_test_capture_needs_online_agent(env):
    c = env.as_("admin")
    configure_gate(c, 1, enabled=False)
    r = c.post("/ui/admin/cameras/1/test")
    assert r.status_code == 400
    assert "غير متصل" in r.json()["error"]


def test_test_result_for_foreign_gate_is_rejected(env):
    c = env.as_("admin")
    ctx, ws, _, _ = connect_edge(c)
    try:
        ws.send_json({"event": "CAPTURE_RESULT", "session_id": 0, "gate_id": 9, "capture_type": "test",
                      "status": "SUCCESS"})
        assert ws.receive_json()["accepted"] is False
        ws.send_json({"event": "CAPTURE_RESULT", "session_id": 0, "capture_type": "entry", "status": "SUCCESS"})
        assert ws.receive_json()["accepted"] is False
    finally:
        ctx.__exit__(None, None, None)


def test_gate3_is_an_exit_gate(env):
    c = env.as_("exit2")
    r = c.get("/ui/operator/entry", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/ui/operator/exit")
    r = c.post("/ui/operator/entry", data={"card_code": "CARD-3"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/ui/operator/exit")

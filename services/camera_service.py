"""Admin-managed gate cameras: policy (should this gate capture?), live status,
configuration pushed to the edge PC, and admin test captures."""
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from models.camera import CameraAuthMode, CameraDirection, CameraSystem, GateCamera
from models.parking_session import ParkingSession, PlateCaptureStatus
from models.shift import Shift
from utils.time import cairo_date_to_utc_end, cairo_date_to_utc_start, cairo_now

logger = logging.getLogger(__name__)

# Opera layout: one entry gate, two exit gates.
DEFAULT_CAMERAS = (
    (1, "كاميرا بوابة الدخول", CameraDirection.ENTRY.value, True),
    (2, "كاميرا بوابة الخروج 1", CameraDirection.EXIT.value, False),
    (3, "كاميرا بوابة الخروج 2", CameraDirection.EXIT.value, False),
)

TEST_PENDING = "PENDING"
TEST_TIMEOUT_GRACE_S = 3.0

STATE_LABELS = {
    "ONLINE": "متصلة وتعمل",
    "OFFLINE": "جهاز الجراج غير متصل",
    "DISABLED": "متوقفة",
    "SYSTEM_OFF": "نظام الكاميرات متوقف",
    "NOT_CONFIGURED": "لم يتم ضبط رابط الكاميرا",
    "NO_TOKEN": "مفتاح الربط غير مضبوط على السيرفر",
}


@dataclass(frozen=True)
class CapturePlan:
    gate_number: int
    timeout_s: float
    run_ocr: bool


class CameraValidationError(ValueError):
    pass


class CameraService:
    def __init__(self, db: AsyncSession, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # ------------------------------------------------------------- loading

    async def ensure_defaults(self) -> None:
        """Create the switch row and the three gate cameras if missing (fresh
        SQLite test DBs are built from metadata, not migrations)."""
        changed = False
        if await self.db.get(CameraSystem, 1) is None:
            self.db.add(CameraSystem(id=1, master_enabled=False, capture_timeout_s=4.0, save_exit_snapshot=True))
            changed = True
        existing = set((await self.db.execute(select(GateCamera.gate_number))).scalars().all())
        for gate, name, direction, ocr in DEFAULT_CAMERAS:
            if gate not in existing:
                self.db.add(GateCamera(gate_number=gate, name=name, direction=direction, run_ocr=ocr,
                                       enabled=False, auth_mode=CameraAuthMode.DIGEST.value))
                changed = True
        if changed:
            await self.db.commit()

    async def get_system(self) -> CameraSystem:
        system = await self.db.get(CameraSystem, 1)
        if system is None:
            await self.ensure_defaults()
            system = await self.db.get(CameraSystem, 1)
        return system

    async def list_cameras(self) -> list[GateCamera]:
        rows = (await self.db.execute(select(GateCamera).order_by(GateCamera.gate_number))).scalars().all()
        if not rows:
            await self.ensure_defaults()
            rows = (await self.db.execute(select(GateCamera).order_by(GateCamera.gate_number))).scalars().all()
        return list(rows)

    async def get_camera(self, gate_number: int) -> GateCamera | None:
        res = await self.db.execute(select(GateCamera).where(GateCamera.gate_number == gate_number).limit(1))
        return res.scalars().first()

    @property
    def token_configured(self) -> bool:
        return bool(self.settings.EDGE_API_TOKEN)

    # -------------------------------------------------------------- policy

    async def capture_plan(self, gate_number: int, direction: CameraDirection) -> CapturePlan | None:
        """None means: do not touch the camera for this gate (the default)."""
        if not self.token_configured:
            return None
        try:
            system = await self.db.get(CameraSystem, 1)
            if system is None or not system.master_enabled:
                return None
            if direction is CameraDirection.EXIT and not system.save_exit_snapshot:
                return None
            cam = await self.get_camera(gate_number)
        except Exception:
            logger.exception("Camera policy lookup failed for gate %s", gate_number)
            return None
        if cam is None or not cam.enabled or not cam.snapshot_url:
            return None
        return CapturePlan(
            gate_number=gate_number,
            timeout_s=float(system.capture_timeout_s or self.settings.PLATE_CAPTURE_TIMEOUT_S),
            run_ocr=bool(cam.run_ocr) and direction is CameraDirection.ENTRY,
        )

    async def timeout_s(self) -> float:
        system = await self.db.get(CameraSystem, 1)
        if system is not None and system.capture_timeout_s:
            return float(system.capture_timeout_s)
        return float(self.settings.PLATE_CAPTURE_TIMEOUT_S)

    # -------------------------------------------------------- edge config

    async def agent_config(self) -> dict:
        """Everything the edge PC needs. Sent over the authenticated socket only."""
        system = await self.get_system()
        cameras = []
        for cam in await self.list_cameras():
            if not cam.snapshot_url:
                continue
            cameras.append({
                "gate_id": cam.gate_number,
                "name": cam.name,
                "direction": cam.direction,
                "enabled": bool(system.master_enabled and cam.enabled),
                "url": cam.snapshot_url,
                "auth": cam.auth_mode,
                "username": cam.username,
                "password": cam.password,
                "run_ocr": bool(cam.run_ocr),
            })
        return {
            "event": "CONFIG",
            "master_enabled": bool(system.master_enabled),
            "capture_timeout_s": float(system.capture_timeout_s),
            "cameras": cameras,
        }

    async def all_gate_numbers(self) -> list[int]:
        return [c.gate_number for c in await self.list_cameras()]

    # ------------------------------------------------------------ presence

    async def mark_presence(self, gates: list[int], conn_id: str, node_id: str, version: str | None) -> None:
        if not gates:
            return
        await self.db.execute(
            update(GateCamera)
            .where(GateCamera.gate_number.in_(gates))
            .values(agent_conn_id=conn_id, agent_node_id=node_id, agent_version=version,
                    last_seen_at=datetime.utcnow())
        )
        await self.db.commit()

    async def clear_presence(self, gates: list[int], conn_id: str) -> None:
        if not gates:
            return
        # Only the connection that owns the row may clear it (a reconnect may
        # already have taken over on another worker).
        await self.db.execute(
            update(GateCamera)
            .where(GateCamera.gate_number.in_(gates), GateCamera.agent_conn_id == conn_id)
            .values(agent_conn_id=None, last_seen_at=None)
        )
        await self.db.commit()

    def is_online(self, cam: GateCamera) -> bool:
        if cam.last_seen_at is None:
            return False
        return datetime.utcnow() - cam.last_seen_at <= timedelta(seconds=self.settings.EDGE_PRESENCE_TTL_S)

    # -------------------------------------------------------------- status

    def camera_state(self, cam: GateCamera, system: CameraSystem) -> str:
        if not self.token_configured:
            return "NO_TOKEN"
        if not cam.snapshot_url:
            return "NOT_CONFIGURED"
        if not system.master_enabled:
            return "SYSTEM_OFF"
        if not cam.enabled:
            return "DISABLED"
        return "ONLINE" if self.is_online(cam) else "OFFLINE"

    async def _today_stats(self, cam: GateCamera) -> dict:
        today = cairo_now().date()
        start, end = cairo_date_to_utc_start(today), cairo_date_to_utc_end(today)
        if cam.direction == CameraDirection.ENTRY.value:
            base = and_(
                ParkingSession.gate_number == cam.gate_number,
                ParkingSession.entry_time >= start,
                ParkingSession.entry_time < end,
                ParkingSession.plate_capture_status.isnot(None),
            )
            total = (await self.db.execute(select(func.count(ParkingSession.id)).where(base))).scalar() or 0
            ok = (await self.db.execute(select(func.count(ParkingSession.id)).where(
                base, ParkingSession.plate_capture_status == PlateCaptureStatus.SUCCESS.value
            ))).scalar() or 0
            last = (await self.db.execute(select(func.max(ParkingSession.plate_captured_at)).where(base))).scalar()
            return {"total": int(total), "success": int(ok), "rate": round(ok * 100 / total) if total else None, "last": last}

        base = and_(
            ParkingSession.exit_shift_id == Shift.id,
            Shift.gate_number == cam.gate_number,
            ParkingSession.exit_time >= start,
            ParkingSession.exit_time < end,
        )
        exits = (await self.db.execute(select(func.count(ParkingSession.id)).where(base))).scalar() or 0
        shots = (await self.db.execute(select(func.count(ParkingSession.id)).where(
            base, ParkingSession.exit_image_path.isnot(None)
        ))).scalar() or 0
        last = (await self.db.execute(select(func.max(ParkingSession.exit_time)).where(
            base, ParkingSession.exit_image_path.isnot(None)
        ))).scalar()
        return {"total": int(exits), "success": int(shots), "rate": round(shots * 100 / exits) if exits else None, "last": last}

    async def overview(self) -> dict:
        system = await self.get_system()
        cams = await self.list_cameras()
        await self._expire_stale_tests(cams)
        views = []
        agent = None
        for cam in cams:
            state = self.camera_state(cam, system)
            online = self.is_online(cam)
            if online and agent is None:
                agent = {"node_id": cam.agent_node_id, "version": cam.agent_version, "last_seen_at": cam.last_seen_at}
            try:
                stats = await self._today_stats(cam)
            except Exception:
                logger.exception("Camera stats failed for gate %s", cam.gate_number)
                stats = {"total": 0, "success": 0, "rate": None, "last": None}
            views.append({"cam": cam, "state": state, "state_label": STATE_LABELS[state],
                          "online": online, "stats": stats})
        return {
            "system": system,
            "cameras": views,
            "agent": agent,
            "token_configured": self.token_configured,
            "active_count": sum(1 for v in views if v["state"] == "ONLINE"),
        }

    # -------------------------------------------------------------- updates

    async def update_system(self, actor_id: int, *, master_enabled: bool | None = None,
                            capture_timeout_s: float | None = None,
                            save_exit_snapshot: bool | None = None) -> CameraSystem:
        system = await self.get_system()
        before = _system_dict(system)
        if master_enabled is not None:
            system.master_enabled = bool(master_enabled)
        if capture_timeout_s is not None:
            if not 1.0 <= capture_timeout_s <= 15.0:
                raise CameraValidationError("مهلة الالتقاط يجب أن تكون بين 1 و 15 ثانية")
            system.capture_timeout_s = float(capture_timeout_s)
        if save_exit_snapshot is not None:
            system.save_exit_snapshot = bool(save_exit_snapshot)
        system.updated_by_id = actor_id
        await self._audit(actor_id, "CAMERA_SYSTEM_UPDATED", "camera_system", 1, before, _system_dict(system))
        await self.db.commit()
        return system

    async def update_camera(self, actor_id: int, gate_number: int, *, name: str | None = None,
                            enabled: bool | None = None, snapshot_url: str | None = None,
                            auth_mode: str | None = None, username: str | None = None,
                            password: str | None = None, clear_password: bool = False,
                            run_ocr: bool | None = None, notes: str | None = None) -> GateCamera:
        cam = await self.get_camera(gate_number)
        if cam is None:
            raise CameraValidationError("الكاميرا غير موجودة")
        before = _camera_dict(cam)
        if name is not None:
            name = name.strip()
            if not name or len(name) > 80:
                raise CameraValidationError("اسم الكاميرا مطلوب (80 حرف كحد أقصى)")
            cam.name = name
        if snapshot_url is not None:
            url = snapshot_url.strip()
            if url and not url.lower().startswith(("http://", "https://")):
                raise CameraValidationError("رابط الكاميرا يجب أن يبدأ بـ http:// أو https://")
            if len(url) > 500:
                raise CameraValidationError("رابط الكاميرا طويل جداً")
            cam.snapshot_url = url or None
        if auth_mode is not None:
            if auth_mode not in {m.value for m in CameraAuthMode}:
                raise CameraValidationError("نوع المصادقة غير صحيح")
            cam.auth_mode = auth_mode
        if username is not None:
            cam.username = username.strip()[:80] or None
        if clear_password:
            cam.password = None
        elif password:  # blank keeps the stored password
            cam.password = password[:200]
        if run_ocr is not None:
            cam.run_ocr = bool(run_ocr)
        if notes is not None:
            cam.notes = notes.strip()[:1000] or None
        if enabled is not None:
            if enabled and not cam.snapshot_url:
                raise CameraValidationError("اضبط رابط الكاميرا أولاً قبل تشغيلها")
            cam.enabled = bool(enabled)
        await self._audit(actor_id, "CAMERA_UPDATED", "gate_camera", cam.id, before, _camera_dict(cam))
        await self.db.commit()
        return cam

    async def _audit(self, actor_id, action, entity_type, entity_id, before, after) -> None:
        try:
            from services.audit_service import AuditService
            await AuditService(self.db).log(actor_id=actor_id, action=action, entity_type=entity_type,
                                            entity_id=entity_id, before=before, after=after)
        except Exception:
            logger.exception("Camera audit log failed")

    # ---------------------------------------------------------------- tests

    async def begin_test(self, gate_number: int) -> GateCamera:
        cam = await self.get_camera(gate_number)
        if cam is None:
            raise CameraValidationError("الكاميرا غير موجودة")
        if not self.token_configured:
            raise CameraValidationError("مفتاح الربط EDGE_API_TOKEN غير مضبوط على السيرفر")
        if not cam.snapshot_url:
            raise CameraValidationError("اضبط رابط الكاميرا أولاً")
        if not self.is_online(cam):
            raise CameraValidationError("جهاز الجراج غير متصل بالسيرفر حالياً")
        cam.last_test_status = TEST_PENDING
        cam.last_test_at = datetime.utcnow()
        cam.last_test_error = None
        cam.last_test_plate = None
        cam.last_test_confidence = None
        cam.last_test_ms = None
        await self.db.commit()
        return cam

    async def fail_test(self, gate_number: int, error: str) -> None:
        await self.db.execute(
            update(GateCamera).where(GateCamera.gate_number == gate_number)
            .values(last_test_status="ERROR", last_test_error=error[:255])
        )
        await self.db.commit()

    async def record_test_result(self, gate_number: int, status: str, plate: str | None,
                                 confidence: float | None, error: str | None,
                                 total_ms: float | None, image_rel_path: str | None) -> None:
        cam = await self.get_camera(gate_number)
        if cam is None:
            return
        old_image = cam.last_test_image_path
        cam.last_test_status = status
        cam.last_test_plate = plate
        cam.last_test_confidence = confidence
        cam.last_test_error = (error or None) if status == "ERROR" else None
        cam.last_test_ms = total_ms
        if image_rel_path:
            cam.last_test_image_path = image_rel_path
        await self.db.commit()
        if image_rel_path and old_image and old_image != image_rel_path:
            self._remove_test_image(old_image)

    async def _expire_stale_tests(self, cams: list[GateCamera]) -> None:
        limit = timedelta(seconds=await self.timeout_s() + TEST_TIMEOUT_GRACE_S)
        changed = False
        for cam in cams:
            if cam.last_test_status == TEST_PENDING and cam.last_test_at and datetime.utcnow() - cam.last_test_at > limit:
                cam.last_test_status = "TIMEOUT"
                cam.last_test_error = "لم يصل رد من جهاز الجراج في الوقت المحدد"
                changed = True
        if changed:
            await self.db.commit()

    async def test_view(self, gate_number: int) -> dict | None:
        cam = await self.get_camera(gate_number)
        if cam is None:
            return None
        await self._expire_stale_tests([cam])
        return {
            "gate": cam.gate_number,
            "status": cam.last_test_status,
            "plate": cam.last_test_plate,
            "confidence": cam.last_test_confidence,
            "error": cam.last_test_error,
            "ms": cam.last_test_ms,
            "at": cam.last_test_at.isoformat() + "Z" if cam.last_test_at else None,
            "image_url": (f"/ui/admin/cameras/{cam.gate_number}/test-image?v={int(cam.last_test_at.timestamp())}"
                          if cam.last_test_image_path and cam.last_test_at else None),
        }

    def _image_root(self) -> str:
        root = self.settings.PLATE_IMAGE_DIR
        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return root if os.path.isabs(root) else os.path.join(app_dir, root)

    def _remove_test_image(self, rel_path: str) -> None:
        try:
            root = os.path.realpath(self._image_root())
            path = os.path.realpath(os.path.join(root, rel_path))
            if os.path.commonpath([root, path]) == root and rel_path.startswith("tests"):
                os.remove(path)
        except OSError:
            pass


def _system_dict(s: CameraSystem) -> dict:
    return {"master_enabled": bool(s.master_enabled), "capture_timeout_s": float(s.capture_timeout_s or 0),
            "save_exit_snapshot": bool(s.save_exit_snapshot)}


def _camera_dict(c: GateCamera) -> dict:
    # Never write the camera password into the audit log.
    return {"gate": c.gate_number, "name": c.name, "enabled": bool(c.enabled), "url": c.snapshot_url,
            "auth": c.auth_mode, "username": c.username, "has_password": bool(c.password),
            "run_ocr": bool(c.run_ocr)}


__all__ = ["CameraService", "CapturePlan", "CameraValidationError", "STATE_LABELS", "DEFAULT_CAMERAS"]

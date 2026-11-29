"""Admin camera management: /ui/admin/cameras."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from config import get_settings
from database import get_db
from models.user import User
from repositories.session_repo import ParkingSessionRepository
from routes.ui_admin import require_admin_ui
from services.camera_service import CameraService, CameraValidationError
from services.plate_capture_service import PlateCaptureService
from utils.jinja import format_cairo_12h

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ui/admin", tags=["ui-admin-cameras"])


def _hub(request: Request):
    return getattr(request.app.state, "edge_hub", None)


async def _push_config(request: Request) -> None:
    hub = _hub(request)
    if hub is None:
        return
    try:
        await hub.broadcast_config()
    except Exception as exc:
        logger.warning("Camera config broadcast failed: %s", exc)


def _fmt(dt) -> str | None:
    return format_cairo_12h(dt) if dt else None


def _overview_json(ov: dict) -> dict:
    system = ov["system"]
    agent = ov["agent"]
    return {
        "system": {
            "master_enabled": bool(system.master_enabled),
            "capture_timeout_s": float(system.capture_timeout_s),
            "save_exit_snapshot": bool(system.save_exit_snapshot),
        },
        "token_configured": ov["token_configured"],
        "active_count": ov["active_count"],
        "agent": ({"node_id": agent["node_id"], "version": agent["version"],
                   "last_seen": _fmt(agent["last_seen_at"])} if agent else None),
        "cameras": [
            {
                "gate": v["cam"].gate_number,
                "state": v["state"],
                "state_label": v["state_label"],
                "online": v["online"],
                "enabled": bool(v["cam"].enabled),
                "stats": {**v["stats"], "last": _fmt(v["stats"]["last"])},
                "test_status": v["cam"].last_test_status,
            }
            for v in ov["cameras"]
        ],
    }


@router.get("/cameras")
async def admin_cameras_page(
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    ov = await CameraService(db, settings).overview()
    return request.app.state.templates.TemplateResponse(
        "admin/cameras.html",
        {"request": request, "user": current_user, "ov": ov, "fmt": _fmt},
    )


@router.get("/cameras/status")
async def admin_cameras_status(
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    return JSONResponse(_overview_json(await CameraService(db, settings).overview()))


@router.post("/cameras/system")
async def admin_cameras_update_system(
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    body = await _json(request)
    try:
        timeout = body.get("capture_timeout_s")
        await CameraService(db, settings).update_system(
            current_user.id,
            master_enabled=_opt_bool(body, "master_enabled"),
            capture_timeout_s=float(timeout) if timeout not in (None, "") else None,
            save_exit_snapshot=_opt_bool(body, "save_exit_snapshot"),
        )
    except (CameraValidationError, ValueError) as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
    await _push_config(request)
    return JSONResponse({"success": True, **_overview_json(await CameraService(db, settings).overview())})


@router.post("/cameras/{gate}")
async def admin_cameras_update_camera(
    gate: int,
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    body = await _json(request)
    try:
        await CameraService(db, settings).update_camera(
            current_user.id, gate,
            name=body.get("name"),
            enabled=_opt_bool(body, "enabled"),
            snapshot_url=body.get("snapshot_url"),
            auth_mode=body.get("auth_mode"),
            username=body.get("username"),
            password=body.get("password") or None,
            clear_password=bool(body.get("clear_password")),
            run_ocr=_opt_bool(body, "run_ocr"),
            notes=body.get("notes"),
        )
    except CameraValidationError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
    await _push_config(request)
    return JSONResponse({"success": True, **_overview_json(await CameraService(db, settings).overview())})


@router.post("/cameras/{gate}/test")
async def admin_cameras_test(
    gate: int,
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    hub = _hub(request)
    svc = CameraService(db, settings)
    try:
        if hub is None:
            raise CameraValidationError("خدمة الكاميرات غير متاحة على السيرفر")
        cam = await svc.begin_test(gate)
        run_ocr = bool(cam.run_ocr)
        await PlateCaptureService(db, settings, await svc.timeout_s()).start_test_capture(gate, hub, run_ocr)
    except CameraValidationError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("Camera test dispatch failed for gate %s", gate)
        await svc.fail_test(gate, "تعذر إرسال أمر الاختبار لجهاز الجراج")
        return JSONResponse({"success": False, "error": "تعذر إرسال أمر الاختبار لجهاز الجراج"}, status_code=500)
    return JSONResponse({"success": True, "test": await svc.test_view(gate)})


@router.get("/cameras/{gate}/test")
async def admin_cameras_test_status(
    gate: int,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    view = await CameraService(db, settings).test_view(gate)
    if view is None:
        return JSONResponse({"success": False, "error": "الكاميرا غير موجودة"}, status_code=404)
    return JSONResponse({"success": True, "test": view})


@router.get("/cameras/{gate}/test-image")
async def admin_cameras_test_image(
    gate: int,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    cam = await CameraService(db, settings).get_camera(gate)
    path = PlateCaptureService(db, settings).resolve_image(cam.last_test_image_path if cam else None)
    if path is None:
        raise HTTPException(status_code=404, detail="لا توجد صورة اختبار")
    return FileResponse(path, media_type=_media_type(path), headers={"Cache-Control": "private, no-cache"})


# Session images (entry plate / exit snapshot) shown on the admin session pages.

@router.get("/sessions/{session_id}/plate-image")
async def admin_session_plate_image(
    session_id: int,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    session = await ParkingSessionRepository(db).get_by_id(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="الجلسة غير موجودة")
    path = PlateCaptureService(db, settings).resolve_image(session.plate_image_path)
    if path is None:
        raise HTTPException(status_code=404, detail="صورة اللوحة غير موجودة")
    return FileResponse(path, media_type=_media_type(path), headers={"Cache-Control": "private, max-age=86400"})


@router.get("/sessions/{session_id}/exit-image")
async def admin_session_exit_image(
    session_id: int,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    session = await ParkingSessionRepository(db).get_by_id(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="الجلسة غير موجودة")
    path = PlateCaptureService(db, settings).resolve_image(session.exit_image_path)
    if path is None:
        raise HTTPException(status_code=404, detail="صورة خروج السيارة غير موجودة")
    return FileResponse(path, media_type=_media_type(path), headers={"Cache-Control": "private, max-age=86400"})


def _media_type(path: str) -> str:
    return "image/jpeg" if path.endswith((".jpg", ".jpeg")) else "image/webp"


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


def _opt_bool(body: dict, key: str) -> bool | None:
    if key not in body or body[key] is None:
        return None
    value = body[key]
    if isinstance(value, str):
        return value.lower() in ("1", "true", "on", "yes")
    return bool(value)


__all__ = ["router"]

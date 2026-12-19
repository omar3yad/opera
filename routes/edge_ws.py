"""WebSocket endpoint the garage edge PC keeps open (it sits behind NAT and
cannot be reached directly, so it dials out to us)."""
import asyncio
import hmac
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from pydantic import ValidationError

from config import get_settings
from database import AsyncSessionLocal
from schemas.edge import CaptureResult, EdgeHello
from services.edge_hub import EdgeConnection, EdgeHub
from services.camera_service import CameraService
from services.plate_capture_service import CaptureRejected, PlateCaptureService

logger = logging.getLogger(__name__)

router = APIRouter(tags=["edge"])

_HELLO_TIMEOUT_S = 5.0


def _authorized(websocket: WebSocket, expected: str | None) -> bool:
    if not expected:
        return False
    header = websocket.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    return hmac.compare_digest(token.strip().encode(), expected.encode())


@router.websocket("/ws/edge")
async def edge_socket(websocket: WebSocket) -> None:
    settings = get_settings()
    hub: EdgeHub | None = getattr(websocket.app.state, "edge_hub", None)

    # Closing before accept() makes Starlette reject the handshake with HTTP 403.
    if hub is None or not _authorized(websocket, settings.EDGE_API_TOKEN):
        logger.warning("Rejected edge connection from %s", websocket.client)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()
    try:
        raw = await asyncio.wait_for(websocket.receive_json(), _HELLO_TIMEOUT_S)
        hello = EdgeHello.model_validate(raw)
    except (asyncio.TimeoutError, ValidationError, ValueError, KeyError, WebSocketDisconnect) as exc:
        logger.warning("Edge handshake failed: %s", exc)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="bad hello")
        return

    gates = list(hello.gates)
    if hello.remote_config:
        try:
            async with AsyncSessionLocal() as db:
                gates = sorted(set(gates) | set(await CameraService(db, settings).all_gate_numbers()))
        except Exception:
            logger.exception("Could not load gate cameras for edge %s", hello.node_id)
    if not gates:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="no gates")
        return

    conn = EdgeConnection(
        websocket=websocket, node_id=hello.node_id, gates=gates,
        version=hello.version, remote_config=hello.remote_config,
    )
    await hub.register(conn)
    try:
        await conn.send_json({"event": "HELLO_ACK", "conn_id": conn.conn_id, "gates": gates})
        logger.info(
            "HELLO_ACK sent to edge %s (version %s) conn=%s gates=%s remote_config=%s",
            conn.node_id, conn.version, conn.conn_id, gates, conn.remote_config,
        )
        await hub.send_config(conn)
        while True:
            message = await websocket.receive_text()
            await _handle_message(conn, hub, settings, message)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("Edge %s connection crashed", conn.node_id)
        await conn.close(status.WS_1011_INTERNAL_ERROR, "server error")
    finally:
        # Shielded: a cancelled socket task must still clear its presence.
        await asyncio.shield(hub.unregister(conn))


async def _handle_message(conn: EdgeConnection, hub: EdgeHub, settings, message: str) -> None:
    try:
        data = json.loads(message)
        event = data.get("event")
    except (ValueError, AttributeError):
        logger.warning("Edge %s sent non-JSON frame", conn.node_id)
        return

    if event == "PING":
        await conn.send_json({"event": "PONG"})
        return
    if event != "CAPTURE_RESULT":
        logger.warning("Edge %s sent unknown event %r", conn.node_id, event)
        return
    logger.info(
        "CAPTURE_RESULT from edge %s session=%s gate=%s type=%s status=%s plate=%r confidence=%s",
        conn.node_id, data.get("session_id"), data.get("gate_id"), data.get("capture_type"),
        data.get("status"), data.get("plate_number"), data.get("confidence"),
    )

    try:
        result = CaptureResult.model_validate(data)
    except ValidationError as exc:
        logger.warning("Edge %s sent invalid result: %s", conn.node_id, exc.errors()[:3])
        await conn.send_json({
            "event": "RESULT_ACK", "session_id": data.get("session_id"),
            "accepted": False, "reason": "invalid payload",
        })
        return

    if result.capture_type == "test":
        await _record_test(conn, settings, result)
        return

    if result.session_id <= 0:
        await conn.send_json({"event": "RESULT_ACK", "session_id": result.session_id,
                              "accepted": False, "reason": "invalid session"})
        return

    accepted, reason = True, None
    try:
        async with AsyncSessionLocal() as db:
            session = await PlateCaptureService(db, settings).record_result(result, conn.gates)
        logger.info(
            "Plate result session=%s status=%s plate=%r timings=%s",
            session.id, session.plate_capture_status, session.plate_number, result.timings_ms,
        )
    except CaptureRejected as exc:
        accepted, reason = False, str(exc)
        logger.info("Edge result for session %s rejected: %s", result.session_id, exc)
    except Exception:
        accepted, reason = False, "server error"
        logger.exception("Failed to store plate result for session %s", result.session_id)

    if accepted:
        try:
            await hub.publish_result(result.session_id)
        except Exception as exc:
            # Waiters still pick it up through their periodic DB re-check.
            logger.warning("Result notify failed for session %s: %s", result.session_id, exc)

    await conn.send_json({
        "event": "RESULT_ACK", "session_id": result.session_id,
        "accepted": accepted, "reason": reason,
    })


async def _record_test(conn: EdgeConnection, settings, result: CaptureResult) -> None:
    gate = result.gate_id
    accepted, reason = True, None
    if gate is None or gate not in conn.gates:
        accepted, reason = False, "unknown gate"
    else:
        try:
            async with AsyncSessionLocal() as db:
                rel_path = await PlateCaptureService(db, settings).store_test_image(gate, result.image_webp_b64)
                plate = PlateCaptureService(db, settings).plate_service.from_camera(result.plate_number or "")[:30] or None
                status_value = result.status
                if status_value == "SUCCESS" and plate is None and result.plate_number is not None:
                    status_value = "NO_PLATE"
                await CameraService(db, settings).record_test_result(
                    gate, status_value, plate, result.confidence, result.error,
                    (result.timings_ms or {}).get("total"), rel_path,
                )
            logger.info("Camera test gate=%s status=%s plate=%r", gate, result.status, result.plate_number)
        except CaptureRejected as exc:
            accepted, reason = False, str(exc)
            async with AsyncSessionLocal() as db:
                await CameraService(db, settings).fail_test(gate, f"صورة غير صالحة: {exc}")
        except Exception:
            accepted, reason = False, "server error"
            logger.exception("Failed to store camera test for gate %s", gate)
    await conn.send_json({"event": "RESULT_ACK", "session_id": 0, "accepted": accepted, "reason": reason})


__all__ = ["router"]

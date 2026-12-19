import asyncio
import os
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Request, HTTPException
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from config import get_settings
from database import engine
from utils.jinja import create_jinja2_environment

logger = logging.getLogger(__name__)
settings = get_settings()

# Edge camera logs (HELLO_ACK, TRIGGER_CAPTURE, CAPTURE_RESULT) at INFO, to
# stderr, which systemd keeps: journalctl -u pgms-opera -f | grep -i edge
_edge_log_handler = logging.StreamHandler()
_edge_log_handler.setFormatter(logging.Formatter("%(asctime)s [%(process)d] %(levelname)s %(name)s: %(message)s"))
for _name in ("routes.edge_ws", "services.edge_hub", "services.plate_capture_service"):
    _edge_logger = logging.getLogger(_name)
    if not _edge_logger.handlers:
        _edge_logger.addHandler(_edge_log_handler)
    _edge_logger.setLevel(logging.INFO)
    _edge_logger.propagate = False

# Initialize Jinja2Templates environment at module-level
templates = create_jinja2_environment(settings)

SUBSCRIPTION_SYNC_SECONDS = 300


async def sync_subscriptions() -> None:
    """Expires subscriptions whose grace days ended and starts the ones due today."""
    try:
        from sqlalchemy import select
        from database import AsyncSessionLocal
        from models.user import User
        from repositories.subscription_repo import SubscriptionRepository
        from repositories.subscription_plan_repo import SubscriptionPlanRepository
        from services.subscription_service import SubscriptionService
        from services.audit_service import AuditService

        async with AsyncSessionLocal() as session:
            sub_repo = SubscriptionRepository(session)
            plan_repo = SubscriptionPlanRepository(session)
            audit_svc = AuditService(session)
            sub_svc = SubscriptionService(
                db=session,
                subscription_repo=sub_repo,
                plan_repo=plan_repo,
                card_service=None,
                audit_service=audit_svc,
            )
            expired_count = await sub_svc.expire_overdue_subscriptions()
            activated_count = await sub_svc.activate_pending_subscriptions()

            first_admin = (await session.execute(
                select(User.id).order_by(User.id.asc()).limit(1)
            )).scalar()
            if first_admin and (expired_count > 0 or activated_count > 0):
                await audit_svc.log(
                    actor_id=first_admin,
                    action="SUBSCRIPTIONS_BULK_EXPIRED",
                    entity_type="system",
                    entity_id=0,
                    before=None,
                    after={
                        "expired_count": expired_count,
                        "activated_count": activated_count,
                    },
                )
                await session.commit()
                logger.info("Subscription sync: %d expired, %d activated", expired_count, activated_count)
    except Exception as e:
        logger.critical("Subscription lifecycle sync failed: %s", e)


# Startup lifespan with database verification and subscription lifecycle management
@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. DB connection check
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        logger.info("Database connection checked and verified successfully.")
    except Exception as e:
        logger.critical("Database connection failed during startup check: %s", str(e))

    # 2. Subscription expiry and pending activation: now, then every few minutes, so
    #    the month rolls over (and grace days end) without a restart.
    await sync_subscriptions()

    async def _keep_subscriptions_synced():
        while True:
            await asyncio.sleep(SUBSCRIPTION_SYNC_SECONDS)
            await sync_subscriptions()

    sync_task = asyncio.create_task(_keep_subscriptions_synced())

    # 3. Edge camera broker. Always started so the admin can see camera status;
    #    nothing is captured until cameras are enabled from /ui/admin/cameras.
    from database import AsyncSessionLocal as _SessionLocal
    from services.event_bus import create_event_bus
    from services.edge_hub import EdgeHub
    from services.camera_service import CameraService

    try:
        async with _SessionLocal() as session:
            await CameraService(session, settings).ensure_defaults()
    except Exception as e:
        logger.error("Camera defaults check failed: %s", e)

    bus = create_event_bus(settings.DATABASE_URL, engine)
    hub = EdgeHub(bus, presence_ttl_s=settings.EDGE_PRESENCE_TTL_S)

    async def _presence_hook(conn, gates, online):
        async with _SessionLocal() as session:
            svc = CameraService(session, settings)
            if online:
                await svc.mark_presence(gates, conn.conn_id, conn.node_id, conn.version)
            else:
                await svc.clear_presence(gates, conn.conn_id)

    async def _config_provider():
        async with _SessionLocal() as session:
            return await CameraService(session, settings).agent_config()

    hub.presence_hook = _presence_hook
    hub.config_provider = _config_provider
    app.state.edge_hub = hub
    await bus.start()
    await hub.start()

    yield

    sync_task.cancel()
    await hub.stop()
    await bus.stop()

app = FastAPI(
    title=settings.APP_NAME,
    docs_url="/docs" if settings.ENVIRONMENT != "production" else None,
    redoc_url="/redoc" if settings.ENVIRONMENT != "production" else None,
    lifespan=lifespan,
)

app.state.templates = templates

# CORS middleware configuration
if settings.ENVIRONMENT == "production" and "*" in settings.CORS_ORIGINS:
    raise RuntimeError("Wildcard CORS origin forbidden in production")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")

# Database availability middleware
@app.middleware("http")
async def db_availability_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") or path.startswith("/ui/"):
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception as e:
            logger.error("Database connection failed during request check: %s", str(e))
            return JSONResponse(
                status_code=503,
                content={
                    "detail": "Database is currently unavailable. Please try again later.",
                    "code": "DATABASE_UNAVAILABLE"
                }
            )
    return await call_next(request)

# Sliding session: while a logged-in screen keeps talking to the server
# (the operator dashboard polls every few seconds), re-issue the token so it
# never expires mid-shift. It still expires after JWT_EXPIRE_HOURS of no activity.
SESSION_REFRESH_AFTER_SECONDS = 30 * 60

@app.middleware("http")
async def sliding_session_middleware(request: Request, call_next):
    response = await call_next(request)
    try:
        token = request.cookies.get("pgms_token")
        if not token or not request.url.path.startswith("/ui/") or response.status_code >= 400:
            return response
        # Login / logout / end-shift set or clear the cookie themselves: leave those alone.
        for name, value in response.raw_headers:
            if name.lower() == b"set-cookie" and value.startswith(b"pgms_token="):
                return response
        from services.auth_service import AuthService, AuthenticationError
        import time
        auth_service = AuthService(settings)
        try:
            payload = auth_service.decode_token(token)
        except AuthenticationError:
            return response
        if time.time() - payload.iat < SESSION_REFRESH_AFTER_SECONDS:
            return response
        new_token = auth_service.create_access_token(int(payload.sub), payload.role)
        response.set_cookie(
            key="pgms_token",
            value=new_token,
            max_age=settings.JWT_EXPIRE_HOURS * 3600,
            httponly=True,
            samesite="strict",
            secure=settings.ENVIRONMENT in ("staging", "production"),
        )
    except Exception as e:
        logger.error("Sliding session refresh failed: %s", str(e))
    return response

# Exception handlers
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if exc.status_code == 303 and exc.headers and "Location" in exc.headers:
        return RedirectResponse(exc.headers["Location"], status_code=303)
    # For UI API requests, return JSON with 401 so frontend knows session expired and can redirect cleanly
    is_api = "/api/" in request.url.path or "application/json" in request.headers.get("accept", "")
    if is_api and exc.status_code in (401, 403):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": "انتهت صلاحية الجلسة، يرجى تسجيل الدخول مجدداً", "code": "SESSION_EXPIRED"},
        )
    if request.url.path.startswith("/ui/admin") and exc.status_code in (401, 403):
        return RedirectResponse(f"/ui/login?next={request.url.path}", status_code=303)
    if request.url.path.startswith("/ui/") and exc.status_code == 401:
        return RedirectResponse("/ui/login", status_code=303)
        
    code = getattr(exc, "code", None)
    if not code and exc.headers:
        code = exc.headers.get("X-Error-Code")
    if not code:
        code = "ERROR"
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "code": code},
    )

@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    logger.error("Unhandled server exception: %s", str(exc), exc_info=True)
    detail = "Internal server error"
    if settings.ENVIRONMENT == "development":
        detail = str(exc)
    return JSONResponse(
        status_code=500,
        content={"detail": detail, "code": "INTERNAL_ERROR"},
    )

# Import routers after templates definition to prevent circular imports
from routes.auth import router as auth_router
from routes.users import router as users_router
from routes.ui_auth import router as ui_auth_router
from routes.cards import router as cards_router
from routes.sessions import router as sessions_router
from routes.shifts import router as shifts_router
from routes.rates import router as rates_router
from routes.ui_operator import router as ui_operator_router
from routes.subscriptions_api import router as subscriptions_api_router
from routes.admin_api import router as admin_api_router
from routes.ui_admin import router as ui_admin_router
from routes.ui_subscriptions import router as ui_subscriptions_router, public_router as public_receipt_router
from routes.edge_ws import router as edge_ws_router
from routes.ui_cameras import router as ui_cameras_router
from routes.ui_settlements import router as ui_settlements_router

# Include routers
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(ui_auth_router)
app.include_router(cards_router)
app.include_router(sessions_router)
app.include_router(shifts_router)
app.include_router(rates_router)
app.include_router(ui_operator_router)
app.include_router(subscriptions_api_router)
app.include_router(admin_api_router)
app.include_router(ui_admin_router)
app.include_router(ui_subscriptions_router)
app.include_router(public_receipt_router)
app.include_router(edge_ws_router)
app.include_router(ui_cameras_router)
app.include_router(ui_settlements_router)

@app.get("/")
async def root_redirect():
    return RedirectResponse("/ui/login", status_code=303)

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    from fastapi.responses import FileResponse, Response
    fav_path = os.path.join(BASE_DIR, "static", "favicon.ico")
    if os.path.exists(fav_path):
        return FileResponse(fav_path, media_type="image/x-icon")
    return Response(status_code=204)

@app.get("/apple-touch-icon.png", include_in_schema=False)
async def apple_touch_icon():
    from fastapi.responses import FileResponse, Response
    icon_path = os.path.join(BASE_DIR, "static", "apple-touch-icon.png")
    if os.path.exists(icon_path):
        return FileResponse(icon_path, media_type="image/png")
    return Response(status_code=204)



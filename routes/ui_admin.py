import asyncio
import json
from datetime import date
from typing import Annotated, Literal, Optional

from pydantic import BeforeValidator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import get_settings
from database import get_db
from models import (
    AuditLog,
    PricingRule,
    SessionStatus,
    Shift,
    User,
    UserRole,
)
from repositories import (
    AdminShiftRepository,
    ParkingSessionRepository,
    PricingRuleRepository,
    ReportRepository,
    ShiftRepository,
    SubscriptionRepository,
    UserRepository,
)
from repositories.manual_collection_repo import ManualCollectionRepository
from services.manual_collection_service import ManualCollectionService
from schemas import ReportFilters, ShiftFilters
from services import (
    AuditService,
    AuthService,
    ReportService,
    ShiftService,
    SubscriptionService,
)
from utils.time import cairo_now
from services.shift_export_service import build_shifts_workbook, describe_filters
from services.occupancy_service import OccupancyService

SHIFT_EXPORT_LIMIT = 5000

router = APIRouter(prefix="/ui/admin", tags=["ui-admin"])


# ---------------------------------------------------------------------------
# Module-level Admin UI Auth Dependency (Redirects to /ui/login on 401/403)
# ---------------------------------------------------------------------------


async def require_admin_ui(
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
) -> User:
    """Enforces admin authorization for UI routes.

    Redirects unauthenticated or non-admin users to
    /ui/login?next={path} with status 303.
    """
    token = request.cookies.get("pgms_token")
    if not token:
        raise HTTPException(
            status_code=303,
            headers={"Location": f"/ui/login?next={request.url.path}"},
        )
    auth_service = AuthService(settings)
    try:
        payload = auth_service.decode_token(token)
        user_id = int(payload.sub)
    except Exception:
        raise HTTPException(
            status_code=303,
            headers={"Location": f"/ui/login?next={request.url.path}"},
        )
    user_repo = UserRepository(db)
    user = await user_repo.get_by_id(user_id)
    if not user or not user.is_active or user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=303,
            headers={"Location": f"/ui/login?next={request.url.path}"},
        )
    return user


# ---------------------------------------------------------------------------
# Task 8.2: Admin Dashboard Page
# ---------------------------------------------------------------------------


@router.get("/dashboard")
async def admin_dashboard(
    request: Request,
    days: int = Query(14),
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    report_repo = ReportRepository(db)
    report_svc = ReportService(db, report_repo)

    today = cairo_now().date()
    admin_shift_repo = AdminShiftRepository(db)
    today_shift_filters = ShiftFilters(start_date=today)
    today_shifts, _ = await admin_shift_repo.get_shifts_filtered(
        today_shift_filters, page=1, size=50
    )

    shift_ids = [s.id for s in today_shifts]
    session_totals = {}
    if shift_ids:
        session_totals = await admin_shift_repo.get_shift_session_totals(shift_ids)

    op_ids = list({s.operator_id for s in today_shifts})
    operator_names = {}
    if op_ids:
        op_res = await db.execute(
            select(User.id, User.full_name).where(User.id.in_(op_ids))
        )
        operator_names = {row.id: row.full_name for row in op_res.fetchall()}

    stats, gates = await asyncio.gather(
        report_svc.get_live_stats(),
        report_svc.get_gate_panel(),
    )
    alerts = await report_svc.get_alert_counts()
    from services.club_service import ClubService
    club_status = await ClubService(db, get_settings()).status()

    sub_stats = None
    try:
        sub_repo = SubscriptionRepository(db)
        sub_svc = SubscriptionService(
            db=db,
            subscription_repo=sub_repo,
            plan_repo=None,
            card_service=None,
            audit_service=None,
        )
        sub_stats = await sub_svc.get_dashboard_stats()
    except Exception:
        pass

    from services.dashboard_service import build_overview
    days = days if days in (7, 14, 30) else 14
    overview = await build_overview(db, days)
    # "<" is escaped so user-controlled text (names, plates) can never close the <script> tag.
    overview_json = json.dumps(overview, ensure_ascii=False).replace("<", "\\u003c")

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/dashboard.html",
        {
            "request": request,
            "user": current_user,
            "overview_json": overview_json,
            "range_days": days,
            "stats": stats,
            "gates": gates,
            "today_shifts": today_shifts,
            "session_totals": session_totals,
            "operator_names": operator_names,
            "long_stay_count": alerts["long_stay"],
            "overdue_shift_count": alerts["overdue_shifts"],
            "sub_stats": sub_stats,
            "club_status": club_status,
        },
    )


# ---------------------------------------------------------------------------
# Task 8.3: Shifts List Page
# ---------------------------------------------------------------------------


def _empty_to_none(v: str | None) -> str | None:
    """Coerce empty-string query params (from HTML forms) to None."""
    if v == "":
        return None
    return v


_OptStr = Annotated[Optional[str], BeforeValidator(_empty_to_none)]


def _default_shift_dates(request: Request, start_date, end_date):
    """Today when the URL carries no dates at all (page just opened).

    Dates the manager cleared in the form arrive as empty params and keep
    meaning "all dates".
    """
    params = request.query_params
    if "start_date" in params or "end_date" in params:
        return start_date, end_date
    today = cairo_now().date().isoformat()
    return today, today


def _parse_shift_filters(
    operator_id, gate_number, status, start_date, end_date, overdue
) -> ShiftFilters:
    try:
        return ShiftFilters(
            operator_id=int(operator_id) if operator_id else None,
            gate_number=int(gate_number) if gate_number else None,
            status=status if status in ("open", "closed") else None,
            start_date=date.fromisoformat(start_date) if start_date else None,
            end_date=date.fromisoformat(end_date) if end_date else None,
            overdue=overdue,
        )
    except (ValueError, TypeError):
        return ShiftFilters()


@router.get("/shifts")
async def admin_shifts_page(
    request: Request,
    operator_id: _OptStr = Query(None),
    gate_number: _OptStr = Query(None),
    status: _OptStr = Query(None),
    start_date: _OptStr = Query(None),
    end_date: _OptStr = Query(None),
    overdue: bool = Query(False),
    page: int = Query(1, ge=1),
    size: int = Query(100, ge=1, le=200),
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    start_date, end_date = _default_shift_dates(request, start_date, end_date)
    filters = _parse_shift_filters(
        operator_id, gate_number, status, start_date, end_date, overdue
    )

    today = cairo_now().date()
    admin_shift_repo = AdminShiftRepository(db)
    shifts, total = await admin_shift_repo.get_shifts_filtered(filters, page, size)

    shift_ids = [s.id for s in shifts]
    session_totals = {}
    if shift_ids:
        session_totals = await admin_shift_repo.get_shift_session_totals(shift_ids)

    op_ids = list({s.operator_id for s in shifts})
    operator_names = {}
    if op_ids:
        op_res = await db.execute(
            select(User.id, User.full_name).where(User.id.in_(op_ids))
        )
        operator_names = {row.id: row.full_name for row in op_res.fetchall()}

    all_operators_res = await db.execute(
        select(User).where(User.is_active.is_(True)).order_by(User.full_name)
    )
    all_operators = all_operators_res.scalars().all()

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/shifts.html",
        {
            "request": request,
            "user": current_user,
            "shifts": shifts,
            "total": total,
            "page": page,
            "size": size,
            "filters": filters,
            "today": today,
            "operator_names": operator_names,
            "session_totals": session_totals,
            "all_operators": all_operators,
        },
    )


@router.get("/shifts/export")
async def admin_shifts_export(
    request: Request,
    operator_id: _OptStr = Query(None),
    gate_number: _OptStr = Query(None),
    status: _OptStr = Query(None),
    start_date: _OptStr = Query(None),
    end_date: _OptStr = Query(None),
    overdue: bool = Query(False),
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    """All shifts matching the page's filters as a printable .xlsx."""
    start_date, end_date = _default_shift_dates(request, start_date, end_date)
    filters = _parse_shift_filters(
        operator_id, gate_number, status, start_date, end_date, overdue
    )
    repo = AdminShiftRepository(db)
    shifts, _ = await repo.get_shifts_filtered(filters, 1, SHIFT_EXPORT_LIMIT)
    ids = [s.id for s in shifts]
    totals = await repo.get_shift_session_totals(ids)
    counts = await repo.get_shift_exit_counts(ids)

    op_ids = {s.operator_id for s in shifts}
    if filters.operator_id:
        op_ids.add(filters.operator_id)
    operator_names = {}
    if op_ids:
        op_res = await db.execute(
            select(User.id, User.full_name).where(User.id.in_(op_ids))
        )
        operator_names = {row.id: row.full_name for row in op_res.fetchall()}

    now = cairo_now()
    content = build_shifts_workbook(
        shifts=shifts,
        totals=totals,
        counts=counts,
        operator_names=operator_names,
        garage_name=get_settings().GARAGE_NAME,
        filter_lines=describe_filters(
            start=filters.start_date,
            end=filters.end_date,
            gate=filters.gate_number,
            operator=operator_names.get(filters.operator_id) if filters.operator_id else None,
            status=filters.status,
            overdue=filters.overdue,
        ),
        printed_by=current_user.full_name or current_user.username,
        printed_at=now,
    )
    if filters.start_date or filters.end_date:
        span = f"{filters.start_date or ''}_{filters.end_date or ''}".strip("_")
    else:
        span = now.strftime("%Y-%m-%d")
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="shifts_{span}.xlsx"'},
    )


# ---------------------------------------------------------------------------
# Task 8.4: Shift Detail Page
# ---------------------------------------------------------------------------


@router.get("/shifts/{shift_id}")
async def admin_shift_detail_page(
    shift_id: int,
    request: Request,
    page: int = Query(1, ge=1),
    size: int = Query(10, ge=1, le=100),
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    shift_repo = ShiftRepository(db)
    shift = await shift_repo.get_by_id(shift_id)
    if not shift:
        return RedirectResponse("/ui/admin/shifts", status_code=303)

    shift_svc = ShiftService(db, AuditService(db))
    summary = await shift_svc._compute_summary(shift, shift.closing_cash_egp)

    session_repo = ParkingSessionRepository(db)
    sessions, total_sessions = await session_repo.get_by_shift(
        shift_id, page=page, size=size
    )

    op_ids = list(
        {s.operator_id for s in sessions if s.operator_id}
        | {s.exit_operator_id for s in sessions if s.exit_operator_id}
    )
    operator_names = {}
    if op_ids:
        op_res = await db.execute(
            select(User.id, User.full_name).where(User.id.in_(op_ids))
        )
        operator_names = {row.id: row.full_name for row in op_res.fetchall()}

    operator = await db.get(User, shift.operator_id)
    manual_collections = await ManualCollectionRepository(db).list_for_shift(shift.id)

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/shift_detail.html",
        {
            "request": request,
            "user": current_user,
            "shift": shift,
            "operator": operator,
            "summary": summary,
            "sessions": sessions,
            "total_sessions": total_sessions,
            "operator_names": operator_names,
            "manual_collections": manual_collections,
            "manual_edits": await ManualCollectionService(db).last_edits([m.id for m in manual_collections]),
            "page": page,
            "size": size,
        },
    )


# ---------------------------------------------------------------------------
# Task 8.5: Sessions List Page
# ---------------------------------------------------------------------------


@router.get("/sessions")
async def admin_sessions_page(
    request: Request,
    start_date: _OptStr = Query(None),
    end_date: _OptStr = Query(None),
    gate_number: _OptStr = Query(None),
    operator_id: _OptStr = Query(None),
    status: _OptStr = Query(None),
    card_code: str | None = Query(None, max_length=50),
    plate_number: str | None = Query(None, max_length=30),
    long_stay: bool = Query(False),
    session_type: _OptStr = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(100, ge=1, le=1000),
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    session_type = session_type.upper() if session_type and session_type.upper() in ("REGULAR", "SUBSCRIBER", "CLUB") else None
    try:
        if status:
            val = status.value if hasattr(status, "value") else str(status)
            if val.startswith("SessionStatus."):
                val = val.split(".", 1)[1]
            parsed_status = SessionStatus(val)
        else:
            parsed_status = None
    except ValueError:
        parsed_status = None

    today = cairo_now().date()
    if long_stay:
        size = 1000   # one page, so "select all" really is all of them
    try:
        filters = ReportFilters(
            start_date=date.fromisoformat(start_date) if start_date else None,
            end_date=date.fromisoformat(end_date) if end_date else None,
            gate_number=int(gate_number) if gate_number else None,
            operator_id=int(operator_id) if operator_id else None,
            status=parsed_status,
            card_code=card_code or None,
            plate_number=plate_number or None,
            long_stay=long_stay,
            session_type=session_type,
        )
    except (ValueError, TypeError):
        filters = ReportFilters()

    report_repo = ReportRepository(db)
    report_svc = ReportService(db, report_repo)
    sessions, total = await report_svc.get_sessions_filtered(filters, page, size)

    op_ids = list(
        {s.operator_id for s in sessions if s.operator_id}
        | {s.exit_operator_id for s in sessions if s.exit_operator_id}
    )
    operator_names = {}
    if op_ids:
        op_res = await db.execute(
            select(User.id, User.full_name).where(User.id.in_(op_ids))
        )
        operator_names = {row.id: row.full_name for row in op_res.fetchall()}

    all_operators_res = await db.execute(
        select(User).where(User.is_active.is_(True)).order_by(User.full_name)
    )
    all_operators = all_operators_res.scalars().all()

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/sessions.html",
        {
            "request": request,
            "user": current_user,
            "sessions": sessions,
            "total": total,
            "page": page,
            "size": size,
            "filters": filters,
            "today": today,
            "operator_names": operator_names,
            "all_operators": all_operators,
        },
    )


# ---------------------------------------------------------------------------
# Task 8.6: Session Detail Page
# ---------------------------------------------------------------------------


@router.get("/sessions/{session_id}")
async def admin_session_detail_page(
    session_id: int,
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    session_repo = ParkingSessionRepository(db)
    session = await session_repo.get_by_id(session_id)
    if not session:
        return RedirectResponse("/ui/admin/sessions", status_code=303)

    logs_result = await db.execute(
        select(AuditLog)
        .where(
            AuditLog.entity_type == "parking_session",
            AuditLog.entity_id == session_id,
        )
        .order_by(AuditLog.created_at.asc())
    )
    audit_logs = logs_result.scalars().all()

    operator = await db.get(User, session.operator_id) if session.operator_id else None
    exit_operator = (
        await db.get(User, session.exit_operator_id)
        if session.exit_operator_id
        else None
    )
    pricing_rule = (
        await db.get(PricingRule, session.pricing_rule_id)
        if session.pricing_rule_id
        else None
    )

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/session_detail.html",
        {
            "request": request,
            "user": current_user,
            "session": session,
            "operator": operator,
            "exit_operator": exit_operator,
            "pricing_rule": pricing_rule,
            "audit_logs": audit_logs,
        },
    )


# ---------------------------------------------------------------------------
# Club members report page
# ---------------------------------------------------------------------------


@router.get("/reports/club")
async def admin_club_report_page(
    request: Request,
    start_date: _OptStr = Query(None),
    end_date: _OptStr = Query(None),
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    from repositories.club_report_repo import ClubReportRepository
    from services.club_service import ClubService

    if not get_settings().CLUB_ENABLED:
        raise HTTPException(status_code=404, detail="Not found")
    today = cairo_now().date()
    try:
        s_date = date.fromisoformat(start_date) if start_date else today
        e_date = date.fromisoformat(end_date) if end_date else today
        if s_date > e_date:
            s_date, e_date = e_date, s_date
    except ValueError:
        s_date = e_date = today

    repo = ClubReportRepository(db)
    kpis = await repo.kpis(s_date, e_date)
    inside = await repo.currently_inside()
    per_day = await repo.per_day(s_date, e_date)
    per_card = await repo.per_card(s_date, e_date)
    club_status = await ClubService(db, get_settings()).status()

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/reports/club.html",
        {
            "request": request,
            "user": current_user,
            "start_date": s_date,
            "end_date": e_date,
            "kpis": kpis,
            "inside": inside,
            "per_day": per_day,
            "per_card": per_card,
            "club_status": club_status,
        },
    )


# ---------------------------------------------------------------------------
# Task 8.7: Revenue Report Page
# ---------------------------------------------------------------------------


@router.get("/reports/revenue")
async def admin_revenue_report_page(
    request: Request,
    start_date: _OptStr = Query(None),
    end_date: _OptStr = Query(None),
    gate_number: _OptStr = Query(None),
    operator_id: _OptStr = Query(None),
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    today = cairo_now().date()
    try:
        s_date = date.fromisoformat(start_date) if start_date else today
        e_date = date.fromisoformat(end_date) if end_date else today
        filters = ReportFilters(
            start_date=s_date,
            end_date=e_date,
            gate_number=int(gate_number) if gate_number else None,
            operator_id=int(operator_id) if operator_id else None,
        )
    except (ValueError, TypeError):
        filters = ReportFilters(start_date=today, end_date=today)

    report_repo = ReportRepository(db)
    report_svc = ReportService(db, report_repo)

    summary, by_gate, by_service_type, by_operator, daily = await asyncio.gather(
        report_svc.get_revenue_summary(filters),
        report_svc.get_revenue_by_gate(filters),
        report_svc.get_revenue_by_service_type(filters),
        report_svc.get_revenue_by_operator(filters),
        report_svc.get_daily_revenue(filters),
    )

    all_operators_res = await db.execute(
        select(User).where(User.is_active.is_(True)).order_by(User.full_name)
    )
    all_operators = list(all_operators_res.scalars().all())

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/reports/revenue.html",
        {
            "request": request,
            "user": current_user,
            "filters": filters,
            "summary": summary,
            "by_gate": by_gate,
            "by_service_type": by_service_type,
            "by_operator": by_operator,
            "daily": daily,
            "all_operators": all_operators,
            "by_operator_json": json.dumps([m.model_dump() for m in by_operator]),
            "all_operators_json": json.dumps([{"id": u.id, "name": u.full_name or u.username} for u in all_operators]),
        },
    )


# ---------------------------------------------------------------------------
# Task 8.8: Standalone A4 Print Report Page
# ---------------------------------------------------------------------------


@router.get("/reports/print")
async def admin_print_report_page(
    request: Request,
    report_type: str = Query(...),
    shift_id: _OptStr = Query(None),
    start_date: _OptStr = Query(None),
    end_date: _OptStr = Query(None),
    gate_number: _OptStr = Query(None),
    operator_id: _OptStr = Query(None),
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
    settings=Depends(get_settings),
):
    if report_type not in ("revenue", "sessions", "shift"):
        raise HTTPException(
            status_code=422,
            detail="Invalid report type",
            headers={"X-Error-Code": "INVALID_REPORT_TYPE"},
        )

    parsed_shift_id = int(shift_id) if shift_id else None
    if report_type == "shift" and parsed_shift_id is None:
        raise HTTPException(
            status_code=422,
            detail="Shift ID is required for shift report",
            headers={"X-Error-Code": "SHIFT_ID_REQUIRED_FOR_PRINT"},
        )

    filters = ReportFilters(
        start_date=date.fromisoformat(start_date) if start_date else None,
        end_date=date.fromisoformat(end_date) if end_date else None,
        gate_number=int(gate_number) if gate_number else None,
        operator_id=int(operator_id) if operator_id else None,
    )

    report_repo = ReportRepository(db)
    report_svc = ReportService(db, report_repo)
    truncated = False
    report_data = {}

    if report_type == "sessions":
        sessions, total = await report_svc.get_sessions_filtered(
            filters, page=1, size=500
        )
        truncated = total > 500
        users_result = await db.execute(select(User.id, User.full_name))
        operator_names = {u.id: u.full_name for u in users_result.fetchall()}
        report_data = {
            "sessions": sessions,
            "total": total,
            "operator_names": operator_names,
        }

    elif report_type == "revenue":
        today = cairo_now().date()
        if not filters.start_date:
            filters.start_date = today
        if not filters.end_date:
            filters.end_date = today
        summary, by_gate, by_service_type, by_operator, daily = await asyncio.gather(
            report_svc.get_revenue_summary(filters),
            report_svc.get_revenue_by_gate(filters),
            report_svc.get_revenue_by_service_type(filters),
            report_svc.get_revenue_by_operator(filters),
            report_svc.get_daily_revenue(filters),
        )
        report_data = {
            "summary": summary,
            "by_gate": by_gate,
            "by_service_type": by_service_type,
            "by_operator": by_operator,
            "daily": daily,
        }

    elif report_type == "shift":
        shift_repo = ShiftRepository(db)
        shift = await shift_repo.get_by_id(shift_id)
        if not shift:
            raise HTTPException(status_code=404, detail="Shift not found")
        shift_svc = ShiftService(db, AuditService(db))
        summary = await shift_svc._compute_summary(shift, shift.closing_cash_egp)
        session_repo = ParkingSessionRepository(db)
        sessions, total = await session_repo.get_by_shift(shift_id, page=1, size=500)
        truncated = total > 500
        operator = await db.get(User, shift.operator_id)
        op_ids = list(
            {s.operator_id for s in sessions if s.operator_id}
            | {s.exit_operator_id for s in sessions if s.exit_operator_id}
        )
        operator_names = {}
        if op_ids:
            op_res = await db.execute(
                select(User.id, User.full_name).where(User.id.in_(op_ids))
            )
            operator_names = {row.id: row.full_name for row in op_res.fetchall()}
        report_data = {
            "shift": shift,
            "operator": operator,
            "summary": summary,
            "sessions": sessions,
            "total_sessions": total,
            "operator_names": operator_names,
        }

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/reports/print.html",
        {
            "request": request,
            "report_type": report_type,
            "data": report_data,
            "filters": filters,
            "generated_at": cairo_now(),
            "garage_name": settings.GARAGE_NAME,
            "truncated": truncated,
        },
    )


# ---------------------------------------------------------------------------
# Task 8.9: Rates Management Page
# ---------------------------------------------------------------------------


@router.get("/rates")
async def admin_rates_page(
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    pricing_repo = PricingRuleRepository(db)
    rules, total = await pricing_repo.get_all(page=1, size=100)
    rules.sort(key=lambda r: r.created_at, reverse=True)
    occupancy = await OccupancyService(db).status()

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/rates.html",
        {
            "request": request,
            "user": current_user,
            "rules": rules,
            "occupancy": occupancy,
        },
    )


# ---------------------------------------------------------------------------
# Task 8.10: Operators Page
# ---------------------------------------------------------------------------


@router.get("/operators")
async def admin_operators_page(
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    user_repo = UserRepository(db)
    users, total = await user_repo.get_all(page=1, size=200)

    operator_data = []
    for u in users:
        active_shift_res = await db.execute(
            select(Shift)
            .where(Shift.operator_id == u.id, Shift.ended_at.is_(None))
            .limit(1)
        )
        active_shift = active_shift_res.scalars().first()

        last_shift_res = await db.execute(
            select(Shift.started_at)
            .where(Shift.operator_id == u.id)
            .order_by(Shift.started_at.desc())
            .limit(1)
        )
        last_shift_date = last_shift_res.scalars().first()

        operator_data.append(
            {
                "user": u,
                "active_shift": active_shift,
                "last_shift_date": last_shift_date,
            }
        )

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/operators.html",
        {
            "request": request,
            "user": current_user,
            "operators": operator_data,
        },
    )


# ---------------------------------------------------------------------------
# Cards Management Page
# ---------------------------------------------------------------------------


@router.get("/cards")
async def admin_cards_page(
    request: Request,
    status: Optional[str] = None,
    search: Optional[str] = None,
    card_type: Optional[str] = None,
    page: int = Query(1, ge=1),
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    from repositories.card_repo import ParkingCardRepository
    from services.club_service import ClubService
    from models.parking_card import CardStatus
    
    card_status = None
    if status:
        try:
            card_status = CardStatus(status.lower())
        except ValueError:
            pass

    card_repo = ParkingCardRepository(db)
    card_type = card_type.upper() if card_type and card_type.upper() in ("REGULAR", "CLUB") else None
    cards, total = await card_repo.get_all(status=card_status, search=search, page=page, size=30, card_type=card_type)
    counts = await card_repo.get_counts()
    club_status = await ClubService(db, get_settings()).status()
    
    total_pages = max(1, (total + 29) // 30)

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/cards.html",
        {
            "request": request,
            "user": current_user,
            "cards": cards,
            "counts": counts,
            "total": total,
            "current_page": page,
            "total_pages": total_pages,
            "selected_status": status or "",
            "selected_card_type": card_type or "",
            "club_status": club_status,
            "search": search or "",
        },
    )


from datetime import date, datetime, timedelta
from typing import Annotated, Optional, List, Dict, Any
from urllib.parse import urlencode
from fastapi import APIRouter, Depends, Query, Request, UploadFile, File, Form, Response, Body, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from pydantic import BeforeValidator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import get_settings
from database import get_db
from dependencies import require_admin, require_subscriptions
from models.user import User, UserRole
from models.parking_card import ParkingCard, CardStatus
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from repositories.subscription_plan_repo import SubscriptionPlanRepository
from repositories.subscriber_repo import SubscriberRepository
from repositories.subscription_repo import SubscriptionRepository
from repositories.card_repo import ParkingCardRepository
from repositories.session_repo import ParkingSessionRepository
from services.plate_service import PlateService
from services.audit_service import AuditService
from services.subscriber_service import SubscriberService
from services.subscription_service import SubscriptionService
from services.card_service import CardService
from services.settlement_service import SettledMonthLockedError, SettlementService
from services.excel_import_service import ExcelImportService
from services.subscriber_export_service import STATE_LABELS, build_subscribers_workbook, subscription_state
from services.subscription_report_export_service import STATUS_LABELS as REPORT_STATUS_LABELS, build_subscriptions_report_workbook
from utils.receipt_link import make_receipt_token, read_receipt_token
from utils.grace import renewal_start
from utils.subscription_price import monthly_price_piastres, period_months
from utils.time import cairo_date_to_utc_end, cairo_date_to_utc_start, cairo_now, parse_month_param


def _empty_to_none(v: str | None) -> str | None:
    """Coerce empty-string query params (from HTML forms) to None."""
    if v == "":
        return None
    return v


_OptStr = Annotated[Optional[str], BeforeValidator(_empty_to_none)]


def _parse_int(v: str | None) -> int | None:
    if not v:
        return None
    try:
        return int(v)
    except (ValueError, TypeError):
        return None


def _parse_subscription_status(v: str | None) -> SubscriptionStatus | None:
    if not v:
        return None
    try:
        return SubscriptionStatus[v.strip().upper()]
    except KeyError:
        return None


router = APIRouter(prefix="/ui/admin", tags=["ui-subscriptions"])


@router.get("/plans")
async def admin_plans_page(
    request: Request,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    plan_repo = SubscriptionPlanRepository(db)
    plans = await plan_repo.get_all(active_only=False)
    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/plans.html",
        {
            "request": request,
            "user": current_user,
            "plans": plans,
        },
    )


_SUBSCRIBERS_PATH = "/ui/admin/subscribers"
_SUBSCRIBERS_EXPORT_LIMIT = 10000
_STATUS_TAB_LABELS = {
    "": "الكل",
    "active": "ساري",
    "expiring": "ينتهي خلال أسبوع",
    "grace": "فترة سماح",
    "expired": "منتهي",
    "no_subscription": "بدون اشتراك",
    "cancelled": "ملغي",
}


async def _filtered_subscribers(
    db: AsyncSession,
    *,
    search: str | None,
    status: str | None,
    plan_id: int | None,
    expiring_days: int | None,
    card_code: str | None,
    page: int,
    size: int,
) -> tuple[list, int, list]:
    """Subscribers matching the list filters, each with its current subscription
    (plan label/price attached). Shared by the page, the Excel file and the print view
    so all three always show the same people."""
    sub_repo = SubscriptionRepository(db)
    subscriber_service = SubscriberService(db, SubscriberRepository(db), PlateService(), AuditService(db))
    subscribers, total = await subscriber_service.get_filtered(
        search=search,
        status_filter=status,
        plan_id=plan_id,
        expiring_days=expiring_days,
        subscription_repo=sub_repo,
        card_code=card_code,
        page=page,
        size=size,
    )
    all_plans = await SubscriptionPlanRepository(db).get_all(active_only=False)
    plans_map = {p.id: p for p in all_plans}
    today = cairo_now().date()
    for sub in subscribers:
        cur = getattr(sub, "active_subscription", None)
        if cur is not None and cur.plan_id in plans_map:
            cur.plan_label = plans_map[cur.plan_id].label
            cur.plan_price = plans_map[cur.plan_id].price_piastres
        sub.state, sub.days_left = subscription_state(sub, today)  # type: ignore[attr-defined]
    return subscribers, total, all_plans


def _subscriber_filter_lines(tab: str, search, card_code, plan_label) -> str:
    parts = [f"الحالة: {_STATUS_TAB_LABELS.get(tab, 'الكل')}"]
    if search:
        parts.append(f"بحث: {search}")
    if card_code:
        parts.append(f"كود الكارت: {card_code}")
    if plan_label:
        parts.append(f"الباقة: {plan_label}")
    return "   —   ".join(parts)


@router.get("/subscribers")
async def admin_subscribers_page(
    request: Request,
    search: _OptStr = Query(None),
    status: _OptStr = Query(None),
    plan_id: _OptStr = Query(None),
    expiring_days: _OptStr = Query(None),
    card_code: _OptStr = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(30, ge=1, le=500),
    current_user: User = Depends(require_subscriptions),
    db: AsyncSession = Depends(get_db),
):
    parsed_plan_id = _parse_int(plan_id)
    parsed_expiring_days = _parse_int(expiring_days)
    search = (search or "").strip()
    card_code = (card_code or "").strip()

    subscribers, total, all_plans = await _filtered_subscribers(
        db,
        search=search or None,
        status=status,
        plan_id=parsed_plan_id,
        expiring_days=parsed_expiring_days,
        card_code=card_code or None,
        page=page,
        size=size,
    )
    active_plans = [p for p in all_plans if p.is_active]

    tab = (status or "").lower() or ("expiring" if parsed_expiring_days is not None else "")
    if tab not in _STATUS_TAB_LABELS:
        tab = ""
    tab_counts = await SubscriberRepository(db).status_counts(
        search=search or None, plan_id=parsed_plan_id, card_code=card_code or None, today=cairo_now().date()
    )

    total_pages = (total + size - 1) // size if total > 0 else 1

    # The subscriptions clerk sees what they collected today (Cairo day).
    my_today = None
    if current_user.role == UserRole.SUBSCRIPTIONS:
        today = cairo_now().date()
        row = (await db.execute(
            select(func.count(Subscription.id), func.coalesce(func.sum(Subscription.amount_paid_piastres), 0))
            .where(Subscription.collected_by == current_user.id,
                   Subscription.status != SubscriptionStatus.CANCELLED,
                   Subscription.paid_at >= cairo_date_to_utc_start(today),
                   Subscription.paid_at < cairo_date_to_utc_end(today))
        )).one()
        my_today = {"count": row[0], "total_piastres": int(row[1]), "date": today}

    # Current filters as URL params. Every link on the page (tabs, pages,
    # Excel, print) is built from this one dict so none forgets a filter.
    current = {
        "search": search,
        "card_code": card_code,
        "status": tab,
        "plan_id": parsed_plan_id or "",
        "expiring_days": parsed_expiring_days if parsed_expiring_days is not None else "",
        "size": size if size != 30 else "",
        "page": page,
    }

    def url_with(_path: str = _SUBSCRIBERS_PATH, **changes) -> str:
        """This page's URL with the current filters, some of them changed.
        Changing anything but the page goes back to page 1."""
        params = {**current, **changes}
        if "page" not in changes:
            params["page"] = 1
        if params.get("page") == 1:
            params["page"] = ""
        query = urlencode({k: v for k, v in params.items() if v not in ("", None)})
        return _path + (f"?{query}" if query else "")

    has_filters = bool(search or card_code or parsed_plan_id)
    selected_plan = next((p for p in all_plans if p.id == parsed_plan_id), None)

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/subscribers.html",
        {
            "request": request,
            "user": current_user,
            "subscribers": subscribers,
            "total": total,
            "page": page,
            "size": size,
            "total_pages": total_pages,
            "plans": active_plans,
            "selected_plan": selected_plan,
            "search": search,
            "card_code": card_code,
            "tab": tab,
            "tab_labels": _STATUS_TAB_LABELS,
            "tab_counts": tab_counts,
            "state_labels": STATE_LABELS,
            "plan_id": parsed_plan_id,
            "expiring_days": parsed_expiring_days,
            "has_filters": has_filters,
            "url_with": url_with,
            "excel_url": url_with(_SUBSCRIBERS_PATH + "/export.xlsx", page="", size=""),
            "print_url": url_with(_SUBSCRIBERS_PATH + "/print", page="", size=""),
            "my_today": my_today,
        },
    )


async def _subscribers_for_export(db, search, status, plan_id, expiring_days, card_code):
    parsed_plan_id = _parse_int(plan_id)
    parsed_expiring_days = _parse_int(expiring_days)
    tab = (status or "").lower() or ("expiring" if parsed_expiring_days is not None else "")
    if tab not in _STATUS_TAB_LABELS:
        tab = ""
    subscribers, total, all_plans = await _filtered_subscribers(
        db,
        search=(search or "").strip() or None,
        status=status,
        plan_id=parsed_plan_id,
        expiring_days=parsed_expiring_days,
        card_code=(card_code or "").strip() or None,
        page=1,
        size=_SUBSCRIBERS_EXPORT_LIMIT,
    )
    plan_label = next((p.label for p in all_plans if p.id == parsed_plan_id), None)
    return subscribers, total, _subscriber_filter_lines(tab, search, card_code, plan_label)


@router.get("/subscribers/export.xlsx")
async def admin_subscribers_excel(
    search: _OptStr = Query(None),
    status: _OptStr = Query(None),
    plan_id: _OptStr = Query(None),
    expiring_days: _OptStr = Query(None),
    card_code: _OptStr = Query(None),
    current_user: User = Depends(require_subscriptions),
    db: AsyncSession = Depends(get_db),
):
    """Every subscriber matching the page's filters (all pages) as an .xlsx file."""
    subscribers, total, filter_lines = await _subscribers_for_export(
        db, search, status, plan_id, expiring_days, card_code
    )
    now = cairo_now()
    content = build_subscribers_workbook(
        subscribers=subscribers,
        today=now.date(),
        garage_name=get_settings().GARAGE_NAME,
        filter_lines=filter_lines,
        printed_by=current_user.full_name or current_user.username,
        printed_at=now,
    )
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="subscribers_{now:%Y-%m-%d}.xlsx"'},
    )


@router.get("/subscribers/print")
async def admin_subscribers_print(
    request: Request,
    search: _OptStr = Query(None),
    status: _OptStr = Query(None),
    plan_id: _OptStr = Query(None),
    expiring_days: _OptStr = Query(None),
    card_code: _OptStr = Query(None),
    current_user: User = Depends(require_subscriptions),
    db: AsyncSession = Depends(get_db),
):
    """Printable list of every subscriber matching the page's filters (all pages)."""
    subscribers, total, filter_lines = await _subscribers_for_export(
        db, search, status, plan_id, expiring_days, card_code
    )
    query = f"?{request.url.query}" if request.url.query else ""
    return request.app.state.templates.TemplateResponse(
        "admin/subscribers_print.html",
        {
            "request": request,
            "user": current_user,
            "subscribers": subscribers,
            "total": total,
            "filter_lines": filter_lines,
            "state_labels": STATE_LABELS,
            "garage_name": get_settings().GARAGE_NAME,
            "printed_at": cairo_now(),
            "back_url": _SUBSCRIBERS_PATH + query,
            "excel_url": _SUBSCRIBERS_PATH + "/export.xlsx" + query,
        },
    )


@router.get("/subscribers/selectable")
async def admin_subscribers_selectable(
    search: _OptStr = Query(None),
    status: _OptStr = Query(None),
    plan_id: _OptStr = Query(None),
    expiring_days: _OptStr = Query(None),
    card_code: _OptStr = Query(None),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Every renewable subscription matching the list filters, across all pages ("select all")."""
    sub_repo = SubscriptionRepository(db)
    subscriber_service = SubscriberService(db, SubscriberRepository(db), PlateService(), AuditService(db))
    subscribers, _ = await subscriber_service.get_filtered(
        search=search,
        status_filter=status,
        plan_id=_parse_int(plan_id),
        expiring_days=_parse_int(expiring_days),
        subscription_repo=sub_repo,
        card_code=card_code,
        page=1,
        size=10000,
    )
    plans_map = {p.id: p for p in await SubscriptionPlanRepository(db).get_all(active_only=False)}
    items = []
    for sub in subscribers:
        cur = getattr(sub, "active_subscription", None)
        if cur is None or cur.status == SubscriptionStatus.CANCELLED:
            continue
        plan = plans_map.get(cur.plan_id)
        price = plan.price_piastres if plan is not None else cur.amount_paid_piastres
        items.append({
            "id": str(cur.id),
            "name": sub.full_name,
            "plate": sub.plate_number or "",
            "plan": plan.label if plan is not None else "اشتراك",
            "price": (price or 0) / 100.0,
            "card": getattr(cur, "card_code", None) or "",
            "status": cur.status.value,
            "endDate": str(cur.end_date) if cur.end_date else "",
        })
    return {"items": items}


async def _subscription_form_context(db: AsyncSession) -> dict:
    """Shared data for the new-subscriber / new-subscription page."""
    plan_repo = SubscriptionPlanRepository(db)
    card_repo = ParkingCardRepository(db)
    plans = [p for p in await plan_repo.get_all(active_only=True)
             if "اشتراك مخصص" not in (p.label or "")]
    cards, _ = await card_repo.get_all(status=CardStatus.AVAILABLE, page=1, size=500)
    users_res = await db.execute(select(User).where(User.is_active == True).order_by(User.full_name))
    return {
        "plans": plans,
        "card_codes": [c.card_code for c in cards if getattr(c, "card_type", "REGULAR") != "CLUB"],
        "operators": list(users_res.scalars().all()),
        # Cairo date: the browser's UTC date is wrong between midnight and 2am.
        "today_iso": cairo_now().date().isoformat(),
    }


@router.get("/subscribers/new")
async def admin_subscriber_new_page(
    request: Request,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    ctx = await _subscription_form_context(db)
    return request.app.state.templates.TemplateResponse(
        "admin/subscription_form.html",
        {"request": request, "user": current_user, "mode": "new", "subscriber": None,
         "prefill": {}, **ctx},
    )


# ---------------------------------------------------------------------------
# Excel Corporate / Bulk Subscribers Import (Must be before {subscriber_id})
# ---------------------------------------------------------------------------


@router.get("/subscribers/import")
@router.get("/subscribers-import")
async def admin_subscribers_import_page(
    request: Request,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    plan_repo = SubscriptionPlanRepository(db)
    active_plans = await plan_repo.get_all(active_only=True)

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/subscribers_import.html",
        {
            "request": request,
            "user": current_user,
            "plans": active_plans,
        },
    )


@router.get("/subscribers/template-excel")
async def download_subscribers_template(
    current_user: User = Depends(require_admin),
):
    content = ExcelImportService.generate_template()
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="subscribers_template.xlsx"'},
    )


@router.post("/subscribers/import-preview")
async def preview_subscribers_import(
    file: UploadFile = File(...),
    default_company: str = Form(""),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    try:
        content = await file.read()
        parsed = ExcelImportService.parse_file(content, file.filename or "upload.xlsx")
        preview_data = await ExcelImportService.preview(parsed, default_company.strip(), db)
        return JSONResponse(
            {
                "success": True,
                "data": preview_data,
                "parsed_rows": parsed,
            }
        )
    except Exception as e:
        return JSONResponse(
            {"success": False, "error": str(e)},
            status_code=400,
        )


@router.post("/subscribers/import-confirm")
async def confirm_subscribers_import(
    payload: Dict[str, Any] = Body(...),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    try:
        rows = payload.get("rows", [])
        if not rows:
            return JSONResponse({"success": False, "error": "لا توجد بيانات للاستيراد"}, status_code=400)

        default_company = (payload.get("default_company") or "").strip()
        plan_id = payload.get("plan_id")
        if plan_id:
            plan_id = int(plan_id)
        update_existing = bool(payload.get("update_existing", True))

        result = await ExcelImportService.execute_import(
            parsed_rows=rows,
            default_company=default_company,
            plan_id=plan_id,
            update_existing=update_existing,
            current_user_id=current_user.id,
            db=db,
        )
        return JSONResponse(result)
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


async def _money_is_settled(db: AsyncSession, sub: Subscription) -> bool:
    try:
        await SettlementService(db).ensure_subscriptions_unlocked([sub])
    except SettledMonthLockedError:
        return True
    return False


@router.get("/subscribers/{subscriber_id}")
async def admin_subscriber_detail_page(
    subscriber_id: int,
    request: Request,
    current_user: User = Depends(require_subscriptions),
    db: AsyncSession = Depends(get_db),
):
    subscriber_repo = SubscriberRepository(db)
    sub_repo = SubscriptionRepository(db)
    plan_repo = SubscriptionPlanRepository(db)
    card_repo = ParkingCardRepository(db)
    session_repo = ParkingSessionRepository(db)

    subscriber = await subscriber_repo.get_by_id(subscriber_id)
    if not subscriber:
        return RedirectResponse("/ui/admin/subscribers", status_code=303)

    active_sub = await sub_repo.get_active_for_subscriber(subscriber_id)
    history = await sub_repo.get_all_by_subscriber(subscriber_id)

    # Attach plan details and card details to active subscription
    active_plan = None
    active_card = None
    if active_sub:
        active_plan = await plan_repo.get_by_id(active_sub.plan_id)
        if active_sub.card_id:
            active_card = await card_repo.get_by_id(active_sub.card_id)

    # Find latest past subscription if no currently active subscription
    latest_sub = None
    latest_plan = None
    latest_card = None
    if not active_sub and history:
        latest_sub = history[0]
        if latest_sub:
            latest_plan = await plan_repo.get_by_id(latest_sub.plan_id)
            if latest_sub.card_id:
                latest_card = await card_repo.get_by_id(latest_sub.card_id)

    # Fetch recent sessions (last 10) for this subscriber
    sub_ids = [s.id for s in history]
    sessions = []
    if current_user.role != UserRole.SUBSCRIPTIONS:  # the clerk's page has no movements table
        sessions, _ = await session_repo.get_by_subscription_ids(sub_ids, page=1, size=10)

    # Also map plans and cards for historical subscriptions
    all_plans = await plan_repo.get_all(active_only=False)
    plans_map = {p.id: p for p in all_plans}

    history_with_plans = []
    for s in history:
        history_with_plans.append({
            "subscription": s,
            "plan": plans_map.get(s.plan_id),
        })

    # The shown subscription's values are edited in place.
    shown = active_sub or latest_sub
    collector = await db.get(User, shown.collected_by) if shown and shown.collected_by else None
    can_edit = current_user.role == UserRole.ADMIN
    can_edit_sub = bool(can_edit and shown and shown.status != SubscriptionStatus.CANCELLED)
    collectors = []
    settled = False
    if can_edit_sub:
        settled = await _money_is_settled(db, shown)
        users = (await db.execute(select(User).where(User.is_active == True).order_by(User.full_name))).scalars().all()
        collectors = [{"id": u.id, "name": u.full_name or u.username} for u in users]
        if collector and all(c["id"] != collector.id for c in collectors):
            collectors.append({"id": collector.id, "name": collector.full_name or collector.username})

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/subscriber_detail.html",
        {
            "can_edit": can_edit,
            "can_edit_sub": can_edit_sub,
            "collector": collector,
            "collectors": collectors,
            "months": period_months(shown.start_date, shown.end_date) if shown else 0,
            "month_price": monthly_price_piastres(shown) if shown else 0,
            "settled": settled,
            "request": request,
            "user": current_user,
            "subscriber": subscriber,
            "active_subscription": active_sub,
            "active_plan": active_plan,
            "active_card": active_card,
            "latest_subscription": latest_sub,
            "latest_plan": latest_plan,
            "latest_card": latest_card,
            "history": history_with_plans,
            "sessions": sessions,
        },
    )


@router.get("/subscribers/{subscriber_id}/subscribe")
async def admin_subscriber_subscribe_page(
    subscriber_id: int,
    request: Request,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    subscriber = await SubscriberRepository(db).get_by_id(subscriber_id)
    if not subscriber:
        return RedirectResponse("/ui/admin/subscribers", status_code=303)

    sub_repo = SubscriptionRepository(db)
    # Someone with a running (or already-paid future) subscription renews instead.
    if await sub_repo.get_active_for_subscriber(subscriber_id):
        return RedirectResponse(f"/ui/admin/subscribers/{subscriber_id}/renew", status_code=303)

    prefill: dict = {}
    latest_sub = await sub_repo.get_latest_for_subscriber(subscriber_id)
    if latest_sub:
        card_obj = await ParkingCardRepository(db).get_by_id(latest_sub.card_id) if latest_sub.card_id else None
        prefill = {
            "card_code": card_obj.card_code if card_obj else "",
            "plan_id": latest_sub.plan_id,
            "amount": monthly_price_piastres(latest_sub) / 100 or None,
        }

    ctx = await _subscription_form_context(db)
    return request.app.state.templates.TemplateResponse(
        "admin/subscription_form.html",
        {"request": request, "user": current_user, "mode": "existing", "subscriber": subscriber,
         "prefill": prefill, **ctx},
    )


@router.get("/subscribers/{subscriber_id}/renew")
async def admin_subscriber_renew_page(
    subscriber_id: int,
    request: Request,
    current_user: User = Depends(require_subscriptions),
    db: AsyncSession = Depends(get_db),
):
    subscriber = await SubscriberRepository(db).get_by_id(subscriber_id)
    if not subscriber:
        return RedirectResponse("/ui/admin/subscribers", status_code=303)

    sub_repo = SubscriptionRepository(db)
    # Always renew from the latest period (it may be an already-paid future one).
    target = await sub_repo.get_latest_for_subscriber(subscriber_id)
    if target is None or target.status == SubscriptionStatus.CANCELLED:
        return RedirectResponse(f"/ui/admin/subscribers/{subscriber_id}/subscribe", status_code=303)

    plan = await SubscriptionPlanRepository(db).get_by_id(target.plan_id)
    card = await ParkingCardRepository(db).get_by_id(target.card_id) if target.card_id else None

    sub_service = SubscriptionService(db, sub_repo, SubscriptionPlanRepository(db), None, None)
    card_problem = await sub_service.renewal_blocker(target)
    if card_problem is None and card is not None and card.status in (CardStatus.LOST, CardStatus.DAMAGED):
        card_problem = f"الكارت {card.card_code} مسجل {'مفقود' if card.status == CardStatus.LOST else 'تالف'}، اختر كارتاً آخر"
    if card is None and card_problem is None:
        card_problem = "لا يوجد كارت مرتبط بهذا الاشتراك، اختر كارتاً"

    today = cairo_now().date()
    renew_start = renewal_start(target, today)
    is_custom = bool(plan and "اشتراك مخصص" in (plan.label or ""))

    ctx = await _subscription_form_context(db)
    if current_user.role == UserRole.SUBSCRIPTIONS:
        ctx["operators"] = [current_user]  # collects the money of their own renewals
    return request.app.state.templates.TemplateResponse(
        "admin/subscription_form.html",
        {
            "request": request, "user": current_user, "mode": "renew", "subscriber": subscriber,
            "subscription": target, "current_plan": plan, "current_card": card,
            "card_problem": card_problem, "renew_start_iso": renew_start.isoformat(),
            "days_left": (target.end_date - today).days,
            "prefill": {
                "plan_id": None if is_custom else target.plan_id,
                "amount": monthly_price_piastres(target) / 100 or None,
                "months": period_months(target.start_date, target.end_date),
                "custom": is_custom,
            },
            **ctx,
        },
    )


@router.get("/subscriptions/{subscription_id}/edit")
async def admin_subscription_edit_page(
    subscription_id: int,
    request: Request,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    sub = await SubscriptionRepository(db).get_by_id(subscription_id)
    if sub is None:
        return RedirectResponse("/ui/admin/subscribers", status_code=303)
    if sub.status == SubscriptionStatus.CANCELLED:
        return RedirectResponse(f"/ui/admin/subscribers/{sub.subscriber_id}", status_code=303)
    settled = await _money_is_settled(db, sub)

    ctx = await _subscription_form_context(db)
    if sub.collected_by and all(u.id != sub.collected_by for u in ctx["operators"]):
        collector = await db.get(User, sub.collected_by)  # no longer active, still the one who took the money
        if collector:
            ctx["operators"].append(collector)
    return request.app.state.templates.TemplateResponse(
        "admin/subscription_form.html",
        {
            "request": request, "user": current_user, "mode": "edit", "subscription": sub,
            "subscriber": await SubscriberRepository(db).get_by_id(sub.subscriber_id),
            "current_card": await ParkingCardRepository(db).get_by_id(sub.card_id),
            "settled": settled, "prefill": {}, "month_price": monthly_price_piastres(sub) / 100,
            "paid_egp": f"{sub.amount_paid_piastres / 100:.2f}".rstrip("0").rstrip("."),
            **ctx,
        },
    )


async def _invoice_context(db: AsyncSession, sub) -> dict:
    sub_repo = SubscriptionRepository(db)
    card = await ParkingCardRepository(db).get_by_id(sub.card_id) if sub.card_id else None
    return {
        "sub": sub,
        "subscriber": await SubscriberRepository(db).get_by_id(sub.subscriber_id),
        "plan": await SubscriptionPlanRepository(db).get_by_id(sub.plan_id),
        "card": card,
        "collector": await db.get(User, sub.collected_by) if sub.collected_by else None,
        "previous": await sub_repo.get_by_id(sub.previous_subscription_id) if sub.previous_subscription_id else None,
        "printed_at": cairo_now(),
        "company_name": get_settings().APP_NAME or "garage4u",
        "contact_name": get_settings().SUBSCRIPTIONS_CONTACT_NAME,
        "contact_phone": get_settings().SUBSCRIPTIONS_CONTACT_PHONE,
    }


def _whatsapp_phone(phone: str | None) -> str:
    """Egyptian mobile 01xxxxxxxxx -> 201xxxxxxxxx for wa.me; empty if unusable."""
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("01"):
        return "2" + digits
    if len(digits) == 12 and digits.startswith("201"):
        return digits
    return ""


@router.get("/subscriptions/{subscription_id}/invoice")
async def subscription_invoice_page(
    subscription_id: int,
    request: Request,
    current_user: User = Depends(require_subscriptions),
    db: AsyncSession = Depends(get_db),
):
    """Printable A4 receipt of one subscription period (new or renewal)."""
    sub = await SubscriptionRepository(db).get_by_id(subscription_id)
    if not sub:
        return RedirectResponse("/ui/admin/subscribers", status_code=303)
    ctx = await _invoice_context(db, sub)
    return request.app.state.templates.TemplateResponse(
        request,
        "admin/subscription_invoice.html",
        {
            **ctx, "user": current_user, "public": False,
            "share_path": "/r/" + make_receipt_token(get_settings().SECRET_KEY, sub.id),
            "wa_phone": _whatsapp_phone(ctx["subscriber"].phone_number if ctx["subscriber"] else None),
        },
    )


# Public receipt link for the customer (no login). The token is signed, so
# receipts can't be guessed by changing the number.
public_router = APIRouter(tags=["public-receipt"])


@public_router.get("/r/{token}")
async def public_subscription_receipt(token: str, request: Request, db: AsyncSession = Depends(get_db)):
    sid = read_receipt_token(get_settings().SECRET_KEY, token)
    sub = await SubscriptionRepository(db).get_by_id(sid) if sid else None
    if not sub:
        return HTMLResponse("<!DOCTYPE html><meta charset=utf-8><p dir=rtl style='font-family:sans-serif;text-align:center;margin-top:20vh'>"
                            "هذا الرابط غير صحيح.</p>", status_code=404)
    ctx = await _invoice_context(db, sub)
    resp = request.app.state.templates.TemplateResponse(
        request, "admin/subscription_invoice.html", {**ctx, "user": None, "public": True})
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@router.get("/subscriptions")
async def admin_subscriptions_legacy_redirect(request: Request):
    """Old "الاشتراكات" page moved to Reports; keep bookmarks working."""
    query = request.url.query
    return RedirectResponse("/ui/admin/reports/subscriptions" + (f"?{query}" if query else ""), status_code=307)


_REPORT_PATH = "/ui/admin/reports/subscriptions"


def _date_presets(today: date) -> list[dict[str, str]]:
    """Quick payment-day ranges shown as buttons above the report."""
    month_start = today.replace(day=1)
    last_month_end = month_start - timedelta(days=1)
    last_month_start = last_month_end.replace(day=1)
    week_start = today - timedelta(days=(today.weekday() + 2) % 7)  # week starts Saturday
    return [
        {"label": "اليوم", "from": today.isoformat(), "to": today.isoformat()},
        {"label": "أمس", "from": (today - timedelta(days=1)).isoformat(), "to": (today - timedelta(days=1)).isoformat()},
        {"label": "هذا الأسبوع", "from": week_start.isoformat(), "to": today.isoformat()},
        {"label": "هذا الشهر", "from": month_start.isoformat(), "to": today.isoformat()},
        {"label": "الشهر الماضي", "from": last_month_start.isoformat(), "to": last_month_end.isoformat()},
    ]


_SORT_LABELS = {"start": "تاريخ البدء", "end": "تاريخ الانتهاء", "amount": "المبلغ", "paid": "يوم الدفع"}


@router.get("/reports/subscriptions/export.xlsx")
async def admin_subscriptions_report_excel(
    status: _OptStr = Query(None),
    plan_id: _OptStr = Query(None),
    operator_id: _OptStr = Query(None),
    q: _OptStr = Query(None),
    kind: _OptStr = Query(None),
    month: _OptStr = Query(None),
    date_from: _OptStr = Query(None),
    date_to: _OptStr = Query(None),
    sort: _OptStr = Query(None),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """The subscriptions report as a formatted, printable .xlsx: every row
    matching the page's filters (all pages), in the page's order."""
    from utils.time import parse_day_range
    parsed_plan_id = _parse_int(plan_id)
    parsed_status = _parse_subscription_status(status)
    parsed_operator_id = _parse_int(operator_id)
    paid_from, paid_to = parse_day_range(date_from, date_to, month)
    sort = SubscriptionRepository.valid_sort(sort)
    kind = kind if kind in ("new", "renewal") else ""
    q = (q or "").strip()

    sub_repo = SubscriptionRepository(db)
    filters = dict(
        status=parsed_status, plan_id=parsed_plan_id, collected_by=parsed_operator_id,
        paid_from=paid_from, paid_to=paid_to, search=q or None, kind=kind or None,
    )
    rows = await sub_repo.get_for_export(sort=sort or None, **filters)
    summary = await sub_repo.get_report_summary(**filters)
    all_plans = await SubscriptionPlanRepository(db).get_all(active_only=False)
    plan_labels = {p.id: p.label or "—" for p in all_plans}

    if paid_from and paid_to:
        period = f"يوم {paid_from}" if paid_from == paid_to else f"من {paid_from} إلى {paid_to}"
    elif paid_from:
        period = f"من {paid_from}"
    elif paid_to:
        period = f"حتى {paid_to}"
    else:
        period = "كل الأيام"
    parts = [f"يوم الدفع: {period}"]
    if parsed_status:
        parts.append(f"الحالة: {REPORT_STATUS_LABELS.get(parsed_status.value, parsed_status.value)}")
    if kind:
        parts.append("النوع: " + ("جديد" if kind == "new" else "تجديد"))
    if parsed_plan_id:
        parts.append(f"الباقة: {plan_labels.get(parsed_plan_id, '—')}")
    if parsed_operator_id:
        op = await db.get(User, parsed_operator_id)
        parts.append(f"المحصل: {(op.full_name or op.username) if op else '—'}")
    if q:
        parts.append(f"بحث: {q}")
    if sort:
        col, _, direction = sort.rpartition("_")
        parts.append(f"الترتيب: {_SORT_LABELS.get(col, col)} ({'تصاعدي' if direction == 'asc' else 'تنازلي'})")

    now = cairo_now()
    # Building a big workbook takes seconds of CPU: do it off the event loop so
    # the gates served by this worker keep answering meanwhile.
    import asyncio
    content = await asyncio.to_thread(
        build_subscriptions_report_workbook,
        rows=rows,
        summary=summary,
        plan_labels=plan_labels,
        garage_name=get_settings().GARAGE_NAME,
        filter_lines="   —   ".join(parts),
        printed_by=current_user.full_name or current_user.username,
        printed_at=now,
    )
    if paid_from or paid_to:
        slug = f"{paid_from or 'start'}_to_{paid_to or 'now'}"
    else:
        slug = "all"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="subscriptions_{slug}_{now:%Y-%m-%d}.xlsx"'},
    )


@router.get("/reports/subscriptions")
async def admin_subscriptions_page(
    request: Request,
    status: _OptStr = Query(None),
    plan_id: _OptStr = Query(None),
    operator_id: _OptStr = Query(None),
    q: _OptStr = Query(None),
    card_code: _OptStr = Query(None),
    kind: _OptStr = Query(None),
    month: _OptStr = Query(None),
    date_from: _OptStr = Query(None),
    date_to: _OptStr = Query(None),
    sort: _OptStr = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(30, ge=1, le=500),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    from urllib.parse import urlencode
    from utils.time import parse_day_range
    parsed_plan_id = _parse_int(plan_id)
    parsed_status = _parse_subscription_status(status)
    parsed_operator_id = _parse_int(operator_id)
    # Filter by payment day (from/to), like the revenue report. An old ?month=
    # link still works: it becomes that month's first and last day.
    paid_from, paid_to = parse_day_range(date_from, date_to, month)
    # Opened with no dates in the link: show from 1 Jan 2026 to today. An empty
    # ?date_from= (the "كل الأيام" link, or clearing the dates) shows every day.
    if not any(k in request.query_params for k in ("date_from", "date_to", "month")):
        paid_from, paid_to = date(2026, 1, 1), cairo_now().date()
    sort = SubscriptionRepository.valid_sort(sort)
    kind = kind if kind in ("new", "renewal") else ""
    # One search box (name / plate / phone / card). Old ?card_code= links
    # still work: the code is used as the search text.
    q = (q or card_code or "").strip()

    sub_repo = SubscriptionRepository(db)
    plan_repo = SubscriptionPlanRepository(db)

    filters = dict(
        status=parsed_status,
        plan_id=parsed_plan_id,
        collected_by=parsed_operator_id,
        paid_from=paid_from,
        paid_to=paid_to,
        search=q or None,
        kind=kind or None,
    )
    subscriptions, total, total_amount = await sub_repo.get_filtered(
        with_amount=True, sort=sort or None, page=page, size=size, **filters,
    )
    total_pages = (total + size - 1) // size if total > 0 else 1
    if page > total_pages:  # a page past the end (typed or stale) shows the last one
        page = total_pages
        subscriptions, total, total_amount = await sub_repo.get_filtered(
            with_amount=True, sort=sort or None, page=page, size=size, **filters,
        )
    summary = await sub_repo.get_report_summary(**filters)

    # All plans and all users, inactive ones too: old subscriptions were sold
    # on plans that are now closed and collected by staff who have left.
    all_plans = await plan_repo.get_all(active_only=False)
    plans_list = sorted(all_plans, key=lambda p: (not p.is_active, p.label or ""))
    plans_map = {p.id: p for p in all_plans}
    for row in summary["plans"]:
        plan = plans_map.get(row["plan_id"])
        row["label"] = plan.label if plan else "—"

    users_res = await db.execute(
        select(User).order_by(User.is_active.desc(), User.full_name)
    )
    operators = list(users_res.scalars().all())

    # Fetch subscribers, cards, and collectors in batch (one query each)
    subscriber_ids = list({s.subscriber_id for s in subscriptions})
    subscribers_map = {}
    if subscriber_ids:
        subs_res = await db.execute(select(Subscriber).where(Subscriber.id.in_(subscriber_ids)))
        subscribers_map = {s.id: s for s in subs_res.scalars().all()}

    card_ids = list({s.card_id for s in subscriptions if s.card_id})
    cards_map = {}
    if card_ids:
        cards_res = await db.execute(select(ParkingCard).where(ParkingCard.id.in_(card_ids)))
        cards_map = {c.id: c for c in cards_res.scalars().all()}

    collector_ids = list({s.collected_by for s in subscriptions if s.collected_by})
    collectors_map = {}
    if collector_ids:
        collectors_res = await db.execute(select(User).where(User.id.in_(collector_ids)))
        collectors_map = {u.id: u for u in collectors_res.scalars().all()}

    enriched_items = [
        {
            "subscription": s,
            "subscriber": subscribers_map.get(s.subscriber_id),
            "plan": plans_map.get(s.plan_id),
            "collector": collectors_map.get(s.collected_by),
            "card": cards_map.get(s.card_id),
            "is_renewal": bool(s.previous_subscription_id or (s.renewal_count or 0) > 0),
        }
        for s in subscriptions
    ]

    # Current filters as URL params. Every link on the page (pages, sorting,
    # quick dates, CSV) is built from this one dict so none forgets a filter.
    current = {
        "q": q,
        "status": parsed_status.value if parsed_status else "",
        "plan_id": parsed_plan_id or "",
        "operator_id": parsed_operator_id or "",
        "kind": kind,
        "date_from": paid_from.isoformat() if paid_from else "",
        "date_to": paid_to.isoformat() if paid_to else "",
        "sort": sort,
        "size": size if size != 30 else "",
        "page": page,
    }

    def url_with(**changes) -> str:
        """This report's URL with the current filters, some of them changed.
        Changing anything but the page goes back to page 1."""
        params = {**current, **changes}
        if "page" not in changes:
            params["page"] = 1
        if params.get("page") == 1:
            params["page"] = ""
        # date_from is always kept (even empty) so a link without dates means
        # "every day", not the default range above.
        query = urlencode({k: v for k, v in params.items() if v not in ("", None) or k == "date_from"})
        return _REPORT_PATH + (f"?{query}" if query else "")

    csv_params = {k: v for k, v in current.items() if k not in ("page", "size") and v not in ("", None)}
    csv_url = "/api/v1/subscriptions/export/csv" + (f"?{urlencode(csv_params)}" if csv_params else "")
    excel_url = _REPORT_PATH + "/export.xlsx" + (f"?{urlencode(csv_params)}" if csv_params else "")
    has_filters = any(current[k] for k in ("q", "status", "plan_id", "operator_id", "kind", "date_from", "date_to"))

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/subscriptions.html",
        {
            "request": request,
            "user": current_user,
            "subscriptions": enriched_items,
            "total": total,
            "total_amount_piastres": total_amount,
            "summary": summary,
            "page": page,
            "size": size,
            "total_pages": total_pages,
            "plans": plans_list,
            "operators": operators,
            "status": current["status"],
            "plan_id": parsed_plan_id,
            "operator_id": parsed_operator_id,
            "q": q,
            "kind": kind,
            "date_from": current["date_from"],
            "date_to": current["date_to"],
            "sort": sort,
            "url_with": url_with,
            "csv_url": csv_url,
            "excel_url": excel_url,
            "has_filters": has_filters,
            "date_presets": _date_presets(cairo_now().date()),
        },
    )


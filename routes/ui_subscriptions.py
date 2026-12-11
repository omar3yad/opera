from datetime import date, datetime, timedelta
from typing import Annotated, Optional, List, Dict, Any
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
from services.excel_import_service import ExcelImportService
from utils.receipt_link import make_receipt_token, read_receipt_token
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

    subscriber_repo = SubscriberRepository(db)
    sub_repo = SubscriptionRepository(db)
    plan_repo = SubscriptionPlanRepository(db)
    audit_svc = AuditService(db)
    subscriber_service = SubscriberService(db, subscriber_repo, PlateService(), audit_svc)

    subscribers, total = await subscriber_service.get_filtered(
        search=search,
        status_filter=status,
        plan_id=parsed_plan_id,
        expiring_days=parsed_expiring_days,
        subscription_repo=sub_repo,
        card_code=card_code,
        page=page,
        size=size,
    )
    all_plans = await plan_repo.get_all(active_only=False)
    plans_map = {p.id: p for p in all_plans}
    active_plans = [p for p in all_plans if p.is_active]

    tab = (status or "").lower() or ("expiring" if parsed_expiring_days is not None else "")
    tab_counts = await subscriber_repo.status_counts(
        search=search, plan_id=parsed_plan_id, card_code=card_code, today=cairo_now().date()
    )
    users_res = await db.execute(
        select(User).where(User.is_active == True).order_by(User.full_name)
    )
    operators = list(users_res.scalars().all())

    # Populate plan_label on active_subscription for template
    for sub in subscribers:
        if getattr(sub, "active_subscription", None) and sub.active_subscription.plan_id in plans_map:
            sub.active_subscription.plan_label = plans_map[sub.active_subscription.plan_id].label
            sub.active_subscription.plan_price = plans_map[sub.active_subscription.plan_id].price_piastres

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
            "search": search or "",
            "card_code": card_code or "",
            "status": status or "",
            "tab": tab,
            "tab_counts": tab_counts,
            "operators": operators,
            "plan_id": parsed_plan_id,
            "expiring_days": parsed_expiring_days,
            "my_today": my_today,
        },
    )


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

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/subscriber_detail.html",
        {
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
            "amount": latest_sub.amount_paid_piastres / 100.0 if latest_sub.amount_paid_piastres else None,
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
        card_problem = f"الكارت {card.card_code} مسجل {'مفقود' if card.status == CardStatus.LOST else 'تالف'}، اختار كارت تاني"
    if card is None and card_problem is None:
        card_problem = "مفيش كارت مربوط بالاشتراك ده، اختار كارت"

    today = cairo_now().date()
    renew_start = target.end_date + timedelta(days=1) if target.end_date >= today else today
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
                "amount": target.amount_paid_piastres / 100.0 if is_custom else None,
                "custom": is_custom,
            },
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
                            "اللينك ده مش صحيح.</p>", status_code=404)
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


@router.get("/reports/subscriptions")
async def admin_subscriptions_page(
    request: Request,
    status: _OptStr = Query(None),
    plan_id: _OptStr = Query(None),
    operator_id: _OptStr = Query(None),
    card_code: _OptStr = Query(None),
    month: _OptStr = Query(None),
    date_from: _OptStr = Query(None),
    date_to: _OptStr = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(30, ge=1, le=500),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    from utils.time import parse_day_range
    parsed_plan_id = _parse_int(plan_id)
    parsed_status = _parse_subscription_status(status)
    parsed_operator_id = _parse_int(operator_id)
    # Filter by payment day (from/to), like the revenue report. An old ?month=
    # link still works: it becomes that month's first and last day.
    paid_from, paid_to = parse_day_range(date_from, date_to, month)

    sub_repo = SubscriptionRepository(db)
    plan_repo = SubscriptionPlanRepository(db)
    subscriber_repo = SubscriberRepository(db)

    subscriptions, total, total_amount = await sub_repo.get_filtered(
        with_amount=True,
        status=parsed_status,
        plan_id=parsed_plan_id,
        card_code=card_code,
        collected_by=parsed_operator_id,
        paid_from=paid_from,
        paid_to=paid_to,
        page=page,
        size=size,
    )

    all_plans = await plan_repo.get_all(active_only=False)
    active_plans = [p for p in all_plans if p.is_active]
    plans_map = {p.id: p for p in all_plans}

    users_res = await db.execute(
        select(User).where(User.is_active == True).order_by(User.full_name)
    )
    operators = list(users_res.scalars().all())

    # Fetch subscribers, cards, and collectors in batch
    subscriber_ids = list({s.subscriber_id for s in subscriptions})
    subscribers_map = {}
    for sid in subscriber_ids:
        sub = await subscriber_repo.get_by_id(sid)
        if sub:
            subscribers_map[sid] = sub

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

    enriched_items = []
    for s in subscriptions:
        sub_obj = subscribers_map.get(s.subscriber_id)
        plan_obj = plans_map.get(s.plan_id)
        collector_obj = collectors_map.get(s.collected_by)
        card_obj = cards_map.get(s.card_id)
        enriched_items.append({
            "subscription": s,
            "subscriber": sub_obj,
            "plan": plan_obj,
            "collector": collector_obj,
            "card": card_obj,
        })

    total_pages = (total + size - 1) // size if total > 0 else 1

    templates = request.app.state.templates
    return templates.TemplateResponse(
        "admin/subscriptions.html",
        {
            "request": request,
            "user": current_user,
            "subscriptions": enriched_items,
            "total": total,
            "total_amount_piastres": total_amount,
            "page": page,
            "size": size,
            "total_pages": total_pages,
            "plans": active_plans,
            "status": parsed_status.value if parsed_status else "",
            "plan_id": parsed_plan_id,
            "card_code": card_code or "",
            "operators": operators,
            "operator_id": parsed_operator_id,
            "date_from": paid_from.isoformat() if paid_from else "",
            "date_to": paid_to.isoformat() if paid_to else "",
        },
    )


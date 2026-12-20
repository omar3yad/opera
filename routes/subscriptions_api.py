from dependencies import require_operator
from datetime import date
from typing import Annotated, Optional, Any
from fastapi import APIRouter, Depends, Query, HTTPException, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BeforeValidator
from sqlalchemy import select, case
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from dependencies import require_admin, require_any_role, require_subscriptions
from models.user import User, UserRole
from models.subscription import SubscriptionStatus, Subscription
from models.subscriber import Subscriber
from models.parking_card import ParkingCard
from models.subscription_plan import SubscriptionPlan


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
from repositories.subscription_plan_repo import SubscriptionPlanRepository
from repositories.subscriber_repo import SubscriberRepository
from repositories.subscription_repo import SubscriptionRepository
from repositories.card_repo import ParkingCardRepository
from services.subscription_plan_service import SubscriptionPlanService
from services.subscriber_service import SubscriberService
from services.subscription_service import SubscriptionService
from services.card_service import CardService
from services.audit_service import AuditService
from services.plate_service import PlateService
from services.report_service import ReportService
from utils.time import parse_month_param
from utils.csv_export import generate_subscriptions_csv
from schemas.common import PaginatedResponse
from schemas.subscriptions import (
    PlanCreate,
    PlanUpdate,
    PlanResponse,
    SubscriberCreate,
    SubscriberOnboard,
    SubscriberUpdate,
    SubscriberResponse,
    SubscriptionCreate,
    SubscriptionRenew,
    SubscriptionRenewRequest,
    SubscriptionUpdate,
    BulkRenewRequest,
    SubscriptionCancel,
    SubscriptionCancelRequest,
    SubscriptionResponse,
    SubscriptionRevenueSummary,
    SubscriptionDashboardStats,
)
from services.exceptions import (
    PlanNotFoundError,
    PlanNotActiveError,
    PlanLabelAlreadyExistsError,
    SubscriberNotFoundError,
    SubscriberPlateAlreadyExistsError,
    SubscriptionNotFoundError,
    SubscriptionNotActiveError,
    SubscriberAlreadyHasActiveSubscriptionError,
    CardNotAvailableError,
    CardNotFoundError,
    InvalidSubscriptionPeriodError,
)
from models.parking_card import CardStatus
from services.subscriber_onboarding import onboard_subscriber

from services.settlement_service import SettledMonthLockedError

router = APIRouter(prefix="/api/v1/subscriptions", tags=["subscriptions"])


# ----------------------------------------------------
# 8a — Subscription Plans API
# ----------------------------------------------------

@router.post("/plans", status_code=status.HTTP_201_CREATED)
async def create_plan(
    data: PlanCreate,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    plan_repo = SubscriptionPlanRepository(db)
    audit_service = AuditService(db)
    plan_service = SubscriptionPlanService(db, plan_repo, audit_service)

    try:
        plan = await plan_service.create_plan(data, current_user.id)
    except PlanLabelAlreadyExistsError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=e.message,
            headers={"X-Error-Code": "PLAN_LABEL_ALREADY_EXISTS"},
        )

    return {"data": PlanResponse.model_validate(plan).model_dump(mode="json")}


@router.get("/plans")
async def get_plans(
    active_only: bool = False,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    plan_repo = SubscriptionPlanRepository(db)
    plans = await plan_repo.get_all(active_only=active_only)
    return {"data": [PlanResponse.model_validate(p).model_dump(mode="json") for p in plans]}


@router.get("/plans/active")
async def get_active_plans(
    current_user: User = Depends(require_any_role),
    db: AsyncSession = Depends(get_db),
):
    plan_repo = SubscriptionPlanRepository(db)
    plans = await plan_repo.get_all(active_only=True)
    return {"data": [PlanResponse.model_validate(p).model_dump(mode="json") for p in plans]}


@router.patch("/plans/{plan_id}")
async def update_plan(
    plan_id: int,
    data: PlanUpdate,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    plan_repo = SubscriptionPlanRepository(db)
    audit_service = AuditService(db)
    plan_service = SubscriptionPlanService(db, plan_repo, audit_service)

    try:
        plan = await plan_service.update_plan(plan_id, data, current_user.id)
    except PlanNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=e.message,
            headers={"X-Error-Code": "PLAN_NOT_FOUND"},
        )
    except PlanLabelAlreadyExistsError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=e.message,
            headers={"X-Error-Code": "PLAN_LABEL_ALREADY_EXISTS"},
        )

    return {"data": PlanResponse.model_validate(plan).model_dump(mode="json")}


@router.patch("/plans/{plan_id}/deactivate")
async def deactivate_plan(
    plan_id: int,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    plan_repo = SubscriptionPlanRepository(db)
    audit_service = AuditService(db)
    plan_service = SubscriptionPlanService(db, plan_repo, audit_service)

    try:
        plan = await plan_service.deactivate_plan(plan_id, current_user.id)
    except PlanNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=e.message,
            headers={"X-Error-Code": "PLAN_NOT_FOUND"},
        )

    return {"data": PlanResponse.model_validate(plan).model_dump(mode="json")}


# ----------------------------------------------------
# 8b — Subscribers API
# ----------------------------------------------------

@router.post("/subscribers", status_code=status.HTTP_201_CREATED)
async def create_subscriber(
    data: SubscriberCreate,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    subscriber_repo = SubscriberRepository(db)
    audit_service = AuditService(db)
    subscriber_service = SubscriberService(db, subscriber_repo, PlateService(), audit_service)

    try:
        subscriber = await subscriber_service.create_subscriber(data, current_user.id)
    except SubscriberPlateAlreadyExistsError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=e.message,
            headers={"X-Error-Code": "SUBSCRIBER_PLATE_ALREADY_EXISTS",
                     "X-Subscriber-Id": str(e.subscriber_id or "")},
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    return {"data": SubscriberResponse.model_validate(subscriber).model_dump(mode="json")}


# Errors the new-subscriber form can show next to the right field.
_ONBOARD_ERRORS = (
    (SubscriberPlateAlreadyExistsError, 409, "plate"),
    (CardNotFoundError, 404, "card"),
    (CardNotAvailableError, 409, "card"),
    (PlanNotFoundError, 404, "plan"),
    (PlanNotActiveError, 409, "plan"),
    (InvalidSubscriptionPeriodError, 422, "period"),
    (SubscriberAlreadyHasActiveSubscriptionError, 409, None),
    (SubscriberNotFoundError, 404, None),
)


@router.post("/onboard", status_code=status.HTTP_201_CREATED)
async def onboard_new_subscriber(
    data: SubscriberOnboard,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """New subscriber + first subscription in one transaction."""
    try:
        subscriber, subscription = await onboard_subscriber(db, data, current_user.id)
    except tuple(e for e, _, _ in _ONBOARD_ERRORS) as exc:
        for cls, code, field in _ONBOARD_ERRORS:
            if isinstance(exc, cls):
                extra = {}
                if isinstance(exc, SubscriberPlateAlreadyExistsError) and exc.subscriber_id:
                    extra["subscriber_id"] = exc.subscriber_id
                return JSONResponse(status_code=code, content={
                    "detail": getattr(exc, "message", str(exc)), "field": field, **extra})
        raise
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"detail": str(exc), "field": "plate"})
    return {"data": {"subscriber_id": subscriber.id, "subscription_id": subscription.id,
                     "status": subscription.status.value}}


@router.get("/lookup/plate")
async def lookup_plate(
    plate: str = Query("", max_length=40),
    current_user: User = Depends(require_subscriptions),
    db: AsyncSession = Depends(get_db),
):
    """Live duplicate check for the plate field."""
    normalized = PlateService().normalize(plate)
    existing = await SubscriberRepository(db).get_by_plate_compact(normalized) if normalized else None
    if existing is None:
        return {"exists": False, "normalized": normalized}
    return {"exists": True, "normalized": normalized,
            "subscriber": {"id": existing.id, "full_name": existing.full_name, "plate_number": existing.plate_number}}


@router.get("/lookup/card")
async def lookup_card(
    code: str = Query("", max_length=50),
    current_user: User = Depends(require_subscriptions),
    db: AsyncSession = Depends(get_db),
):
    """Live availability check for the card field (same rules as creating a subscription)."""
    code = code.strip()
    if not code:
        return {"ok": False, "state": "empty", "message": ""}
    card = (await db.execute(select(ParkingCard).where(ParkingCard.card_code == code).limit(1))).scalars().first()
    if card is None:
        return {"ok": False, "state": "not_found", "message": "هذا الكارت غير مسجل في النظام. أضفه أولاً من صفحة الكروت."}
    if card.card_type == "CLUB":
        return {"ok": False, "state": "club", "message": "هذا كارت جيم، ولا يمكن ربطه باشتراك."}
    holder = (await db.execute(
        select(Subscriber.id, Subscriber.full_name)
        .join(Subscription, Subscription.subscriber_id == Subscriber.id)
        .where(Subscription.card_id == card.id,
               Subscription.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING]))
        .limit(1)
    )).first()
    if holder is not None:
        return {"ok": False, "state": "taken", "message": f"هذا الكارت مع المشترك «{holder.full_name}».",
                "subscriber_id": holder.id}
    if card.status == CardStatus.IN_USE:
        return {"ok": False, "state": "inside", "message": "هذا الكارت مستخدم حالياً (سيارة داخل الجراج به)."}
    if card.status != CardStatus.AVAILABLE:
        label = {"lost": "مفقود", "damaged": "تالف"}.get(card.status.value, card.status.value)
        return {"ok": False, "state": card.status.value, "message": f"حالة هذا الكارت: {label}."}
    return {"ok": True, "state": "available", "message": "الكارت متاح", "card_code": card.card_code}


@router.get("/subscribers", response_model=PaginatedResponse[SubscriberResponse])
async def get_subscribers(
    search: _OptStr = Query(None),
    status: _OptStr = Query(None),
    plan_id: _OptStr = Query(None),
    expiring_days: _OptStr = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(30, ge=1, le=100),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    parsed_plan_id = _parse_int(plan_id)
    parsed_expiring_days = _parse_int(expiring_days)

    subscriber_repo = SubscriberRepository(db)
    audit_service = AuditService(db)
    subscriber_service = SubscriberService(db, subscriber_repo, PlateService(), audit_service)

    sub_repo = SubscriptionRepository(db)
    subscribers, total = await subscriber_service.get_filtered(
        search=search,
        status_filter=status,
        plan_id=parsed_plan_id,
        expiring_days=parsed_expiring_days,
        subscription_repo=sub_repo,
        page=page,
        size=size,
    )

    responses: list[SubscriberResponse] = []
    for subr in subscribers:
        current_sub = getattr(subr, "active_subscription", None)
        sub_resp = SubscriptionResponse.model_validate(current_sub) if current_sub else None
        resp = SubscriberResponse.model_validate(subr)
        resp.active_subscription = sub_resp
        responses.append(resp)

    return PaginatedResponse[SubscriberResponse](
        data=responses,
        total=total,
        page=page,
        size=size,
    )


@router.get("/subscribers/{subscriber_id}")
async def get_subscriber_detail(
    subscriber_id: int,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    subscriber_repo = SubscriberRepository(db)
    sub_repo = SubscriptionRepository(db)

    subscriber = await subscriber_repo.get_by_id(subscriber_id)
    if not subscriber:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Subscriber {subscriber_id} not found",
            headers={"X-Error-Code": "SUBSCRIBER_NOT_FOUND"},
        )

    active_sub = await sub_repo.get_active_for_subscriber(subscriber_id)
    active_sub_resp = SubscriptionResponse.model_validate(active_sub) if active_sub else None
    resp = SubscriberResponse.model_validate(subscriber)
    resp.active_subscription = active_sub_resp

    return {"data": resp.model_dump(mode="json")}


@router.patch("/subscribers/{subscriber_id}")
async def update_subscriber(
    subscriber_id: int,
    data: SubscriberUpdate,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    subscriber_repo = SubscriberRepository(db)
    audit_service = AuditService(db)
    subscriber_service = SubscriberService(db, subscriber_repo, PlateService(), audit_service)

    try:
        subscriber = await subscriber_service.update_subscriber(subscriber_id, data, current_user.id)
    except SubscriberNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=e.message,
            headers={"X-Error-Code": "SUBSCRIBER_NOT_FOUND"},
        )
    except SubscriberPlateAlreadyExistsError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
            headers={"X-Error-Code": "SUBSCRIBER_PLATE_EXISTS"},
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    return {"data": SubscriberResponse.model_validate(subscriber).model_dump(mode="json")}


@router.delete("/subscribers/{subscriber_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_subscriber(
    subscriber_id: int,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    subscriber_repo = SubscriberRepository(db)
    audit_service = AuditService(db)
    subscriber_service = SubscriberService(db, subscriber_repo, PlateService(), audit_service)

    try:
        await subscriber_service.delete_subscriber(subscriber_id, current_user.id)
    except SubscriberNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=e.message,
            headers={"X-Error-Code": "SUBSCRIBER_NOT_FOUND"},
        )
    except SettledMonthLockedError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=e.message,
            headers={"X-Error-Code": "MONTH_SETTLED"},
        )
    return None



# ----------------------------------------------------
# 8c — Subscriptions API
# ----------------------------------------------------

@router.post("/", status_code=status.HTTP_201_CREATED)
async def create_subscription(
    data: SubscriptionCreate,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    sub_repo = SubscriptionRepository(db)
    plan_repo = SubscriptionPlanRepository(db)
    card_service = CardService(db)
    audit_service = AuditService(db)
    sub_service = SubscriptionService(db, sub_repo, plan_repo, card_service, audit_service)

    try:
        sub = await sub_service.create_subscription(data, current_user.id)
    except PlanNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=e.message,
            headers={"X-Error-Code": "PLAN_NOT_FOUND"},
        )
    except PlanNotActiveError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=e.message,
            headers={"X-Error-Code": "PLAN_NOT_ACTIVE"},
        )
    except CardNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=e.message,
            headers={"X-Error-Code": "CARD_NOT_FOUND"},
        )
    except CardNotAvailableError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=e.message,
            headers={"X-Error-Code": "CARD_NOT_AVAILABLE"},
        )
    except SubscriberNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=e.message,
            headers={"X-Error-Code": "SUBSCRIBER_NOT_FOUND"},
        )
    except SubscriberAlreadyHasActiveSubscriptionError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=e.message,
            headers={"X-Error-Code": "SUBSCRIBER_ALREADY_HAS_ACTIVE_SUBSCRIPTION"},
        )
    except InvalidSubscriptionPeriodError as e:
        raise HTTPException(status_code=422, detail=e.message)

    return {"data": SubscriptionResponse.model_validate(sub).model_dump(mode="json")}


@router.get("/", response_model=PaginatedResponse[SubscriptionResponse])
async def get_subscriptions(
    status_filter: _OptStr = Query(None, alias="status"),
    plan_id: _OptStr = Query(None),
    card_code: _OptStr = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(30, ge=1, le=100),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    parsed_plan_id = _parse_int(plan_id)
    parsed_status = _parse_subscription_status(status_filter)

    sub_repo = SubscriptionRepository(db)
    subs, total = await sub_repo.get_filtered(
        status=parsed_status,
        plan_id=parsed_plan_id,
        card_code=card_code,
        page=page,
        size=size,
    )
    responses = [SubscriptionResponse.model_validate(s) for s in subs]
    return PaginatedResponse[SubscriptionResponse](
        data=responses,
        total=total,
        page=page,
        size=size,
    )


@router.get("/quick-find")
async def quick_find_subscription(
    query: str = Query(..., min_length=1),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    q = query.strip()
    card_subquery = select(ParkingCard.id).where(ParkingCard.card_code.ilike(f"%{q}%"))

    stmt = (
        select(Subscription)
        .where(
            (Subscription.card_id.in_(card_subquery))
            | (Subscription.plate_number.ilike(f"%{q}%"))
        )
        .order_by(
            case(
                (Subscription.status == SubscriptionStatus.ACTIVE, 1),
                (Subscription.status == SubscriptionStatus.EXPIRED, 2),
                else_=3,
            ),
            Subscription.id.desc(),
        )
        .limit(1)
    )
    res = await db.execute(stmt)
    sub = res.scalars().first()

    if not sub:
        subr_res = await db.execute(
            select(Subscriber.id).where(Subscriber.full_name.ilike(f"%{q}%"))
        )
        subr_ids = subr_res.scalars().all()
        if subr_ids:
            sub_res2 = await db.execute(
                select(Subscription)
                .where(Subscription.subscriber_id.in_(subr_ids))
                .order_by(
                    case(
                        (Subscription.status == SubscriptionStatus.ACTIVE, 1),
                        (Subscription.status == SubscriptionStatus.EXPIRED, 2),
                        else_=3,
                    ),
                    Subscription.id.desc(),
                )
                .limit(1)
            )
            sub = sub_res2.scalars().first()

    if not sub:
        return {"found": False, "message": f"لم يتم العثور على اشتراك مطابق لـ '{q}'"}

    subr = await db.get(Subscriber, sub.subscriber_id)
    plan = await db.get(SubscriptionPlan, sub.plan_id)
    card = await db.get(ParkingCard, sub.card_id) if sub.card_id else None

    return {
        "found": True,
        "subscription": {
            "id": sub.id,
            "subscriber_id": sub.subscriber_id,
            "name": subr.full_name if subr else "مشترك",
            "plate": subr.plate_number if subr else sub.plate_number,
            "card": card.card_code if card else "",
            "plan": plan.label if plan else "اشتراك",
            "price": (plan.price_piastres / 100.0) if plan else (sub.amount_paid_piastres / 100.0),
            "status": sub.status.value if hasattr(sub.status, "value") else str(sub.status),
            "end_date": str(sub.end_date),
        },
    }


@router.get("/export/csv")
async def export_subscriptions_csv(
    status: _OptStr = Query(None),
    plan_id: _OptStr = Query(None),
    operator_id: _OptStr = Query(None),
    card_code: _OptStr = Query(None),
    month: _OptStr = Query(None),
    date_from: _OptStr = Query(None),
    date_to: _OptStr = Query(None),
    q: _OptStr = Query(None),
    kind: _OptStr = Query(None),
    sort: _OptStr = Query(None),
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    from utils.time import parse_day_range
    parsed_plan_id = _parse_int(plan_id)
    parsed_status = _parse_subscription_status(status)
    parsed_operator_id = _parse_int(operator_id)
    paid_from, paid_to = parse_day_range(date_from, date_to, month)

    sub_repo = SubscriptionRepository(db)
    rows = await sub_repo.get_for_export(
        status=parsed_status,
        plan_id=parsed_plan_id,
        card_code=card_code,
        collected_by=parsed_operator_id,
        paid_from=paid_from,
        paid_to=paid_to,
        search=q,
        kind=kind if kind in ("new", "renewal") else None,
        sort=sort,
    )

    generator = generate_subscriptions_csv(rows)
    if paid_from or paid_to:
        m_slug = f"{paid_from or 'start'}_to_{paid_to or 'now'}"
    else:
        m_slug = "all"
    today_str = date.today().isoformat()
    filename = f"subscriptions_{m_slug}_{today_str}.csv"

    return StreamingResponse(
        generator,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{subscription_id}")
async def get_subscription_detail(
    subscription_id: int,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    sub_repo = SubscriptionRepository(db)
    sub = await sub_repo.get_by_id(subscription_id)
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Subscription {subscription_id} not found",
            headers={"X-Error-Code": "SUBSCRIPTION_NOT_FOUND"},
        )
    return {"data": SubscriptionResponse.model_validate(sub).model_dump(mode="json")}


@router.post("/{subscription_id}/renew", status_code=status.HTTP_201_CREATED)
async def renew_subscription(
    subscription_id: int,
    data: SubscriptionRenew,
    current_user: User = Depends(require_subscriptions),
    db: AsyncSession = Depends(get_db),
):
    sub_repo = SubscriptionRepository(db)
    plan_repo = SubscriptionPlanRepository(db)
    card_service = CardService(db)
    audit_service = AuditService(db)
    sub_service = SubscriptionService(db, sub_repo, plan_repo, card_service, audit_service)

    # The subscriptions clerk always collects the money of their own renewals.
    if current_user.role == UserRole.SUBSCRIPTIONS:
        data.collected_by = current_user.id

    renew_errors = (
        (SubscriptionNotFoundError, 404, None),
        (SubscriptionNotActiveError, 409, None),
        (CardNotFoundError, 404, "card"),
        (CardNotAvailableError, 409, "card"),
        (PlanNotFoundError, 404, "plan"),
        (PlanNotActiveError, 409, "plan"),
        (InvalidSubscriptionPeriodError, 422, "period"),
    )
    try:
        new_sub = await sub_service.renew_subscription(subscription_id, data, current_user.id)
    except tuple(e for e, _, _ in renew_errors) as exc:
        for cls, code, field in renew_errors:
            if isinstance(exc, cls):
                return JSONResponse(status_code=code, content={
                    "detail": getattr(exc, "message", str(exc)), "field": field})
        raise

    return {"data": SubscriptionResponse.model_validate(new_sub).model_dump(mode="json")}


@router.post("/bulk-renew")
async def bulk_renew_subscriptions(
    data: BulkRenewRequest,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    sub_repo = SubscriptionRepository(db)
    plan_repo = SubscriptionPlanRepository(db)
    card_service = CardService(db)
    audit_service = AuditService(db)
    sub_service = SubscriptionService(db, sub_repo, plan_repo, card_service, audit_service)

    try:
        renewed, total_piastres, errors = await sub_service.bulk_renew_subscriptions(
            subscription_ids=data.subscription_ids,
            collected_by=data.collected_by,
            start_mode=data.start_mode,
            admin_id=current_user.id,
            notes=data.notes,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    return {
        "success": True,
        "renewed_count": len(renewed),
        "total_amount_egp": total_piastres / 100.0,
        "renewed_subscription_ids": [s.id for s in renewed],
        "errors": errors,
    }


@router.patch("/{subscription_id}")
async def update_subscription(
    subscription_id: int,
    data: SubscriptionUpdate,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """The admin corrects a subscription's plan, card, dates, money or notes."""
    sub_service = SubscriptionService(
        db, SubscriptionRepository(db), SubscriptionPlanRepository(db), CardService(db), AuditService(db))
    errors = (
        (SubscriptionNotFoundError, 404, None),
        (SubscriptionNotActiveError, 409, None),
        (SettledMonthLockedError, 409, "amount"),
        (CardNotFoundError, 404, "card"),
        (CardNotAvailableError, 409, "card"),
        (PlanNotFoundError, 404, "plan"),
        (PlanNotActiveError, 409, "plan"),
        (InvalidSubscriptionPeriodError, 422, "period"),
        (ValueError, 422, "collector"),
    )
    try:
        sub = await sub_service.update_subscription(subscription_id, data, current_user.id)
    except tuple(e for e, _, _ in errors) as exc:
        await db.rollback()
        code, field = next((c, f) for cls, c, f in errors if isinstance(exc, cls))
        return JSONResponse(status_code=code, content={
            "detail": getattr(exc, "message", str(exc)), "field": field})
    return {"data": SubscriptionResponse.model_validate(sub).model_dump(mode="json")}


@router.patch("/{subscription_id}/cancel")
async def cancel_subscription(
    subscription_id: int,
    data: SubscriptionCancel,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    sub_repo = SubscriptionRepository(db)
    plan_repo = SubscriptionPlanRepository(db)
    card_service = CardService(db)
    audit_service = AuditService(db)
    sub_service = SubscriptionService(db, sub_repo, plan_repo, card_service, audit_service)

    try:
        sub = await sub_service.cancel_subscription(
            subscription_id=subscription_id,
            cancel_reason=data.cancel_reason,
            admin_id=current_user.id,
        )
    except SubscriptionNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=e.message,
            headers={"X-Error-Code": "SUBSCRIPTION_NOT_FOUND"},
        )
    except SubscriptionNotActiveError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=e.message,
            headers={"X-Error-Code": "SUBSCRIPTION_NOT_ACTIVE"},
        )

    return {"data": SubscriptionResponse.model_validate(sub).model_dump(mode="json")}


@router.delete("/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_subscription(
    subscription_id: int,
    current_user: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    sub_repo = SubscriptionRepository(db)
    plan_repo = SubscriptionPlanRepository(db)
    card_service = CardService(db)
    audit_service = AuditService(db)
    sub_service = SubscriptionService(db, sub_repo, plan_repo, card_service, audit_service)

    try:
        await sub_service.delete_subscription(subscription_id, current_user.id)
    except SubscriptionNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=e.message,
            headers={"X-Error-Code": "SUBSCRIPTION_NOT_FOUND"},
        )
    except SettledMonthLockedError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=e.message,
            headers={"X-Error-Code": "MONTH_SETTLED"},
        )
    return None


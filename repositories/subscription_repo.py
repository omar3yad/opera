from datetime import date, datetime
from typing import Any
from sqlalchemy import select, update, func, text
from sqlalchemy.ext.asyncio import AsyncSession

from models.subscription import Subscription, SubscriptionStatus
from models.parking_card import ParkingCard, CardStatus
from models.parking_session import ParkingSession


class SubscriptionRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_id(self, subscription_id: int) -> Subscription | None:
        result = await self.db.execute(
            select(Subscription).where(Subscription.id == subscription_id)
        )
        return result.scalars().first()

    async def get_active_for_card(
        self, card_id: int, today: date
    ) -> Subscription | None:
        result = await self.db.execute(
            select(Subscription)
            .where(
                Subscription.card_id == card_id,
                Subscription.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING]),
                Subscription.start_date <= today,
                Subscription.end_date >= today,
            )
            .limit(1)
        )
        return result.scalars().first()

    async def get_active_for_subscriber(
        self, subscriber_id: int
    ) -> Subscription | None:
        result = await self.db.execute(
            select(Subscription)
            .where(
                Subscription.subscriber_id == subscriber_id,
                Subscription.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING]),
            )
            .limit(1)
        )
        return result.scalars().first()

    async def get_latest_for_subscriber(
        self, subscriber_id: int
    ) -> Subscription | None:
        result = await self.db.execute(
            select(Subscription)
            .where(Subscription.subscriber_id == subscriber_id)
            .order_by(Subscription.end_date.desc(), Subscription.id.desc())
            .limit(1)
        )
        return result.scalars().first()

    async def get_all_by_subscriber(
        self, subscriber_id: int
    ) -> list[Subscription]:
        result = await self.db.execute(
            select(Subscription)
            .where(Subscription.subscriber_id == subscriber_id)
            .order_by(Subscription.created_at.desc())
        )
        return list(result.scalars().all())

    async def create(
        self,
        subscriber_id: int,
        plan_id: int,
        card_id: int,
        plate_number: str,
        start_date: date,
        end_date: date,
        status: SubscriptionStatus,
        amount_paid_piastres: int,
        plan_price_snapshot: int,
        paid_at: datetime | None = None,
        collected_by: int | None = None,
        notes: str | None = None,
        previous_subscription_id: int | None = None,
        renewal_count: int = 0,
    ) -> Subscription:
        subscription = Subscription(
            subscriber_id=subscriber_id,
            plan_id=plan_id,
            card_id=card_id,
            plate_number=plate_number,
            start_date=start_date,
            end_date=end_date,
            status=status,
            amount_paid_piastres=amount_paid_piastres,
            plan_price_snapshot=plan_price_snapshot,
            paid_at=paid_at,
            collected_by=collected_by,
            notes=notes,
            previous_subscription_id=previous_subscription_id,
            renewal_count=renewal_count,
        )
        self.db.add(subscription)
        await self.db.flush()
        return subscription

    async def count_daily_entries(
        self,
        subscription_id: int,
        day_start_utc: datetime,
        day_end_utc: datetime,
    ) -> int:
        result = await self.db.execute(
            select(func.count()).select_from(ParkingSession).where(
                ParkingSession.subscription_id == subscription_id,
                ParkingSession.entry_time >= day_start_utc,
                ParkingSession.entry_time < day_end_utc,
            )
        )
        return result.scalar_one()

    async def bulk_expire_overdue(self, today: date) -> int:
        expired_subs_res = await self.db.execute(
            select(Subscription).where(
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.end_date < today,
            )
        )
        expired_subs = expired_subs_res.scalars().all()
        if not expired_subs:
            return 0

        now = datetime.utcnow()
        expired_ids = [s.id for s in expired_subs]
        card_ids = [s.card_id for s in expired_subs]

        await self.db.execute(
            update(Subscription)
            .where(Subscription.id.in_(expired_ids))
            .values(status=SubscriptionStatus.EXPIRED, ended_at=now)
        )

        await self.db.execute(
            update(ParkingCard)
            .where(ParkingCard.id.in_(card_ids))
            .values(status=CardStatus.AVAILABLE)
        )

        return len(expired_ids)

    async def bulk_activate_pending(self, today: date) -> int:
        pending_subs_res = await self.db.execute(
            select(Subscription).where(
                Subscription.status == SubscriptionStatus.PENDING,
                Subscription.start_date <= today,
                Subscription.end_date >= today,
            )
        )
        pending_subs = pending_subs_res.scalars().all()
        if not pending_subs:
            return 0

        pending_ids = [s.id for s in pending_subs]
        card_ids = [s.card_id for s in pending_subs]

        await self.db.execute(
            update(Subscription)
            .where(Subscription.id.in_(pending_ids))
            .values(status=SubscriptionStatus.ACTIVE)
        )

        await self.db.execute(
            update(ParkingCard)
            .where(ParkingCard.id.in_(card_ids))
            .values(status=CardStatus.IN_USE)
        )

        return len(pending_ids)

    async def get_expiring_soon(self, threshold_date: date) -> list[Subscription]:
        result = await self.db.execute(
            select(Subscription)
            .where(
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.end_date <= threshold_date,
            )
            .order_by(Subscription.end_date.asc())
        )
        return list(result.scalars().all())

    async def get_filtered(
        self,
        status: SubscriptionStatus | None = None,
        plan_id: int | None = None,
        card_code: str | None = None,
        collected_by: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        page: int = 1,
        size: int = 20,
        paid_from: date | None = None,
        paid_to: date | None = None,
        with_amount: bool = False,
    ):
        """Return (items, total), or (items, total, amount_piastres) when
        with_amount=True — the amount is summed over ALL matching rows,
        not just the current page."""
        query = select(Subscription)
        count_query = select(func.count()).select_from(Subscription)
        if status is not None:
            query = query.where(Subscription.status == status)
            count_query = count_query.where(Subscription.status == status)
        if plan_id is not None:
            query = query.where(Subscription.plan_id == plan_id)
            count_query = count_query.where(Subscription.plan_id == plan_id)
        if collected_by is not None:
            query = query.where(Subscription.collected_by == collected_by)
            count_query = count_query.where(Subscription.collected_by == collected_by)
        if start_date is not None and end_date is not None:
            query = query.where(
                Subscription.start_date <= end_date,
                Subscription.end_date >= start_date,
            )
            count_query = count_query.where(
                Subscription.start_date <= end_date,
                Subscription.end_date >= start_date,
            )
        elif start_date is not None:
            query = query.where(Subscription.end_date >= start_date)
            count_query = count_query.where(Subscription.end_date >= start_date)
        elif end_date is not None:
            query = query.where(Subscription.start_date <= end_date)
            count_query = count_query.where(Subscription.start_date <= end_date)
        # Payment-day filter (Cairo days), same rule as the revenue report.
        if paid_from is not None or paid_to is not None:
            from utils.time import cairo_date_to_utc_start, cairo_date_to_utc_end
            paid_col = func.coalesce(Subscription.paid_at, Subscription.created_at)
            if paid_from is not None:
                query = query.where(paid_col >= cairo_date_to_utc_start(paid_from))
                count_query = count_query.where(paid_col >= cairo_date_to_utc_start(paid_from))
            if paid_to is not None:
                query = query.where(paid_col < cairo_date_to_utc_end(paid_to))
                count_query = count_query.where(paid_col < cairo_date_to_utc_end(paid_to))
        if card_code and card_code.strip():
            code_pattern = f"%{card_code.strip()}%"
            card_subquery = (
                select(ParkingCard.id)
                .where(ParkingCard.card_code.ilike(code_pattern))
            )
            query = query.where(Subscription.card_id.in_(card_subquery))
            count_query = count_query.where(Subscription.card_id.in_(card_subquery))

        count_res = await self.db.execute(count_query)
        total = count_res.scalar_one()

        amount = None
        if with_amount:
            amount_query = count_query.with_only_columns(
                func.coalesce(func.sum(Subscription.amount_paid_piastres), 0)
            )
            amount = int((await self.db.execute(amount_query)).scalar_one() or 0)

        offset = (page - 1) * size
        query = query.order_by(Subscription.created_at.desc()).offset(offset).limit(size)
        result = await self.db.execute(query)
        if with_amount:
            return list(result.scalars().all()), total, amount
        return list(result.scalars().all()), total

    async def get_for_export(
        self,
        status: SubscriptionStatus | None = None,
        plan_id: int | None = None,
        card_code: str | None = None,
        collected_by: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        paid_from: date | None = None,
        paid_to: date | None = None,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: dict[str, Any] = {}

        if status is not None:
            clauses.append("s.status = :status")
            params["status"] = status.value if hasattr(status, "value") else str(status)
        if plan_id is not None:
            clauses.append("s.plan_id = :plan_id")
            params["plan_id"] = plan_id
        if collected_by is not None:
            clauses.append("s.collected_by = :collected_by")
            params["collected_by"] = collected_by
        if start_date is not None and end_date is not None:
            clauses.append("s.start_date <= :end_date AND s.end_date >= :start_date")
            params["start_date"] = start_date
            params["end_date"] = end_date
        elif start_date is not None:
            clauses.append("s.end_date >= :start_date")
            params["start_date"] = start_date
        elif end_date is not None:
            clauses.append("s.start_date <= :end_date")
            params["end_date"] = end_date
        if paid_from is not None or paid_to is not None:
            from utils.time import cairo_date_to_utc_start, cairo_date_to_utc_end
            if paid_from is not None:
                clauses.append("COALESCE(s.paid_at, s.created_at) >= :paid_from_utc")
                params["paid_from_utc"] = cairo_date_to_utc_start(paid_from)
            if paid_to is not None:
                clauses.append("COALESCE(s.paid_at, s.created_at) < :paid_to_utc")
                params["paid_to_utc"] = cairo_date_to_utc_end(paid_to)
        if card_code and card_code.strip():
            clauses.append("c.card_code ILIKE :card_code")
            params["card_code"] = f"%{card_code.strip()}%"

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        sql = text(f"""
            SELECT
                s.id,
                sub.full_name AS subscriber_name,
                sub.phone_number,
                s.plate_number,
                c.card_code,
                p.label AS plan_name,
                s.plan_price_snapshot,
                s.amount_paid_piastres,
                s.start_date,
                s.end_date,
                s.paid_at,
                u.full_name AS collector_name,
                s.status,
                s.renewal_count,
                s.notes
            FROM subscriptions s
            JOIN subscribers sub ON s.subscriber_id = sub.id
            JOIN subscription_plans p ON s.plan_id = p.id
            LEFT JOIN parking_cards c ON s.card_id = c.id
            LEFT JOIN users u ON s.collected_by = u.id
            {where_sql}
            ORDER BY s.id DESC
        """)
        result = await self.db.execute(sql, params)
        return [dict(r) for r in result.mappings().all()]

    async def list_all(
        self,
        status: SubscriptionStatus | None = None,
        plan_id: int | None = None,
        subscriber_id: int | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[Subscription]:
        query = select(Subscription)
        if status is not None:
            query = query.where(Subscription.status == status)
        if plan_id is not None:
            query = query.where(Subscription.plan_id == plan_id)
        if subscriber_id is not None:
            query = query.where(Subscription.subscriber_id == subscriber_id)
        query = query.order_by(Subscription.created_at.desc()).offset(skip).limit(limit)
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def get_revenue_between(
        self, start_utc: datetime, end_utc: datetime
    ) -> int:
        result = await self.db.execute(
            select(func.coalesce(func.sum(Subscription.amount_paid_piastres), 0)).where(
                Subscription.paid_at >= start_utc,
                Subscription.paid_at < end_utc,
            )
        )
        return int(result.scalar_one())

    async def get_active_count(self) -> int:
        result = await self.db.execute(
            select(func.count()).select_from(Subscription).where(
                Subscription.status == SubscriptionStatus.ACTIVE
            )
        )
        return result.scalar_one()

    async def update_fields(self, subscription: Subscription, **kwargs) -> Subscription:
        for key, value in kwargs.items():
            setattr(subscription, key, value)
        await self.db.flush()
        return subscription

    async def get_revenue_by_plan(
        self,
        start_utc: datetime | None,
        end_utc: datetime | None,
        plan_id: int | None = None,
    ) -> list[dict[str, Any]]:
        from models.subscription_plan import SubscriptionPlan

        query = (
            select(
                Subscription.plan_id,
                SubscriptionPlan.label.label("plan_label"),
                func.count().label("subscription_count"),
                func.coalesce(func.sum(Subscription.amount_paid_piastres), 0).label("total_piastres"),
            )
            .join(SubscriptionPlan, Subscription.plan_id == SubscriptionPlan.id)
            .where(Subscription.status != SubscriptionStatus.CANCELLED)
        )
        if start_utc is not None:
            query = query.where(Subscription.paid_at >= start_utc)
        if end_utc is not None:
            query = query.where(Subscription.paid_at < end_utc)
        if plan_id is not None:
            query = query.where(Subscription.plan_id == plan_id)

        query = query.group_by(Subscription.plan_id, SubscriptionPlan.label).order_by(
            func.coalesce(func.sum(Subscription.amount_paid_piastres), 0).desc()
        )

        result = await self.db.execute(query)
        rows = result.all()
        return [
            {
                "plan_id": r.plan_id,
                "plan_label": r.plan_label,
                "subscription_count": r.subscription_count,
                "total_piastres": r.total_piastres,
            }
            for r in rows
        ]


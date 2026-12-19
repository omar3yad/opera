from datetime import date, datetime
from typing import Any
from sqlalchemy import and_, case, exists, or_, select, update, func, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from models.subscription import Subscription, SubscriptionStatus
from models.parking_card import ParkingCard, CardStatus
from models.parking_session import ParkingSession
from utils.grace import grace_cutoff

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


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
        """The subscription that lets this card in today, grace days included. A
        period that covers today wins over an older one still in grace."""
        result = await self.db.execute(
            select(Subscription)
            .where(
                Subscription.card_id == card_id,
                Subscription.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING]),
                Subscription.start_date <= today,
                Subscription.end_date >= grace_cutoff(today),
            )
            .order_by(Subscription.end_date.desc(), Subscription.id.desc())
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
        """Expires subscriptions whose grace days are over, or that ended and whose
        next (already paid) period has started."""
        newer = aliased(Subscription)
        next_started = exists().where(
            newer.subscriber_id == Subscription.subscriber_id,
            newer.id != Subscription.id,
            newer.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING]),
            newer.start_date <= today,
            newer.end_date >= today,
        )
        expired_subs_res = await self.db.execute(
            select(Subscription).where(
                Subscription.status == SubscriptionStatus.ACTIVE,
                or_(
                    Subscription.end_date < grace_cutoff(today),
                    and_(Subscription.end_date < today, next_started),
                ),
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
            .where(
                ParkingCard.id.in_(card_ids),
                ParkingCard.status == CardStatus.IN_USE,
                # Still held by another running subscription, or a car is inside with
                # it (the exit frees it then).
                ~exists().where(Subscription.card_id == ParkingCard.id,
                                Subscription.status == SubscriptionStatus.ACTIVE),
                ~exists().where(ParkingSession.card_id == ParkingCard.id,
                                ParkingSession.exit_time.is_(None)),
            )
            .values(status=CardStatus.AVAILABLE)
            .execution_options(synchronize_session=False)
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

    # Sort keys the subscriptions report accepts: "<column>_<asc|desc>".
    REPORT_SORTS = {
        "start": (Subscription.start_date,),
        "end": (Subscription.end_date,),
        "amount": (Subscription.amount_paid_piastres,),
        "paid": (func.coalesce(Subscription.paid_at, Subscription.created_at),),
    }

    @classmethod
    def valid_sort(cls, sort: str | None) -> str:
        """Return the sort key if it is one we know, else "" (default order)."""
        if not sort or "_" not in sort:
            return ""
        col, _, direction = sort.rpartition("_")
        return sort if col in cls.REPORT_SORTS and direction in ("asc", "desc") else ""

    @classmethod
    def _order_by(cls, sort: str | None):
        sort = cls.valid_sort(sort)
        if not sort:
            return (Subscription.created_at.desc(), Subscription.id.desc())
        col, _, direction = sort.rpartition("_")
        cols = cls.REPORT_SORTS[col]
        if direction == "asc":
            return tuple(c.asc() for c in cols) + (Subscription.id.asc(),)
        return tuple(c.desc() for c in cols) + (Subscription.id.desc(),)

    @staticmethod
    def _is_renewal():
        return or_(
            Subscription.previous_subscription_id.is_not(None),
            Subscription.renewal_count > 0,
        )

    def _filter_conditions(
        self,
        status: SubscriptionStatus | None = None,
        plan_id: int | None = None,
        card_code: str | None = None,
        collected_by: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        paid_from: date | None = None,
        paid_to: date | None = None,
        search: str | None = None,
        kind: str | None = None,
    ) -> list:
        """WHERE conditions shared by the report table, its summary and the CSV."""
        conds = []
        if status is not None:
            conds.append(Subscription.status == status)
        if plan_id is not None:
            conds.append(Subscription.plan_id == plan_id)
        if collected_by is not None:
            conds.append(Subscription.collected_by == collected_by)
        if start_date is not None and end_date is not None:
            conds += [Subscription.start_date <= end_date, Subscription.end_date >= start_date]
        elif start_date is not None:
            conds.append(Subscription.end_date >= start_date)
        elif end_date is not None:
            conds.append(Subscription.start_date <= end_date)
        # Payment-day filter (Cairo days), same rule as the revenue report.
        if paid_from is not None or paid_to is not None:
            from utils.time import cairo_date_to_utc_start, cairo_date_to_utc_end
            paid_col = func.coalesce(Subscription.paid_at, Subscription.created_at)
            if paid_from is not None:
                conds.append(paid_col >= cairo_date_to_utc_start(paid_from))
            if paid_to is not None:
                conds.append(paid_col < cairo_date_to_utc_end(paid_to))
        if card_code and card_code.strip():
            conds.append(Subscription.card_id.in_(
                select(ParkingCard.id).where(ParkingCard.card_code.ilike(f"%{card_code.strip()}%"))
            ))
        if kind == "renewal":
            conds.append(self._is_renewal())
        elif kind == "new":
            conds.append(~self._is_renewal())
        if search and search.strip():
            conds.append(self._search_condition(search))
        return conds

    @staticmethod
    def _search_condition(search: str):
        """One box for name, plate, phone or card code. Arabic-Indic digits
        are read as Western ones, and spaces don't matter for plates/phones."""
        from models.subscriber import Subscriber
        term = search.strip().translate(_DIGITS)
        like = f"%{term}%"
        compact = f"%{term.replace(' ', '')}%"

        def nospace(col):
            return func.replace(col, " ", "")

        subscriber_ids = select(Subscriber.id).where(or_(
            Subscriber.full_name.ilike(like),
            nospace(Subscriber.plate_number).ilike(compact),
            nospace(Subscriber.phone_number).ilike(compact),
        ))
        card_ids = select(ParkingCard.id).where(ParkingCard.card_code.ilike(like))
        return or_(
            Subscription.subscriber_id.in_(subscriber_ids),
            nospace(Subscription.plate_number).ilike(compact),
            Subscription.card_id.in_(card_ids),
        )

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
        sort: str | None = None,
        search: str | None = None,
        kind: str | None = None,
    ):
        """Return (items, total), or (items, total, amount_piastres) when
        with_amount=True (the amount covers ALL matching rows, not one page).
        sort is "<start|end|amount|paid>_<asc|desc>"; else newest first."""
        conds = self._filter_conditions(
            status=status, plan_id=plan_id, card_code=card_code, collected_by=collected_by,
            start_date=start_date, end_date=end_date, paid_from=paid_from, paid_to=paid_to,
            search=search, kind=kind,
        )
        count_query = select(func.count()).select_from(Subscription).where(*conds)
        total = (await self.db.execute(count_query)).scalar_one()

        amount = None
        if with_amount:
            amount_query = count_query.with_only_columns(
                func.coalesce(func.sum(Subscription.amount_paid_piastres), 0)
            )
            amount = int((await self.db.execute(amount_query)).scalar_one() or 0)

        query = (
            select(Subscription).where(*conds)
            .order_by(*self._order_by(sort))
            .offset((page - 1) * size).limit(size)
        )
        items = list((await self.db.execute(query)).scalars().all())
        if with_amount:
            return items, total, amount
        return items, total

    async def get_report_summary(self, **filters) -> dict[str, Any]:
        """Totals over ALL rows matching the report filters: new vs renewal,
        and per plan (most money first)."""
        conds = self._filter_conditions(**filters)
        money = func.coalesce(func.sum(Subscription.amount_paid_piastres), 0)

        is_renewal = case((self._is_renewal(), 1), else_=0)
        kind_rows = (await self.db.execute(
            select(is_renewal, func.count(), money).where(*conds).group_by(is_renewal)
        )).all()
        kinds = {"new": {"count": 0, "amount": 0}, "renewal": {"count": 0, "amount": 0}}
        for renewal, count, amount in kind_rows:
            kinds["renewal" if renewal else "new"] = {"count": int(count), "amount": int(amount or 0)}

        plan_rows = (await self.db.execute(
            select(Subscription.plan_id, func.count(), money)
            .where(*conds).group_by(Subscription.plan_id)
            .order_by(money.desc())
        )).all()
        plans = [{"plan_id": pid, "count": int(c), "amount": int(a or 0)} for pid, c, a in plan_rows]
        return {**kinds, "plans": plans}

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
        search: str | None = None,
        kind: str | None = None,
        sort: str | None = None,
    ) -> list[dict[str, Any]]:
        """Rows for the CSV: same filters and order as the report page."""
        from models.subscriber import Subscriber
        from models.subscription_plan import SubscriptionPlan
        from models.user import User

        conds = self._filter_conditions(
            status=status, plan_id=plan_id, card_code=card_code, collected_by=collected_by,
            start_date=start_date, end_date=end_date, paid_from=paid_from, paid_to=paid_to,
            search=search, kind=kind,
        )
        query = (
            select(
                Subscription.id,
                Subscriber.full_name.label("subscriber_name"),
                Subscriber.phone_number,
                Subscription.plate_number,
                ParkingCard.card_code,
                SubscriptionPlan.label.label("plan_name"),
                Subscription.plan_price_snapshot,
                Subscription.amount_paid_piastres,
                Subscription.start_date,
                Subscription.end_date,
                Subscription.paid_at,
                User.full_name.label("collector_name"),
                Subscription.status,
                Subscription.renewal_count,
                Subscription.previous_subscription_id,
                Subscription.created_at,
                Subscription.subscriber_id,
                Subscription.notes,
            )
            .join(Subscriber, Subscription.subscriber_id == Subscriber.id)
            .join(SubscriptionPlan, Subscription.plan_id == SubscriptionPlan.id)
            .outerjoin(ParkingCard, Subscription.card_id == ParkingCard.id)
            .outerjoin(User, Subscription.collected_by == User.id)
            .where(*conds)
            .order_by(*self._order_by(sort))
        )
        rows = []
        for r in (await self.db.execute(query)).mappings().all():
            row = dict(r)
            if hasattr(row["status"], "value"):
                row["status"] = row["status"].value
            rows.append(row)
        return rows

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


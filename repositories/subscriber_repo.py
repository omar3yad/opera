from datetime import date, timedelta

from sqlalchemy import and_, exists, select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from models.parking_card import ParkingCard
from utils.grace import grace_cutoff

# Tabs on the subscribers page. Evaluated in SQL so pagination and totals are right.
STATUS_TABS = ("active", "expiring", "grace", "expired", "cancelled", "no_subscription")
EXPIRING_DAYS_DEFAULT = 7


def status_condition(status: str | None, today: date, expiring_days: int | None = None):
    """SQL condition on Subscriber for a status tab (None = no condition).

    - active:          has a running subscription (ACTIVE/PENDING, not past its end date)
    - expiring:        ACTIVE ending within N days and not already renewed (no PENDING)
    - grace:           ended, not renewed, still let in for the grace days
    - expired:         nothing running, grace days over; latest subscription expired (or ACTIVE but lapsed)
    - cancelled:       nothing running; latest subscription cancelled
    - no_subscription: never subscribed
    """
    S = Subscription
    mine = S.subscriber_id == Subscriber.id
    running = exists().where(mine, S.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING]),
                             S.end_date >= today)
    latest_status = (
        select(S.status).where(mine).order_by(S.end_date.desc(), S.id.desc()).limit(1)
        .correlate(Subscriber).scalar_subquery()
    )
    key = (status or "").lower()
    if expiring_days is not None and not key:
        key = "expiring"
    if key == "active":
        return running
    if key == "expiring":
        days = expiring_days if expiring_days is not None else EXPIRING_DAYS_DEFAULT
        ending = exists().where(mine, S.status == SubscriptionStatus.ACTIVE,
                                S.end_date >= today, S.end_date <= today + timedelta(days=days))
        renewed = exists().where(mine, S.status == SubscriptionStatus.PENDING)
        return and_(ending, ~renewed)
    in_grace = and_(~running, exists().where(mine, S.status == SubscriptionStatus.ACTIVE,
                                             S.end_date >= grace_cutoff(today), S.end_date < today))
    if key == "grace":
        return in_grace
    if key == "expired":
        return and_(~running, ~in_grace, latest_status.in_([SubscriptionStatus.EXPIRED, SubscriptionStatus.ACTIVE]))
    if key == "cancelled":
        return and_(~running, latest_status == SubscriptionStatus.CANCELLED)
    if key == "no_subscription":
        return ~exists().where(mine)
    return None


class SubscriberRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_id(self, subscriber_id: int) -> Subscriber | None:
        """Fetches a subscriber by ID."""
        result = await self.db.execute(
            select(Subscriber).where(Subscriber.id == subscriber_id).limit(1)
        )
        return result.scalars().first()

    async def get_by_plate_compact(self, plate_normalized: str) -> Subscriber | None:
        """Same car regardless of spacing ("ص ب ع 1234" == "صبع1234")."""
        compact = plate_normalized.replace(" ", "")
        if not compact:
            return None
        result = await self.db.execute(
            select(Subscriber).where(func.replace(Subscriber.plate_number, " ", "") == compact).limit(1)
        )
        return result.scalars().first()

    async def get_by_plate(self, plate_normalized: str) -> Subscriber | None:
        """Fetches a subscriber by normalized plate number."""
        result = await self.db.execute(
            select(Subscriber).where(Subscriber.plate_number == plate_normalized).limit(1)
        )
        return result.scalars().first()

    async def get_by_card_code(self, card_code: str) -> Subscriber | None:
        """Fetches a subscriber by card code."""
        result = await self.db.execute(
            select(Subscriber).where(Subscriber.card_code == card_code).limit(1)
        )
        return result.scalars().first()

    async def create(
        self,
        full_name: str,
        plate_number: str,
        phone_number: str | None = None,
        notes: str | None = None,
        company_name: str | None = None,
        card_code: str | None = None,
    ) -> Subscriber:
        """Creates a new subscriber and flushes."""
        subscriber = Subscriber(
            full_name=full_name,
            plate_number=plate_number,
            phone_number=phone_number,
            notes=notes,
            company_name=company_name,
            card_code=card_code,
        )
        self.db.add(subscriber)
        await self.db.flush()
        return subscriber

    async def update_fields(
        self, subscriber: Subscriber, **fields
    ) -> Subscriber:
        """Updates fields on a subscriber and flushes."""
        for key, value in fields.items():
            setattr(subscriber, key, value)
        await self.db.flush()
        return subscriber

    async def get_filtered(
        self,
        search: str | None = None,
        plan_id: int | None = None,
        card_code: str | None = None,
        page: int = 1,
        size: int = 20,
        status: str | None = None,
        today: date | None = None,
        expiring_days: int | None = None,
    ) -> tuple[list[Subscriber], int]:
        """Returns paginated subscribers with optional search, card_code, plan_id,
        status-tab filter and total count."""
        query, count_query = self._base_queries(search, plan_id, card_code)
        cond = status_condition(status, today or date.today(), expiring_days)
        if cond is not None:
            query = query.where(cond)
            count_query = count_query.where(cond)

        count_result = await self.db.execute(count_query)
        total_count = count_result.scalar_one()

        offset_val = (page - 1) * size
        query = query.order_by(Subscriber.created_at.desc(), Subscriber.id.desc()).offset(offset_val).limit(size)
        result = await self.db.execute(query)
        subscribers = list(result.scalars().all())

        return subscribers, total_count

    async def status_counts(
        self,
        search: str | None = None,
        plan_id: int | None = None,
        card_code: str | None = None,
        today: date | None = None,
    ) -> dict[str, int]:
        """Number of subscribers in each tab (same search/plan/card filters)."""
        today = today or date.today()
        _, base = self._base_queries(search, plan_id, card_code)
        counts = {"all": (await self.db.execute(base)).scalar_one()}
        for key in STATUS_TABS:
            counts[key] = (await self.db.execute(base.where(status_condition(key, today)))).scalar_one()
        return counts

    def _base_queries(self, search, plan_id, card_code):
        query = select(Subscriber)
        count_query = select(func.count()).select_from(Subscriber)

        if search and search.strip():
            search_pattern = f"%{search.strip()}%"
            sub_card_subquery = (
                select(Subscription.subscriber_id)
                .join(ParkingCard, Subscription.card_id == ParkingCard.id)
                .where(ParkingCard.card_code.ilike(search_pattern))
            )
            search_filter = or_(
                Subscriber.full_name.ilike(search_pattern),
                Subscriber.plate_number.ilike(search_pattern),
                Subscriber.company_name.ilike(search_pattern),
                Subscriber.card_code.ilike(search_pattern),
                Subscriber.phone_number.ilike(search_pattern),
                Subscriber.id.in_(sub_card_subquery),
            )
            query = query.where(search_filter)
            count_query = count_query.where(search_filter)

        if card_code and card_code.strip():
            card_pattern = f"%{card_code.strip()}%"
            card_subquery = (
                select(Subscription.subscriber_id)
                .join(ParkingCard, Subscription.card_id == ParkingCard.id)
                .where(ParkingCard.card_code.ilike(card_pattern))
            )
            query = query.where(Subscriber.id.in_(card_subquery))
            count_query = count_query.where(Subscriber.id.in_(card_subquery))

        if plan_id is not None:
            plan_subquery = (
                select(Subscription.subscriber_id)
                .where(Subscription.plan_id == plan_id)
            )
            query = query.where(Subscriber.id.in_(plan_subquery))
            count_query = count_query.where(Subscriber.id.in_(plan_subquery))

        return query, count_query


__all__ = ["SubscriberRepository", "STATUS_TABS", "status_condition"]


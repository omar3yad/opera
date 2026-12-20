from datetime import timedelta
from sqlalchemy import select, update, delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from models.parking_card import ParkingCard, CardStatus
from models.parking_session import ParkingSession
from repositories.subscriber_repo import SubscriberRepository
from repositories.subscription_repo import SubscriptionRepository
from schemas.subscriptions import SubscriberCreate, SubscriberUpdate
from services.audit_service import AuditService
from services.plate_service import PlateService
from services.exceptions import (
    SubscriberNotFoundError,
    SubscriberPlateAlreadyExistsError,
)
from utils.time import cairo_now


class SubscriberService:
    def __init__(
        self,
        db: AsyncSession,
        subscriber_repo: SubscriberRepository,
        plate_service: PlateService,
        audit_service: AuditService,
    ):
        self.db = db
        self.subscriber_repo = subscriber_repo
        self.plate_service = plate_service
        self.audit_service = audit_service

    async def create_subscriber(
        self, data: SubscriberCreate, admin_id: int, commit: bool = True
    ) -> Subscriber:
        """Normalizes plate number and creates subscriber after uniqueness check.

        commit=False leaves the transaction open (used when the subscriber and
        the first subscription are created together)."""
        normalized_plate = self.plate_service.normalize(data.plate_number)
        if not normalized_plate:
            raise ValueError("رقم اللوحة مطلوب")
        existing = await self.subscriber_repo.get_by_plate_compact(normalized_plate)
        if existing is not None:
            raise SubscriberPlateAlreadyExistsError(
                f"رقم اللوحة {existing.plate_number} مسجل بالفعل للمشترك «{existing.full_name}»",
                subscriber_id=existing.id,
            )

        subscriber = await self.subscriber_repo.create(
            full_name=data.full_name.strip(),
            plate_number=normalized_plate,
            phone_number=(data.phone_number or "").strip() or None,
            notes=(data.notes or "").strip() or None,
            company_name=(data.company_name or "").strip() or None,
        )
        if not commit:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SUBSCRIBER_CREATED",
                entity_type="subscriber",
                entity_id=subscriber.id,
                before=None,
                after={"full_name": subscriber.full_name, "plate_number": subscriber.plate_number},
            )
            return subscriber
        await self.db.commit()
        await self.db.refresh(subscriber)

        await self.audit_service.log(
            actor_id=admin_id,
            action="SUBSCRIBER_CREATED",
            entity_type="subscriber",
            entity_id=subscriber.id,
            before=None,
            after={
                "full_name": subscriber.full_name,
                "plate_number": subscriber.plate_number,
            },
        )
        await self.db.commit()  # persist the audit row
        return subscriber

    async def update_subscriber(
        self, subscriber_id: int, data: SubscriberUpdate, admin_id: int
    ) -> Subscriber:
        """Updates subscriber name, plate, phone, and notes."""
        subscriber = await self.subscriber_repo.get_by_id(subscriber_id)
        if subscriber is None:
            raise SubscriberNotFoundError("المشترك غير موجود")

        before_state = {
            "full_name": subscriber.full_name,
            "plate_number": subscriber.plate_number,
            "phone_number": subscriber.phone_number,
            "company_name": subscriber.company_name,
            "notes": subscriber.notes,
        }

        updates: dict = {}
        if data.full_name is not None and data.full_name.strip():
            updates["full_name"] = data.full_name.strip()
        if data.phone_number is not None:
            updates["phone_number"] = data.phone_number.strip() if data.phone_number.strip() else None
        if data.company_name is not None:
            updates["company_name"] = data.company_name.strip() or None
        if data.notes is not None:
            updates["notes"] = data.notes.strip() if data.notes.strip() else None
        if data.plate_number is not None and data.plate_number.strip():
            norm_plate = self.plate_service.normalize(data.plate_number)
            if norm_plate != subscriber.plate_number:
                for existing in (await self.subscriber_repo.get_by_plate(norm_plate),
                                 await self.subscriber_repo.get_by_plate_compact(norm_plate)):
                    if existing and existing.id != subscriber.id:
                        raise SubscriberPlateAlreadyExistsError(
                            f"رقم اللوحة '{norm_plate}' مسجل بالفعل للمشترك «{existing.full_name}»")
                updates["plate_number"] = norm_plate

        if updates:
            await self.subscriber_repo.update_fields(subscriber, **updates)
            if "plate_number" in updates:
                await self.db.execute(
                    update(Subscription)
                    .where(Subscription.subscriber_id == subscriber.id)
                    .values(plate_number=updates["plate_number"])
                )
            await self.db.commit()
            await self.db.refresh(subscriber)

        after_state = {
            "full_name": subscriber.full_name,
            "plate_number": subscriber.plate_number,
            "phone_number": subscriber.phone_number,
            "company_name": subscriber.company_name,
            "notes": subscriber.notes,
        }

        if self.audit_service:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SUBSCRIBER_UPDATED",
                entity_type="subscriber",
                entity_id=subscriber.id,
                before=before_state,
                after=after_state,
            )
            await self.db.commit()  # persist the audit row
        return subscriber

    async def get_filtered(
        self,
        search: str | None,
        status_filter: str | None,
        plan_id: int | None,
        expiring_days: int | None,
        subscription_repo: SubscriptionRepository,
        card_code: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[Subscriber], int]:
        """Returns paginated subscribers with attached active subscriptions and post-filters."""
        today = cairo_now().date()
        subscribers, total_count = await self.subscriber_repo.get_filtered(
            search=search,
            plan_id=plan_id,
            card_code=card_code,
            page=page,
            size=size,
            status=status_filter,
            today=today,
            expiring_days=expiring_days,
        )

        # Attach each subscriber's running subscription (ACTIVE/PENDING, oldest
        # first), or else their most recent one. Two queries for the whole page
        # instead of two per subscriber, so big exports stay fast.
        ids = [s.id for s in subscribers]
        current: dict[int, Subscription] = {}
        if ids:
            running = await self.db.execute(
                select(Subscription)
                .where(
                    Subscription.subscriber_id.in_(ids),
                    Subscription.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING]),
                )
                .order_by(Subscription.id)
            )
            for sub in running.scalars().all():
                current.setdefault(sub.subscriber_id, sub)
            rest = [i for i in ids if i not in current]
            if rest:
                latest = await self.db.execute(
                    select(Subscription)
                    .where(Subscription.subscriber_id.in_(rest))
                    .order_by(Subscription.end_date.desc(), Subscription.id.desc())
                )
                for sub in latest.scalars().all():
                    current.setdefault(sub.subscriber_id, sub)

        enriched_list = []
        for subscriber in subscribers:
            subscriber.active_subscription = current.get(subscriber.id)  # type: ignore[attr-defined]
            subscriber.card_code = None  # type: ignore[attr-defined]
            enriched_list.append(subscriber)

        # Batch load card codes for subscribers
        card_ids = [
            sub.active_subscription.card_id
            for sub in enriched_list
            if getattr(sub, "active_subscription", None) and sub.active_subscription.card_id
        ]
        if card_ids:
            cards_res = await self.db.execute(
                select(ParkingCard).where(ParkingCard.id.in_(card_ids))
            )
            cards_map = {c.id: c.card_code for c in cards_res.scalars().all()}
            for sub in enriched_list:
                if (
                    getattr(sub, "active_subscription", None)
                    and sub.active_subscription.card_id in cards_map
                ):
                    code = cards_map[sub.active_subscription.card_id]
                    sub.active_subscription.card_code = code
                    sub.card_code = code

        return enriched_list, total_count

    async def delete_subscriber(self, subscriber_id: int, admin_id: int) -> None:
        """Deletes a subscriber, deletes their subscriptions, and frees any assigned cards."""
        subscriber = await self.subscriber_repo.get_by_id(subscriber_id)
        if subscriber is None:
            raise SubscriberNotFoundError("المشترك غير موجود")

        before_state = {
            "full_name": subscriber.full_name,
            "plate_number": subscriber.plate_number,
        }

        # Get all subscriptions for this subscriber
        sub_res = await self.db.execute(
            select(Subscription).where(Subscription.subscriber_id == subscriber_id)
        )
        subscriptions = sub_res.scalars().all()
        sub_ids = [s.id for s in subscriptions]

        # Money in a settled month is closed.
        from services.settlement_service import SettlementService
        await SettlementService(self.db).ensure_subscriptions_unlocked(list(subscriptions))

        # Free all linked cards back to AVAILABLE
        card_ids = [s.card_id for s in subscriptions if s.card_id]
        if card_ids:
            cards_res = await self.db.execute(
                select(ParkingCard).where(ParkingCard.id.in_(card_ids))
            )
            for card in cards_res.scalars().all():
                card.status = CardStatus.AVAILABLE

        if sub_ids:
            # Break self-referencing foreign keys on subscriptions
            await self.db.execute(
                update(Subscription)
                .where(Subscription.subscriber_id == subscriber_id)
                .values(previous_subscription_id=None)
            )
            # Unlink any parking sessions linked to these subscriptions
            await self.db.execute(
                update(ParkingSession)
                .where(ParkingSession.subscription_id.in_(sub_ids))
                .values(subscription_id=None)
            )
            # Explicitly delete all subscriptions
            await self.db.execute(
                delete(Subscription).where(Subscription.subscriber_id == subscriber_id)
            )
            await self.db.flush()

        # Delete subscriber
        await self.db.delete(subscriber)
        await self.db.commit()

        if self.audit_service:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SUBSCRIBER_DELETED",
                entity_type="subscriber",
                entity_id=subscriber_id,
                before=before_state,
                after=None,
            )


__all__ = ["SubscriberService"]

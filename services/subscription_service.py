import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from sqlalchemy import select, update, func, text
from sqlalchemy.ext.asyncio import AsyncSession

from models.subscription import Subscription, SubscriptionStatus
from models.subscriber import Subscriber
from models.parking_card import ParkingCard, CardStatus
from models.subscription_plan import SubscriptionPlan
from models.parking_session import ParkingSession
from models.user import User
from repositories.subscription_plan_repo import SubscriptionPlanRepository
from repositories.subscription_repo import SubscriptionRepository
from schemas.subscriptions import (
    SubscriptionCreate,
    SubscriptionRenew,
    SubscriptionUpdate,
    SubscriptionDashboardStats,
)
from services.audit_service import AuditService
from services.card_service import CardService
from services.exceptions import (
    ClubCardNotAllowedError,
    PlanNotFoundError,
    PlanNotActiveError,
    CardNotFoundError,
    CardNotAvailableError,
    SubscriberNotFoundError,
    SubscriptionNotFoundError,
    SubscriptionNotActiveError,
    SubscriberAlreadyHasActiveSubscriptionError,
    InvalidSubscriptionPeriodError,
)
from utils.grace import grace_cutoff, renewal_start
from utils.time import cairo_now, cairo_today_start


class SubscriptionService:
    def __init__(
        self,
        db: AsyncSession,
        subscription_repo: SubscriptionRepository,
        plan_repo: SubscriptionPlanRepository,
        card_service: CardService,
        audit_service: AuditService,
    ):
        self.db = db
        self.subscription_repo = subscription_repo
        self.plan_repo = plan_repo
        self.card_service = card_service
        self.audit_service = audit_service

    async def get_active_for_card(self, card_id: int) -> Subscription | None:
        """Silently fetches active subscription for a card without raising exceptions."""
        try:
            today = cairo_now().date()
            return await self.subscription_repo.get_active_for_card(card_id, today)
        except Exception:
            return None

    async def check_daily_limit(self, subscription: Subscription) -> bool:
        """Returns True if the vehicle has not yet exceeded max daily entries for its plan."""
        plan = await self.plan_repo.get_by_id(subscription.plan_id)
        if not plan or plan.max_entries_per_day is None:
            return True

        day_start_utc = cairo_today_start()
        day_end_utc = day_start_utc + timedelta(days=1)
        count = await self.subscription_repo.count_daily_entries(
            subscription.id, day_start_utc, day_end_utc
        )
        return count < plan.max_entries_per_day

    @staticmethod
    def _status_for(start: date, end: date, today: date) -> SubscriptionStatus:
        """Status of a newly entered period; an old one that is over is kept as history."""
        if start > today:
            return SubscriptionStatus.PENDING
        return SubscriptionStatus.EXPIRED if end < grace_cutoff(today) else SubscriptionStatus.ACTIVE

    async def create_subscription(
        self, data: SubscriptionCreate, admin_id: int, commit: bool = True
    ) -> Subscription:
        """Creates and activates a new subscription, linking a card to a subscriber.

        commit=False flushes and logs but leaves the transaction to the caller."""
        plan = None
        if data.plan_id:
            plan = await self.plan_repo.get_by_id(data.plan_id)
            if plan is None:
                raise PlanNotFoundError("Subscription plan not found")
            if not plan.is_active:
                raise PlanNotActiveError("Subscription plan is not active")
        else:
            # Look for existing custom plan or create one
            custom_res = await self.db.execute(
                select(SubscriptionPlan).where(SubscriptionPlan.label.ilike("%اشتراك مخصص%")).limit(1)
            )
            plan = custom_res.scalars().first()
            if not plan:
                plan = SubscriptionPlan(
                    label="اشتراك مخصص (سعر حر)",
                    duration_days=data.duration_days or 30,
                    price_piastres=data.amount_paid_piastres,
                    is_active=True,
                    created_by=admin_id,
                )
                self.db.add(plan)
                await self.db.flush()

        # Fetch card by card_code or card_id
        card = None
        if data.card_code:
            card_code_clean = str(data.card_code).strip()
            result = await self.db.execute(
                select(ParkingCard).where(ParkingCard.card_code == card_code_clean).limit(1)
            )
            card = result.scalars().first()
        elif data.card_id:
            result = await self.db.execute(
                select(ParkingCard).where(ParkingCard.id == data.card_id).limit(1)
            )
            card = result.scalars().first()
        else:
            raise CardNotFoundError("يجب إدخال كود الكارت")

        if card is None:
            raise CardNotFoundError(f"الكارت رقم '{data.card_code or data.card_id}' غير موجود بالنظام")
        if card.card_type == "CLUB":
            raise ClubCardNotAllowedError()
        if card.status != CardStatus.AVAILABLE:
            raise CardNotAvailableError(f"الكارت رقم '{card.card_code}' غير متاح أو مستخدم بالفعل")
        # A card reserved by a future (PENDING) subscription stays AVAILABLE
        # until it starts; don't hand it to someone else meanwhile.
        reserved = await self.db.execute(
            select(Subscription.id).where(
                Subscription.card_id == card.id,
                Subscription.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING]),
            ).limit(1)
        )
        if reserved.scalar() is not None:
            raise CardNotAvailableError(f"الكارت رقم '{card.card_code}' محجوز لاشتراك آخر")

        # Check subscriber existence
        sub_res = await self.db.execute(
            select(Subscriber).where(Subscriber.id == data.subscriber_id).limit(1)
        )
        subscriber = sub_res.scalars().first()
        if subscriber is None:
            raise SubscriberNotFoundError("المشترك غير موجود")

        # Check active subscription uniqueness
        existing_sub = await self.subscription_repo.get_active_for_subscriber(data.subscriber_id)
        if existing_sub is not None:
            raise SubscriberAlreadyHasActiveSubscriptionError(
                "المشترك لديه بالفعل اشتراك نشط أو معلق"
            )

        today = cairo_now().date()
        if data.end_date:
            end_date = data.end_date
        else:
            import calendar
            last_day_num = calendar.monthrange(data.start_date.year, data.start_date.month)[1]
            end_date = date(data.start_date.year, data.start_date.month, last_day_num)

        if end_date < data.start_date:
            raise InvalidSubscriptionPeriodError("يجب أن يكون تاريخ النهاية بعد تاريخ البداية")

        status = self._status_for(data.start_date, end_date, today)

        subscription = await self.subscription_repo.create(
            subscriber_id=data.subscriber_id,
            plan_id=plan.id,
            card_id=card.id,
            plate_number=subscriber.plate_number,
            start_date=data.start_date,
            end_date=end_date,
            status=status,
            amount_paid_piastres=data.amount_paid_piastres,
            plan_price_snapshot=data.amount_paid_piastres if not data.plan_id else plan.price_piastres,
            paid_at=datetime.utcnow(),
            collected_by=data.collected_by if data.collected_by is not None else admin_id,
            renewal_count=0,
            previous_subscription_id=None,
            notes=data.notes,
        )

        if status == SubscriptionStatus.EXPIRED:
            subscription.ended_at = datetime.utcnow()
        if status == SubscriptionStatus.ACTIVE and self.card_service:
            await self.card_service.set_status(card, CardStatus.IN_USE)

        if commit:
            await self.db.commit()
            await self.db.refresh(subscription)
        else:
            await self.db.flush()

        if self.audit_service:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SUBSCRIPTION_CREATED",
                entity_type="subscription",
                entity_id=subscription.id,
                before=None,
                after={
                    "subscriber_id": subscription.subscriber_id,
                    "plan_id": subscription.plan_id,
                    "card_id": subscription.card_id,
                    "card_code": card.card_code,
                    "end_date": subscription.end_date.isoformat(),
                    "amount_paid_piastres": subscription.amount_paid_piastres,
                },
            )
            if commit:
                await self.db.commit()  # persist the audit row written after the main commit

        return subscription

    async def _custom_plan(self, admin_id: int, price_piastres: int, duration_days: int = 30) -> SubscriptionPlan:
        res = await self.db.execute(
            select(SubscriptionPlan).where(SubscriptionPlan.label.ilike("%اشتراك مخصص%")).limit(1)
        )
        plan = res.scalars().first()
        if plan is None:
            plan = SubscriptionPlan(label="اشتراك مخصص (سعر حر)", duration_days=duration_days,
                                    price_piastres=price_piastres, is_active=True, created_by=admin_id)
            self.db.add(plan)
            await self.db.flush()
        return plan

    async def renewal_blocker(self, old_sub: Subscription) -> str | None:
        """Why this subscription can't be renewed from, or None. Shared by single and bulk renewal."""
        latest = await self.subscription_repo.get_latest_for_subscriber(old_sub.subscriber_id)
        if latest is not None and latest.id != old_sub.id:
            if latest.status == SubscriptionStatus.PENDING:
                return f"اشتراك المشترك مجدد بالفعل حتى {latest.end_date:%Y/%m/%d}"
            return "يوجد اشتراك أحدث لهذا المشترك، ويكون التجديد من آخر اشتراك"
        if old_sub.card_id:
            other = await self._card_holder(old_sub.card_id, exclude_subscriber_id=old_sub.subscriber_id)
            if other is not None:
                return f"كارت هذا الاشتراك أصبح مع المشترك «{other}»، اختر كارتاً آخر"
        return None

    async def _card_holder(self, card_id: int, exclude_subscriber_id: int | None = None) -> str | None:
        """Name of another subscriber holding this card in a running/future subscription."""
        q = (
            select(Subscriber.full_name)
            .join(Subscription, Subscription.subscriber_id == Subscriber.id)
            .where(Subscription.card_id == card_id,
                   Subscription.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING]))
        )
        if exclude_subscriber_id is not None:
            q = q.where(Subscription.subscriber_id != exclude_subscriber_id)
        return (await self.db.execute(q.limit(1))).scalar()

    async def _card_has_open_session(self, card_id: int) -> bool:
        res = await self.db.execute(
            select(ParkingSession.id).where(ParkingSession.card_id == card_id,
                                            ParkingSession.exit_time.is_(None)).limit(1)
        )
        return res.scalar() is not None

    async def renew_subscription(
        self, subscription_id: int, data: SubscriptionRenew, admin_id: int, commit: bool = True
    ) -> Subscription:
        """Renews the subscriber's latest subscription (ACTIVE, EXPIRED, or an
        already-paid PENDING one), optionally with another plan or card."""
        old_sub = await self.subscription_repo.get_by_id(subscription_id)
        if old_sub is None:
            raise SubscriptionNotFoundError("الاشتراك غير موجود")
        if old_sub.status not in (SubscriptionStatus.ACTIVE, SubscriptionStatus.EXPIRED, SubscriptionStatus.PENDING):
            raise SubscriptionNotActiveError("هذا الاشتراك ملغي، أنشئ اشتراكاً جديداً بدلاً من التجديد")
        latest = await self.subscription_repo.get_latest_for_subscriber(old_sub.subscriber_id)
        if latest is not None and latest.id != old_sub.id:
            raise SubscriptionNotActiveError(
                f"اشتراك المشترك مجدد بالفعل حتى {latest.end_date:%Y/%m/%d}" if latest.status == SubscriptionStatus.PENDING
                else "يوجد اشتراك أحدث لهذا المشترك، ويكون التجديد من آخر اشتراك")

        # Plan
        if data.use_custom_plan:
            plan = await self._custom_plan(admin_id, data.amount_paid_piastres)
        else:
            plan = await self.plan_repo.get_by_id(data.plan_id if data.plan_id is not None else old_sub.plan_id)
            if plan is None:
                raise PlanNotFoundError("الباقة غير موجودة")
            if not plan.is_active:
                raise PlanNotActiveError(f"باقة «{plan.label}» متوقفة، اختر باقة أخرى")

        # Period
        today = cairo_now().date()
        if data.start_date:
            new_start = data.start_date
        else:
            new_start = renewal_start(old_sub, today)
        if data.end_date:
            new_end = data.end_date
        else:
            import calendar
            new_end = date(new_start.year, new_start.month, calendar.monthrange(new_start.year, new_start.month)[1])
        if new_end < new_start:
            raise InvalidSubscriptionPeriodError("يجب أن يكون تاريخ النهاية بعد تاريخ البداية")
        if new_start != today and new_start <= old_sub.end_date:
            raise InvalidSubscriptionPeriodError(
                f"يجب أن يبدأ التجديد بعد نهاية الاشتراك الحالي ({old_sub.end_date:%Y/%m/%d}) أو من اليوم")
        if old_sub.status == SubscriptionStatus.PENDING and new_start <= old_sub.end_date:
            raise InvalidSubscriptionPeriodError(
                f"توجد فترة مدفوعة حتى {old_sub.end_date:%Y/%m/%d}، ويجب أن يبدأ التجديد بعدها")
        new_status = self._status_for(new_start, new_end, today)

        # Card: the same one by default, or a replacement
        old_card = None
        if old_sub.card_id:
            old_card = (await self.db.execute(
                select(ParkingCard).where(ParkingCard.id == old_sub.card_id).limit(1))).scalars().first()
        card = old_card
        if data.card_code and (old_card is None or data.card_code.strip() != old_card.card_code):
            code = data.card_code.strip()
            card = (await self.db.execute(
                select(ParkingCard).where(ParkingCard.card_code == code).limit(1))).scalars().first()
            if card is None:
                raise CardNotFoundError(f"الكارت رقم '{code}' غير موجود بالنظام")
            taken_by = await self._card_holder(card.id, exclude_subscriber_id=old_sub.subscriber_id)
            if taken_by is not None:
                raise CardNotAvailableError(f"الكارت رقم '{card.card_code}' مع المشترك «{taken_by}»")
            if card.card_type == "CLUB":
                raise ClubCardNotAllowedError()
            if card.status != CardStatus.AVAILABLE:
                raise CardNotAvailableError(f"الكارت رقم '{card.card_code}' غير متاح أو مستخدم بالفعل")
        if card is None:
            raise CardNotFoundError("لا يوجد كارت لهذا الاشتراك، اختر كارتاً")
        if card.card_type == "CLUB":
            raise ClubCardNotAllowedError()
        if card.status in (CardStatus.LOST, CardStatus.DAMAGED):
            raise CardNotAvailableError(f"الكارت رقم '{card.card_code}' مسجل {'مفقود' if card.status == CardStatus.LOST else 'تالف'}، اختر كارتاً آخر")
        holder = await self._card_holder(card.id, exclude_subscriber_id=old_sub.subscriber_id)
        if holder is not None:
            raise CardNotAvailableError(f"الكارت رقم '{card.card_code}' مع المشترك «{holder}»")
        card_changed = old_card is not None and card.id != old_card.id

        new_sub = await self.subscription_repo.create(
            subscriber_id=old_sub.subscriber_id,
            plan_id=plan.id,
            card_id=card.id,
            plate_number=old_sub.plate_number,
            start_date=new_start,
            end_date=new_end,
            status=new_status,
            amount_paid_piastres=data.amount_paid_piastres,
            plan_price_snapshot=data.amount_paid_piastres if data.use_custom_plan else plan.price_piastres,
            paid_at=datetime.utcnow(),
            collected_by=data.collected_by if data.collected_by is not None else admin_id,
            renewal_count=old_sub.renewal_count + 1,
            previous_subscription_id=old_sub.id,
            notes=data.notes,
        )

        if new_status == SubscriptionStatus.EXPIRED:
            new_sub.ended_at = datetime.utcnow()
        if new_status == SubscriptionStatus.ACTIVE:
            if old_sub.status == SubscriptionStatus.ACTIVE:
                await self.subscription_repo.update_fields(
                    old_sub, status=SubscriptionStatus.EXPIRED, ended_at=datetime.utcnow())
            if self.card_service:
                await self.card_service.set_status(card, CardStatus.IN_USE)
            # The replaced card goes back to the pool unless a car is inside with it.
            if card_changed and old_card.status == CardStatus.IN_USE \
                    and not await self._card_has_open_session(old_card.id):
                if self.card_service:
                    await self.card_service.set_status(old_card, CardStatus.AVAILABLE)

        if commit:
            await self.db.commit()
            await self.db.refresh(new_sub)
        else:
            await self.db.flush()

        if self.audit_service:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SUBSCRIPTION_RENEWED",
                entity_type="subscription",
                entity_id=new_sub.id,
                before={"old_id": old_sub.id, "card_id": old_sub.card_id, "plan_id": old_sub.plan_id},
                after={"old_id": old_sub.id, "new_id": new_sub.id, "card_id": card.id, "plan_id": plan.id,
                       "start": new_start.isoformat(), "end": new_end.isoformat(),
                       "amount_paid_piastres": new_sub.amount_paid_piastres},
            )
            if commit:
                await self.db.commit()  # persist the audit row written after the main commit
        return new_sub

    async def bulk_renew_subscriptions(
        self,
        subscription_ids: list[int],
        collected_by: int,
        start_mode: str,
        admin_id: int,
        notes: str | None = None,
    ) -> tuple[list[Subscription], int, list[str]]:
        """
        Renews multiple subscriptions at once, attributing revenue to collected_by.
        Returns: (renewed_subscriptions_list, total_piastres, error_messages)
        """
        import calendar

        today = cairo_now().date()
        renewed_subs: list[Subscription] = []
        errors: list[str] = []
        total_piastres = 0

        # Verify collector exists
        collector_res = await self.db.execute(
            select(User).where(User.id == collected_by, User.is_active == True).limit(1)
        )
        collector = collector_res.scalars().first()
        if not collector:
            raise ValueError("العامل المحدد غير موجود أو غير نشط")

        for sub_id in subscription_ids:
            old_sub = await self.subscription_repo.get_by_id(sub_id)
            if not old_sub:
                errors.append(f"الاشتراك #{sub_id} غير موجود")
                continue
            if old_sub.status not in (SubscriptionStatus.ACTIVE, SubscriptionStatus.EXPIRED):
                errors.append(f"الاشتراك #{sub_id} بحالة '{old_sub.status.value}' ولا يمكن تجديده")
                continue

            # Check if this old_sub has ALREADY been renewed by an active/pending subscription
            already_renewed = await self.db.execute(
                select(Subscription.id).where(
                    Subscription.previous_subscription_id == old_sub.id,
                    Subscription.status.in_((SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING))
                ).limit(1)
            )
            if already_renewed.scalar():
                errors.append(f"الاشتراك #{sub_id} (المشترك: {old_sub.plate_number}) تم تجديده بالفعل باشتراك لاحق")
                continue
            blocker = await self.renewal_blocker(old_sub)
            if blocker:
                errors.append(f"الاشتراك #{sub_id} (المشترك: {old_sub.plate_number}): {blocker}")
                continue

            plan = await self.plan_repo.get_by_id(old_sub.plan_id)
            if not plan:
                errors.append(f"باقة الاشتراك #{sub_id} غير موجودة")
                continue

            # Calculate dates
            if start_mode == "today":
                new_start = today
            else:
                # Auto mode: continue after end_date if in future/today, or today if expired
                new_start = renewal_start(old_sub, today)

            last_day_num = calendar.monthrange(new_start.year, new_start.month)[1]
            new_end = date(new_start.year, new_start.month, last_day_num)
            new_status = SubscriptionStatus.ACTIVE if new_start <= today else SubscriptionStatus.PENDING

            # Card assignment
            card = None
            if old_sub.card_id:
                card_res = await self.db.execute(
                    select(ParkingCard).where(ParkingCard.id == old_sub.card_id).limit(1)
                )
                card = card_res.scalars().first()
            if card is not None and card.card_type == "CLUB":
                errors.append(f"الاشتراك #{sub_id}: الكارت {card.card_code} كارت جيم ولا يمكن تجديد اشتراك عليه")
                continue

            amount_piastres = plan.price_piastres
            now = datetime.utcnow()

            new_sub = await self.subscription_repo.create(
                subscriber_id=old_sub.subscriber_id,
                plan_id=plan.id,
                card_id=old_sub.card_id,
                plate_number=old_sub.plate_number,
                start_date=new_start,
                end_date=new_end,
                status=new_status,
                amount_paid_piastres=amount_piastres,
                plan_price_snapshot=plan.price_piastres,
                paid_at=now,
                collected_by=collected_by,
                renewal_count=old_sub.renewal_count + 1,
                previous_subscription_id=old_sub.id,
                notes=notes or f"تجديد جماعي بواسطة {collector.full_name or collector.username}",
            )

            if new_status == SubscriptionStatus.ACTIVE:
                if old_sub.status == SubscriptionStatus.ACTIVE:
                    await self.subscription_repo.update_fields(
                        old_sub,
                        status=SubscriptionStatus.EXPIRED,
                        ended_at=now,
                    )
                if card:
                    card.status = CardStatus.IN_USE
                    if self.card_service:
                        await self.card_service.set_status(card, CardStatus.IN_USE)

            total_piastres += amount_piastres
            renewed_subs.append(new_sub)

        await self.db.commit()

        if self.audit_service and renewed_subs:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SUBSCRIPTIONS_BULK_RENEWED",
                entity_type="subscription",
                entity_id=0,
                before={"requested_count": len(subscription_ids)},
                after={
                    "renewed_count": len(renewed_subs),
                    "collector_id": collected_by,
                    "total_piastres": total_piastres,
                },
            )

        return renewed_subs, total_piastres, errors

    async def cancel_subscription(
        self,
        subscription_id: int,
        cancel_reason: str | None,
        admin_id: int,
    ) -> Subscription:
        """Cancels an active, pending, or expired subscription and frees the card."""
        subscription = await self.subscription_repo.get_by_id(subscription_id)
        if subscription is None:
            raise SubscriptionNotFoundError("Subscription not found")
        if subscription.status not in (SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING, SubscriptionStatus.EXPIRED):
            raise SubscriptionNotActiveError("Subscription is not active, pending, or expired")

        result = await self.db.execute(
            select(ParkingCard).where(ParkingCard.id == subscription.card_id).limit(1)
        )
        card = result.scalars().first()

        old_status = subscription.status.value
        now = datetime.utcnow()
        await self.subscription_repo.update_fields(
            subscription,
            status=SubscriptionStatus.CANCELLED,
            ended_at=now,
            cancel_reason=cancel_reason,
        )

        if card:
            card.status = CardStatus.AVAILABLE
            if self.card_service:
                await self.card_service.set_status(card, CardStatus.AVAILABLE)

        await self.db.commit()
        await self.db.refresh(subscription)

        if self.audit_service:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SUBSCRIPTION_CANCELLED",
                entity_type="subscription",
                entity_id=subscription.id,
                before={"status": old_status},
                after={"status": "CANCELLED", "cancel_reason": cancel_reason},
            )
        return subscription

    async def update_subscription(
        self, subscription_id: int, data: SubscriptionUpdate, admin_id: int
    ) -> Subscription:
        """The admin corrects a subscription. The status follows the new dates and the
        cards follow the status. Settled money (amount, collector) can't change."""
        sub = (await self.db.execute(
            select(Subscription).where(Subscription.id == subscription_id).with_for_update()
        )).scalars().first()
        if sub is None:
            raise SubscriptionNotFoundError("الاشتراك غير موجود")
        if sub.status == SubscriptionStatus.CANCELLED:
            raise SubscriptionNotActiveError("هذا الاشتراك ملغي ولا يمكن تعديله")

        live = (SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING)
        others = list((await self.db.execute(
            select(Subscription).where(Subscription.subscriber_id == sub.subscriber_id,
                                       Subscription.id != sub.id, Subscription.status.in_(live))
        )).scalars().all())
        changes: dict = {}

        # Money
        amount = sub.amount_paid_piastres if data.amount_paid_piastres is None else data.amount_paid_piastres
        collector_id = data.collected_by or sub.collected_by
        if amount != sub.amount_paid_piastres or collector_id != sub.collected_by:
            from services.settlement_service import SettlementService
            # The larger amount, so a free subscription can't get money in a settled month either.
            await SettlementService(self.db).ensure_subscriptions_unlocked([SimpleNamespace(
                amount_paid_piastres=max(amount, sub.amount_paid_piastres),
                paid_at=sub.paid_at, created_at=sub.created_at)])
        if collector_id != sub.collected_by:
            collector = await self.db.get(User, collector_id)
            if collector is None or not collector.is_active:
                raise ValueError("المحصّل المحدد غير موجود أو غير نشط")
            changes["collected_by"] = collector_id
        if amount != sub.amount_paid_piastres:
            changes["amount_paid_piastres"] = amount

        # Plan
        plan = await self.plan_repo.get_by_id(data.plan_id or sub.plan_id)
        if plan is None:
            raise PlanNotFoundError("الباقة غير موجودة")
        if plan.id != sub.plan_id:
            if not plan.is_active:
                raise PlanNotActiveError(f"باقة «{plan.label}» متوقفة، اختر باقة أخرى")
            changes["plan_id"] = plan.id
        if "اشتراك مخصص" in (plan.label or ""):
            snapshot = amount if changes else sub.plan_price_snapshot
        else:
            snapshot = plan.price_piastres if "plan_id" in changes else sub.plan_price_snapshot
        if snapshot != sub.plan_price_snapshot:
            changes["plan_price_snapshot"] = snapshot

        # Period and status
        today = cairo_now().date()
        start, end = data.start_date or sub.start_date, data.end_date or sub.end_date
        status = sub.status
        if (start, end) != (sub.start_date, sub.end_date):
            if end < start:
                raise InvalidSubscriptionPeriodError("يجب أن يكون تاريخ النهاية بعد تاريخ البداية")
            if start > today:
                status = SubscriptionStatus.PENDING
            elif end >= today:
                status = SubscriptionStatus.ACTIVE
            elif end >= grace_cutoff(today) and not (sub.status == SubscriptionStatus.EXPIRED and others):
                status = SubscriptionStatus.ACTIVE
            else:
                status = SubscriptionStatus.EXPIRED
            if status in live:
                for o in others:
                    if start <= o.end_date and o.start_date <= end:
                        raise InvalidSubscriptionPeriodError(
                            f"تتداخل هذه الفترة مع اشتراك آخر للمشترك نفسه "
                            f"من {o.start_date:%Y/%m/%d} إلى {o.end_date:%Y/%m/%d}")
            changes.update({k: v for k, v in (("start_date", start), ("end_date", end), ("status", status))
                            if v != getattr(sub, k)})
            if "status" in changes:
                changes["ended_at"] = datetime.utcnow() if status == SubscriptionStatus.EXPIRED else None

        # Card
        old_card = await self.db.get(ParkingCard, sub.card_id)
        card = old_card
        code = (data.card_code or "").strip()
        if code and (old_card is None or code != old_card.card_code):
            card = (await self.db.execute(
                select(ParkingCard).where(ParkingCard.card_code == code).with_for_update()
            )).scalars().first()
            if card is None:
                raise CardNotFoundError(f"الكارت رقم '{code}' غير موجود بالنظام")
            if card.card_type == "CLUB":
                raise ClubCardNotAllowedError()
            changes["card_id"] = card.id
        card_changed = "card_id" in changes
        if status in live and card is not None and (card_changed or sub.status not in live):
            holder = await self._card_holder(card.id, exclude_subscriber_id=sub.subscriber_id)
            if holder is not None:
                raise CardNotAvailableError(f"الكارت رقم '{card.card_code}' مع المشترك «{holder}»")
            if card.status in (CardStatus.LOST, CardStatus.DAMAGED):
                raise CardNotAvailableError(
                    f"الكارت رقم '{card.card_code}' مسجل "
                    f"{'مفقود' if card.status == CardStatus.LOST else 'تالف'}، اختر كارتاً آخر")
            if card_changed and card.status != CardStatus.AVAILABLE and all(o.card_id != card.id for o in others):
                raise CardNotAvailableError(f"الكارت رقم '{card.card_code}' غير متاح أو مستخدم بالفعل")

        if data.notes is not None and (data.notes.strip() or None) != sub.notes:
            changes["notes"] = data.notes.strip() or None
        if not changes:
            return sub

        def plain(v):
            return v.isoformat() if isinstance(v, (date, datetime)) else getattr(v, "value", v)

        before = {k: plain(getattr(sub, k)) for k in changes}
        after = {k: plain(v) for k, v in changes.items()}
        # An already-paid next period on the replaced card moves to the new one too,
        # or the customer would be left with a card that stops working.
        if card_changed and sub.status in live and status in live:
            moved = [o for o in others if o.status == SubscriptionStatus.PENDING and o.card_id == sub.card_id]
            for o in moved:
                o.card_id = card.id
            if moved:
                after["card_moved_for_subscriptions"] = [o.id for o in moved]
        await self.subscription_repo.update_fields(sub, **changes)

        if status == SubscriptionStatus.ACTIVE and card is not None and card.status == CardStatus.AVAILABLE:
            await self.card_service.set_status(card, CardStatus.IN_USE)
        for c in {c.id: c for c in (old_card, card) if c is not None}.values():
            if c.status == CardStatus.IN_USE and ("card_id" in changes or "status" in changes) \
                    and not await self._card_has_open_session(c.id) and not await self._card_in_active_sub(c.id):
                await self.card_service.set_status(c, CardStatus.AVAILABLE)

        await self.audit_service.log(
            actor_id=admin_id, action="SUBSCRIPTION_UPDATED", entity_type="subscription",
            entity_id=sub.id, before=before, after=after)
        await self.db.commit()
        await self.db.refresh(sub)
        return sub

    async def _card_in_active_sub(self, card_id: int) -> bool:
        return (await self.db.execute(
            select(Subscription.id).where(Subscription.card_id == card_id,
                                          Subscription.status == SubscriptionStatus.ACTIVE).limit(1)
        )).scalar() is not None

    async def expire_overdue_subscriptions(self) -> int:
        """Marks active subscriptions past their grace days as EXPIRED and frees cards."""
        today = cairo_now().date()
        count = await self.subscription_repo.bulk_expire_overdue(today)
        await self.db.commit()
        return count

    async def activate_pending_subscriptions(self) -> int:
        """Activates pending subscriptions whose start date has arrived."""
        today = cairo_now().date()
        count = await self.subscription_repo.bulk_activate_pending(today)
        await self.db.commit()
        return count

    async def get_dashboard_stats(self) -> SubscriptionDashboardStats:
        """Returns concurrent dashboard counts for active, expiring, and unrenewed subscriptions."""
        today = cairo_now().date()
        threshold = today + timedelta(days=7)

        async def get_active_count():
            try:
                res = await self.db.execute(
                    select(func.count()).select_from(Subscription).where(
                        Subscription.status == SubscriptionStatus.ACTIVE
                    )
                )
                return res.scalar_one()
            except Exception:
                return 0

        async def get_expiring_count():
            try:
                subs = await self.subscription_repo.get_expiring_soon(threshold)
                return len(subs)
            except Exception:
                return 0

        async def get_expired_unrenewed_count():
            try:
                # Expired subscriptions that have not been renewed
                subquery = select(Subscription.previous_subscription_id).where(
                    Subscription.previous_subscription_id.is_not(None)
                )
                res = await self.db.execute(
                    select(func.count()).select_from(Subscription).where(
                        Subscription.status == SubscriptionStatus.EXPIRED,
                        Subscription.id.not_in(subquery),
                    )
                )
                return res.scalar_one()
            except Exception:
                return 0

        async def get_total_subscribers():
            try:
                res = await self.db.execute(select(func.count()).select_from(Subscriber))
                return res.scalar_one()
            except Exception:
                return 0

        active_cnt, expiring_cnt, unrenewed_cnt, total_subs = await asyncio.gather(
            get_active_count(),
            get_expiring_count(),
            get_expired_unrenewed_count(),
            get_total_subscribers(),
        )

        return SubscriptionDashboardStats(
            active_subscriptions_count=active_cnt,
            expiring_soon_count=expiring_cnt,
            expired_unrenewed_count=unrenewed_cnt,
            total_subscribers=total_subs,
        )

        return SubscriptionDashboardStats(
            active_subscriptions_count=active_cnt,
            expiring_soon_count=expiring_cnt,
            expired_unrenewed_count=unrenewed_cnt,
        )

    async def delete_subscription(self, subscription_id: int, admin_id: int) -> None:
        """Deletes a subscription and frees any linked card back to AVAILABLE status."""
        sub = await self.subscription_repo.get_by_id(subscription_id)
        if sub is None:
            raise SubscriptionNotFoundError("الاشتراك غير موجود")

        # Money in a settled month is closed.
        from services.settlement_service import SettlementService
        await SettlementService(self.db).ensure_subscriptions_unlocked([sub])

        # Free card if assigned
        if sub.card_id:
            card_res = await self.db.execute(
                select(ParkingCard).where(ParkingCard.id == sub.card_id).limit(1)
            )
            card = card_res.scalars().first()
            if card:
                card.status = CardStatus.AVAILABLE

        before_state = {
            "subscriber_id": sub.subscriber_id,
            "card_id": sub.card_id,
            "status": sub.status.value if hasattr(sub.status, "value") else str(sub.status),
            "start_date": str(sub.start_date),
            "end_date": str(sub.end_date),
            "amount_paid_piastres": sub.amount_paid_piastres,
            "paid_at": str(sub.paid_at or sub.created_at),
            "collected_by": sub.collected_by,
        }

        # Nullify references in any renewed subscription pointing to this one
        await self.db.execute(
            update(Subscription)
            .where(Subscription.previous_subscription_id == subscription_id)
            .values(previous_subscription_id=None)
        )
        # Nullify references in parking_sessions
        await self.db.execute(
            update(ParkingSession)
            .where(ParkingSession.subscription_id == subscription_id)
            .values(subscription_id=None)
        )
        await self.db.flush()

        await self.db.delete(sub)
        await self.db.commit()

        if self.audit_service:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SUBSCRIPTION_DELETED",
                entity_type="subscription",
                entity_id=subscription_id,
                before=before_state,
                after=None,
            )


__all__ = ["SubscriptionService"]


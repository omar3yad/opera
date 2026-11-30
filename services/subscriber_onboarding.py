"""Create a subscriber and their first subscription in one transaction, so a
failed subscription (card taken, bad dates...) never leaves an orphan
subscriber behind."""
from sqlalchemy.ext.asyncio import AsyncSession

from models.subscriber import Subscriber
from models.subscription import Subscription
from repositories.subscriber_repo import SubscriberRepository
from repositories.subscription_plan_repo import SubscriptionPlanRepository
from repositories.subscription_repo import SubscriptionRepository
from schemas.subscriptions import SubscriberCreate, SubscriberOnboard, SubscriptionCreate
from services.audit_service import AuditService
from services.card_service import CardService
from services.plate_service import PlateService
from services.subscriber_service import SubscriberService
from services.subscription_service import SubscriptionService


async def onboard_subscriber(
    db: AsyncSession, data: SubscriberOnboard, admin_id: int
) -> tuple[Subscriber, Subscription]:
    audit = AuditService(db)
    subscriber_service = SubscriberService(db, SubscriberRepository(db), PlateService(), audit)
    subscription_service = SubscriptionService(
        db, SubscriptionRepository(db), SubscriptionPlanRepository(db), CardService(db), audit
    )
    try:
        subscriber = await subscriber_service.create_subscriber(
            SubscriberCreate(
                full_name=data.full_name,
                plate_number=data.plate_number,
                phone_number=data.phone_number,
                company_name=data.company_name,
                notes=data.notes,
            ),
            admin_id,
            commit=False,
        )
        subscription = await subscription_service.create_subscription(
            SubscriptionCreate(
                subscriber_id=subscriber.id,
                plan_id=data.plan_id,
                card_code=data.card_code,
                start_date=data.start_date,
                end_date=data.end_date,
                amount_paid_egp=data.amount_paid_egp,
                collected_by=data.collected_by,
                notes=data.subscription_notes,
            ),
            admin_id,
            commit=False,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await db.refresh(subscriber)
    await db.refresh(subscription)
    return subscriber, subscription


__all__ = ["onboard_subscriber"]

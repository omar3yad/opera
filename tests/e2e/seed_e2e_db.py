import asyncio, os, sys
sys.path.insert(0, os.getcwd())
from datetime import timedelta
import models  # noqa
from database import Base, engine, AsyncSessionLocal
from models.user import User, UserRole
from models.subscription_plan import SubscriptionPlan
from models.parking_card import ParkingCard, CardStatus
from models.subscriber import Subscriber
from models.subscription import Subscription, SubscriptionStatus
from services.auth_service import AuthService
from config import get_settings
from utils.time import cairo_now

async def main():
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.drop_all); await c.run_sync(Base.metadata.create_all)
    s = get_settings(); auth = AuthService(s)
    async with AsyncSessionLocal() as db:
        admin = User(username="admin", full_name="مدير الجراج", role=UserRole.ADMIN, is_active=True, hashed_password=auth.hash_password("pass12345"))
        op = User(username="exit1", full_name="عامل الخروج", role=UserRole.OPERATOR, gate_number=2, is_active=True, hashed_password=auth.hash_password("pass12345"))
        db.add_all([admin, op]); await db.flush()
        db.add_all([SubscriptionPlan(label="العادي", duration_days=30, price_piastres=150000, is_active=True, created_by=admin.id),
                    SubscriptionPlan(label="اشتراك داخلي", duration_days=30, price_piastres=200000, is_active=True, created_by=admin.id)])
        db.add_all([ParkingCard(card_code=f"{3100+i}", status=CardStatus.AVAILABLE) for i in range(10)])
        db.add(ParkingCard(card_code="LOST1", status=CardStatus.LOST))
        old = Subscriber(full_name="عمر أيمن", plate_number="ع م ر 321")
        db.add(old); await db.flush()
        c = ParkingCard(card_code="3200", status=CardStatus.AVAILABLE); db.add(c); await db.flush()
        t = cairo_now().date()
        db.add(Subscription(subscriber_id=old.id, plan_id=1, card_id=c.id, plate_number=old.plate_number, status=SubscriptionStatus.EXPIRED,
                            start_date=t - timedelta(days=60), end_date=t - timedelta(days=30), amount_paid_piastres=150000, plan_price_snapshot=150000))
        await db.commit()
    print("seeded")
asyncio.run(main())

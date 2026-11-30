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
        # Renewal scenarios
        def card(code, st=CardStatus.AVAILABLE):
            c = ParkingCard(card_code=code, status=st); db.add(c); return c
        c_sami, c_mona, c_cust = card("3300", CardStatus.IN_USE), card("3301", CardStatus.IN_USE), card("3302")
        sami = Subscriber(full_name="سامي فؤاد", plate_number="س ا م 55")
        mona = Subscriber(full_name="منى سعيد", plate_number="م ن ى 66")
        hany = Subscriber(full_name="هاني رأفت", plate_number="ه ا ن 77")
        cust = Subscriber(full_name="شركة النور", plate_number="ن و ر 88")
        db.add_all([sami, mona, hany, cust]); await db.flush()
        def sub(who, c, st, s_off, e_off, plan_id=1, amount=150000):
            db.add(Subscription(subscriber_id=who.id, plan_id=plan_id, card_id=c.id, plate_number=who.plate_number,
                                status=st, start_date=t + timedelta(days=s_off), end_date=t + timedelta(days=e_off),
                                amount_paid_piastres=amount, plan_price_snapshot=amount))
        sub(sami, c_sami, SubscriptionStatus.ACTIVE, -25, 5)
        sub(mona, c_mona, SubscriptionStatus.EXPIRED, -70, -40)
        sub(hany, c_mona, SubscriptionStatus.ACTIVE, -10, 20)      # Mona's old card now belongs to Hany
        sub(cust, c_cust, SubscriptionStatus.EXPIRED, -40, -10)
        await db.commit()
    print("seeded")
asyncio.run(main())

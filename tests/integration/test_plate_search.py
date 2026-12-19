"""Searching by plate: the camera used to store 9271 as "1 7 2 9"."""
from datetime import datetime

import pytest
from sqlalchemy import select

from models.parking_session import ParkingSession, SessionStatus
from repositories.session_repo import ParkingSessionRepository
from services.plate_service import PlateService

ROWS = {"cam_old": "ى ق أ 1 7 2 9", "cam_new": "ى ق أ 9271", "typed": "ص ط ج 265", "other": "ب م 1729", "h": "ھ أ ع 5 4 2"}


async def _seed(db):
    from models.parking_card import CardStatus, ParkingCard
    from models.shift import Shift
    from models.user import User, UserRole
    u = User(full_name="x", username="x", hashed_password="x", role=UserRole.OPERATOR, gate_number=1, is_active=True)
    db.add(u)
    await db.flush()
    sh = Shift(operator_id=u.id, gate_number=1, started_at=datetime.utcnow(), opening_cash_egp=0)
    db.add(sh)
    await db.flush()
    for code, plate in ROWS.items():
        card = ParkingCard(card_code=code, status=CardStatus.IN_USE)
        db.add(card)
        await db.flush()
        db.add(ParkingSession(card_id=card.id, card_code=code, gate_number=1, shift_id=sh.id, operator_id=u.id,
                              plate_number=plate, entry_time=datetime.utcnow(), status=SessionStatus.ACTIVE))
    await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("term,found", [
    ("9271", {"cam_old", "cam_new"}), ("٩٢٧١", {"cam_old", "cam_new"}), ("927", {"cam_old", "cam_new"}),
    ("1729", {"other"}), ("يقا", {"cam_old", "cam_new"}), ("ي ق أ ٩٢٧١", {"cam_old", "cam_new"}),
    ("9271 ى ق ا", {"cam_old", "cam_new"}), ("ى ق أ 1 7 2 9", {"cam_old"}),
    ("صطج265", {"typed"}), ("هاع 245", {"h"}), ("%", set()), ("9999", set()),
])
async def test_search(db_session, term, found):
    await _seed(db_session)
    rows = await db_session.execute(
        select(ParkingSession.card_code).where(PlateService().matches(ParkingSession.plate_number, term)))
    assert set(rows.scalars()) == found


@pytest.mark.asyncio
async def test_lost_card_needs_the_whole_plate(db_session):
    await _seed(db_session)
    repo = ParkingSessionRepository(db_session)
    assert {s.card_code for s in await repo.get_active_by_plate("ي ق ا 9271")} == {"cam_old", "cam_new"}
    assert await repo.get_active_by_plate("92") == []


def test_camera_digits_are_put_in_order():
    p = PlateService()
    assert p.from_camera("ج ف 8 8 2 3") == "ج ف 3288"
    assert p.from_camera("ف ج ع 9") == "ف ج ع 9"
    assert p.from_camera(" ب  ن ر ١٢٣٤ ") == "ب ن ر 1234"   # already joined: left as it is

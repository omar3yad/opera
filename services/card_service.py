from datetime import datetime
import re
from typing import Any
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from models.parking_card import ParkingCard, CardStatus
from services.exceptions import (
    InvalidBarcodeFormatError,
    CardNotFoundError,
    CardAlreadyActiveError,
    CardNotAvailableError,
    CardHasNoActiveSessionError,
    CardTypeChangeNotAllowedError,
)

class CardService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def normalize_code(self, raw: str) -> str:
        """Strips raw string, uppercases it, and validates format."""
        if not raw:
            raise InvalidBarcodeFormatError("Barcode is empty")
        normalized = raw.strip().upper()
        if not re.match(r"^[A-Z0-9\-_]{1,50}$", normalized):
            raise InvalidBarcodeFormatError(f"Invalid barcode: '{raw[:20]}'")
        return normalized

    async def get_by_code(self, card_code: str) -> ParkingCard:
        """Normalizes card_code, queries database, and returns ParkingCard or raises CardNotFoundError."""
        normalized = self.normalize_code(card_code)
        result = await self.db.execute(
            select(ParkingCard).where(ParkingCard.card_code == normalized).limit(1)
        )
        card = result.scalars().first()
        if not card:
            raise CardNotFoundError(f"Card '{card_code}' not found")
        return card

    async def validate_for_entry(self, card_code: str) -> ParkingCard:
        """Validates that a card is available to open a new entry session."""
        card = await self.get_by_code(card_code)
        if card.status == CardStatus.IN_USE:
            raise CardAlreadyActiveError(f"Card '{card_code}' is already active")
        if card.status in (CardStatus.LOST, CardStatus.DAMAGED):
            raise CardNotAvailableError(f"Card '{card_code}' is {card.status.value}")
        return card

    async def validate_for_exit(self, card_code: str, session_repo: Any) -> Any:
        """Validates that a card has an active session to close on exit."""
        card = await self.get_by_code(card_code)
        session = await session_repo.get_active_by_card_id(card.id)
        if not session:
            raise CardHasNoActiveSessionError(f"Card '{card_code}' has no active session")
        return session

    async def set_status(self, card: ParkingCard, status: CardStatus) -> ParkingCard:
        """Updates the status and last_seen_at timestamp of a card, flushing changes."""
        card.status = status
        card.last_seen_at = datetime.utcnow()
        await self.db.flush()
        return card

    async def set_card_type(self, card: ParkingCard, card_type: str, actor_id: int) -> ParkingCard:
        """Switch a card between REGULAR and CLUB.

        Refused while the card is inside the garage, or (for CLUB) while it
        has an ACTIVE/PENDING subscription.
        """
        from models.parking_session import ParkingSession
        from models.subscription import Subscription, SubscriptionStatus
        from services.audit_service import AuditService

        if card_type not in ("REGULAR", "CLUB"):
            raise CardTypeChangeNotAllowedError("Invalid card type")
        if card.card_type == card_type:
            return card

        open_sessions = (await self.db.execute(
            select(func.count(ParkingSession.id)).where(
                ParkingSession.card_id == card.id,
                ParkingSession.exit_time.is_(None),
            )
        )).scalar() or 0
        if open_sessions:
            raise CardTypeChangeNotAllowedError("Card has an open session")

        if card_type == "CLUB":
            live_subs = (await self.db.execute(
                select(func.count(Subscription.id)).where(
                    Subscription.card_id == card.id,
                    Subscription.status.in_((SubscriptionStatus.ACTIVE, SubscriptionStatus.PENDING)),
                )
            )).scalar() or 0
            if live_subs:
                raise CardTypeChangeNotAllowedError("Card has an active or pending subscription")

        before = card.card_type
        card.card_type = card_type
        await self.db.flush()
        await AuditService(self.db).log(
            actor_id=actor_id,
            action="CARD_TYPE_CHANGED",
            entity_type="parking_card",
            entity_id=card.id,
            before={"card_code": card.card_code, "card_type": before},
            after={"card_code": card.card_code, "card_type": card_type},
        )
        await self.db.commit()
        await self.db.refresh(card)
        return card


__all__ = ["CardService"]

"""Monthly settlement (تسوية): the manager checks one month of cash against
the accountant's paper book and closes it.

Two kinds, settled separately:
- PARKING: the money of every shift that was OPENED in that month
  (cars exited in the shift, by exit_shift_id).
- SUBSCRIPTIONS: every subscription PAID in that month.

A settlement can be made any time, also before the month ends. It covers
what was recorded up to the moment it was made (covered_until); what is
added to the month later is settled by a new settlement, so a month can have
several live settlements, one after the other. Only the newest live one of a
month can be cancelled; cancelling keeps the row (cancelled_at set) for
history and makes its items unsettled again.
"""
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import Base
from models.mixins import TimestampMixin

SETTLEMENT_PARKING = "PARKING"
SETTLEMENT_SUBSCRIPTIONS = "SUBSCRIPTIONS"
SETTLEMENT_KINDS = (SETTLEMENT_PARKING, SETTLEMENT_SUBSCRIPTIONS)


class MonthlySettlement(Base, TimestampMixin):
    __tablename__ = "monthly_settlements"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    # First day of the settled month.
    month: Mapped[date] = mapped_column(Date, nullable=False)

    item_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    system_total_piastres: Mapped[int] = mapped_column(BigInteger, nullable=False)
    book_total_piastres: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # book - system: negative is a shortage (عجز), positive an overage (زيادة).
    difference_piastres: Mapped[int] = mapped_column(BigInteger, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    settled_by: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    settled_at: Mapped[datetime] = mapped_column(nullable=False)
    # What this settlement covers (UTC): items recorded after the month's
    # previous live settlement (covered_from; None = the month's start) and up
    # to covered_until. Subscriptions go by created_at, shifts by ended_at.
    covered_from: Mapped[datetime | None] = mapped_column(nullable=True)
    covered_until: Mapped[datetime] = mapped_column(nullable=False)

    cancelled_at: Mapped[datetime | None] = mapped_column(nullable=True)
    cancelled_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    cancel_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    lines: Mapped[list["SettlementLine"]] = relationship(
        back_populates="settlement",
        cascade="all, delete-orphan",
        order_by="SettlementLine.id",
        lazy="selectin",
    )

    __table_args__ = (
        CheckConstraint("kind IN ('PARKING', 'SUBSCRIPTIONS')", name="ck_monthly_settlements_kind"),
        Index("ix_monthly_settlements_kind_month", "kind", "month"),
    )

    @property
    def is_live(self) -> bool:
        return self.cancelled_at is None


class SettlementLine(Base):
    """One person's part of a settlement: a cashier (parking) or the person
    who collected the subscriptions."""

    __tablename__ = "settlement_lines"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    settlement_id: Mapped[int] = mapped_column(
        ForeignKey("monthly_settlements.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Name at settlement time, so the printout stays right if the user is renamed.
    user_name: Mapped[str] = mapped_column(String(150), nullable=False)
    item_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    system_piastres: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # What the paper book says for this person; empty when only a total was entered.
    book_piastres: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    settlement: Mapped[MonthlySettlement] = relationship(back_populates="lines")

    @property
    def difference_piastres(self) -> int | None:
        if self.book_piastres is None:
            return None
        return self.book_piastres - self.system_piastres


__all__ = [
    "MonthlySettlement",
    "SettlementLine",
    "SETTLEMENT_PARKING",
    "SETTLEMENT_SUBSCRIPTIONS",
    "SETTLEMENT_KINDS",
]

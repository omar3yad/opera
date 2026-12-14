"""Manual collection (تحصيل يدوي): money an exit-gate worker takes during a
shift that is not a car exit, with the reason. It is added to the shift's
total, so the worker owes it like any other money in the shift.

The worker may cancel their own entry while the shift is still open (a typo,
for example). Cancelling keeps the row (cancelled_at set) so the admin sees it.
"""
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from models.mixins import TimestampMixin


class ManualCollection(Base, TimestampMixin):
    __tablename__ = "manual_collections"
    __table_args__ = (CheckConstraint("amount_piastres > 0", name="ck_manual_collections_amount_positive"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    shift_id: Mapped[int] = mapped_column(ForeignKey("shifts.id"), nullable=False, index=True)
    operator_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    amount_piastres: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    collected_at: Mapped[datetime] = mapped_column(nullable=False)  # UTC
    cancelled_at: Mapped[datetime | None] = mapped_column(nullable=True)  # UTC
    cancelled_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


__all__ = ["ManualCollection"]

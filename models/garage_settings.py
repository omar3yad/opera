"""Garage-wide settings the admin changes from the UI (single row, id=1)."""
from sqlalchemy import ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from models.mixins import TimestampMixin

DEFAULT_GARAGE_CAPACITY = 1050


class GarageSettings(Base, TimestampMixin):
    __tablename__ = "garage_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    capacity: Mapped[int] = mapped_column(Integer, nullable=False, server_default=str(DEFAULT_GARAGE_CAPACITY))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

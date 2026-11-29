"""Gate cameras managed by the admin from /ui/admin/cameras.

The garage edge PC receives this configuration over its WebSocket, so camera
URLs and credentials live here instead of in a file on the garage PC.
Everything starts disabled: a gate captures only when the master switch, the
gate camera and the server-side EDGE_API_TOKEN are all set.
"""
import enum
from datetime import datetime

from sqlalchemy import Boolean, Float, ForeignKey, SmallInteger, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from models.mixins import TimestampMixin


class CameraDirection(str, enum.Enum):
    ENTRY = "ENTRY"
    EXIT = "EXIT"


class CameraAuthMode(str, enum.Enum):
    NONE = "none"
    BASIC = "basic"
    DIGEST = "digest"


class CameraSystem(Base, TimestampMixin):
    """Single row (id=1) holding the garage-wide camera switches."""

    __tablename__ = "camera_system"

    id: Mapped[int] = mapped_column(primary_key=True)
    master_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    capture_timeout_s: Mapped[float] = mapped_column(Float, nullable=False, server_default="4.0")
    save_exit_snapshot: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="1")
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class GateCamera(Base, TimestampMixin):
    __tablename__ = "gate_cameras"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    gate_number: Mapped[int] = mapped_column(SmallInteger, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    snapshot_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    auth_mode: Mapped[str] = mapped_column(String(8), nullable=False, server_default="digest")
    username: Mapped[str | None] = mapped_column(String(80), nullable=True)
    password: Mapped[str | None] = mapped_column(String(200), nullable=True)
    run_ocr: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="1")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Live status written by the server process that holds the edge socket.
    agent_conn_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    agent_node_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(nullable=True)

    # Last admin "test capture".
    last_test_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_test_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_test_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_test_plate: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_test_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_test_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_test_image_path: Mapped[str | None] = mapped_column(String(255), nullable=True)

    @property
    def is_configured(self) -> bool:
        return bool(self.snapshot_url)


__all__ = ["CameraDirection", "CameraAuthMode", "CameraSystem", "GateCamera"]

import os
from typing import Literal
import functools
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")

class Settings(BaseSettings):
    DATABASE_URL: str
    SECRET_KEY: str
    ENVIRONMENT: Literal["development", "staging", "production"]
    DEBUG: bool = False
    APP_NAME: str = "garage4u"
    JWT_EXPIRE_HOURS: int = 24
    JWT_ALGORITHM: str = "HS256"
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10
    CORS_ORIGINS: list[str] = []
    SEED_ADMIN_USERNAME: str | None = None
    SEED_ADMIN_PASSWORD: str | None = None
    SEED_ADMIN_FULL_NAME: str | None = None

    # Max club-member cars allowed inside the garage at the same time
    CLUB_MAX_ACTIVE: int = 20

    # Gym/club member cards (free entry, capacity limit). Elnady-specific; hidden when False.
    CLUB_ENABLED: bool = False

    # Display name printed on receipts and shown in the UI header
    GARAGE_NAME: str = "جراج الأوبرا"
    # Printed on subscription receipts so customers know whom to call.
    SUBSCRIPTIONS_CONTACT_NAME: str = "محمد احمد"
    SUBSCRIPTIONS_CONTACT_PHONE: str = "01000858599"

    # After a subscription's last day the customer still enters as a subscriber
    # for this many days; the entry gate shows it. 0 = no grace.
    SUBSCRIPTION_GRACE_DAYS: int = 5

    # Edge plate cameras. The garage PC dials in over WebSocket; nothing is
    # captured unless EDGE_API_TOKEN is set AND the admin enables cameras
    # from /ui/admin/cameras (stored in the DB, off by default).
    EDGE_API_TOKEN: str | None = None
    PLATE_CAPTURE_TIMEOUT_S: float = 4.0  # default; the admin can override it per garage
    PLATE_POLL_MAX_WAIT_S: float = 6.0
    EDGE_PRESENCE_TTL_S: float = 30.0
    PLATE_IMAGE_DIR: str = "media/plates"
    PLATE_IMAGE_MAX_BYTES: int = 1_500_000

    model_config = SettingsConfigDict(
        env_file=_ENV_PATH,
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    @model_validator(mode="after")
    def validate_settings(self) -> "Settings":
        if len(self.SECRET_KEY) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters")
        if self.ENVIRONMENT == "production" and self.DEBUG is True:
            raise ValueError("DEBUG must not be True in production")
        if self.JWT_EXPIRE_HOURS < 1:
            raise ValueError("JWT_EXPIRE_HOURS must be at least 1")
        if self.EDGE_API_TOKEN is not None and self.EDGE_API_TOKEN and len(self.EDGE_API_TOKEN) < 32:
            raise ValueError("EDGE_API_TOKEN must be at least 32 characters")
        if self.CLUB_MAX_ACTIVE < 0:
            raise ValueError("CLUB_MAX_ACTIVE must be >= 0")
        return self

@functools.lru_cache()
def get_settings() -> Settings:
    return Settings()

__all__ = ["Settings", "get_settings"]

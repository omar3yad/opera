import json
from typing import Literal
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class EdgeSettings(BaseSettings):
    """All values come from EDGE_* environment variables or edge_agent/.env.

    Camera URLs and credentials are managed by the admin from
    /ui/admin/cameras and pushed to this agent over the WebSocket
    (REMOTE_CONFIG=true, the default). The local CAMERAS map is only a
    fallback for running without the admin panel.
    """

    model_config = SettingsConfigDict(
        env_prefix="EDGE_",
        env_file=("edge_agent/.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore"
    )

    SERVER_URL: str = "wss://opera.garage4u.io/ws/edge"
    API_TOKEN: str = Field(default="", min_length=32)
    NODE_ID: str = "opera-edge-1"
    REMOTE_CONFIG: bool = True

    # Optional local fallback: gate_id -> snapshot URL (JSON), e.g.
    # EDGE_CAMERAS={"1": "http://192.168.1.100/ISAPI/Streaming/channels/101/picture"}
    CAMERAS: dict[int, str] = {}
    CAMERA_AUTH: Literal["none", "basic", "digest"] = "digest"
    CAMERA_USERNAME: str | None = None
    CAMERA_PASSWORD: str | None = None
    SNAPSHOT_TIMEOUT_S: float = Field(default=1.5, gt=0, le=10)

    # Plate OCR. When disabled, or when the models cannot be loaded, the agent
    # still sends snapshots (status NO_PLATE) so the gate keeps working.
    OCR_ENABLED: bool = True
    DETECTOR_WEIGHTS: str = "models/plate_detection/best.pt"
    OCR_WEIGHTS: str = "models/plate_recognition/best.pt"
    USE_GPU: bool = True
    MIN_DETECTION_CONFIDENCE: float = Field(default=0.25, ge=0, le=1)

    IMAGE_FORMAT: Literal["jpeg", "webp"] = "jpeg"
    JPEG_QUALITY: int = Field(default=80, ge=10, le=100)
    WEBP_QUALITY: int = Field(default=75, ge=10, le=100)
    WEBP_MAX_WIDTH: int = Field(default=1024, ge=320, le=4096)

    LOG_LEVEL: str = "INFO"
    SAVE_LOCAL_DATASET: bool = False
    DATASET_DIR: str = "saved_gate_images"

    @field_validator("CAMERAS", mode="before")
    @classmethod
    def _parse_cameras(cls, v):
        if v in (None, ""):
            return {}
        if isinstance(v, str):
            parsed = json.loads(v)
            return {int(k): str(val) for k, val in parsed.items()}
        if isinstance(v, dict):
            return {int(k): str(val) for k, val in v.items()}
        return v

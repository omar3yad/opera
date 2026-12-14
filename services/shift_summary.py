from dataclasses import dataclass
from datetime import datetime

@dataclass(frozen=True)
class ShiftSummary:
    shift_id: int
    operator_id: int
    gate_number: int
    started_at: datetime
    ended_at: datetime | None
    total_sessions: int
    completed_sessions: int
    lost_card_sessions: int
    active_sessions: int
    computed_total_piastres: int
    closing_cash_piastres: int | None
    discrepancy_piastres: int | None
    club_sessions: int = 0
    regular_sessions: int = 0  # waiting (hourly) cars that exited, lost cards included
    subscriber_sessions: int = 0  # subscriber cars that exited
    manual_total_piastres: int = 0  # live manual collections (تحصيل يدوي), already inside computed_total

__all__ = ["ShiftSummary"]

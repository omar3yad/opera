"""Rules of a manual collection (تحصيل يدوي) shared by the worker's and the admin's screens."""
import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.audit_log import AuditLog
from models.manual_collection import ManualCollection
from models.settlement import SETTLEMENT_PARKING
from models.shift import Shift
from models.user import User
from repositories.manual_collection_repo import MAX_NOTE_LENGTH
from services.audit_service import AuditService
from services.settlement_service import SettlementService
from services.shift_service import ShiftService
from utils.time import utc_to_cairo

MANUAL_COLLECTION_MAX_EGP = 50_000
EDIT_ACTION = "MANUAL_COLLECTION_EDIT"


class ManualCollectionError(Exception):
    """Not allowed; the message is shown to the user."""

    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def parse_entry(body: dict) -> tuple[int, str]:
    """(amount in piastres, reason) as typed, Arabic digits accepted."""
    raw = str(body.get("amount_egp") or "").strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789."))
    try:
        amount_egp = float(raw)
    except ValueError:
        amount_egp = 0
    if not amount_egp <= MANUAL_COLLECTION_MAX_EGP:
        raise ManualCollectionError(f"المبلغ كبير جداً (الحد الأقصى {MANUAL_COLLECTION_MAX_EGP:,} ج.م). راجع المبلغ.")
    amount_piastres = round(amount_egp * 100) if amount_egp > 0 else 0
    if amount_piastres <= 0:
        raise ManualCollectionError("اكتب المبلغ المحصّل بالجنيه (أكبر من صفر).")
    note = " ".join(str(body.get("note") or "").split())
    if len(note) < 3:
        raise ManualCollectionError("اكتب سبب التحصيل.")
    if len(note) > MAX_NOTE_LENGTH:
        raise ManualCollectionError(f"السبب طويل جداً (الحد الأقصى {MAX_NOTE_LENGTH} حرف).")
    return amount_piastres, note


class ManualCollectionService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def admin_edit(self, collection_id: int, admin_id: int, body: dict) -> ManualCollection:
        """The admin corrects the amount or the reason, also after the shift closed.
        Money already in a settlement can't change."""
        amount, note = parse_entry(body)
        row = (await self.db.execute(
            select(ManualCollection).where(ManualCollection.id == collection_id).with_for_update()
        )).scalars().first()
        if row is None:
            raise ManualCollectionError("هذا التحصيل غير موجود.", 404)
        if row.cancelled_at is not None:
            raise ManualCollectionError("هذا التحصيل ملغي ولا يمكن تعديله.")
        shift = (await self.db.execute(
            select(Shift).where(Shift.id == row.shift_id).with_for_update()
        )).scalars().one()
        if await self._is_settled(shift):
            raise ManualCollectionError("تمت تسوية هذه الوردية، ولا يمكن تعديل مبالغها. ألغِ التسوية أولاً.", 409)
        if (amount, note) == (row.amount_piastres, row.note):
            return row

        before = {"amount_piastres": row.amount_piastres, "note": row.note}
        after = {"shift_id": shift.id, "amount_piastres": amount, "note": note}
        if shift.ended_at is not None and shift.closing_cash_egp is not None:
            # A shift closed without a cash count has its closing cash set to the
            # shift's total: keep it equal, or the worker would show a false difference.
            summary = await ShiftService(self.db, AuditService(self.db))._compute_summary(shift, None)
            if shift.closing_cash_egp == summary.computed_total_piastres:
                before["closing_cash_piastres"] = shift.closing_cash_egp
                shift.closing_cash_egp += amount - row.amount_piastres
                after["closing_cash_piastres"] = shift.closing_cash_egp
        row.amount_piastres = amount
        row.note = note
        await AuditService(self.db).log(
            actor_id=admin_id, action=EDIT_ACTION, entity_type="manual_collection",
            entity_id=row.id, before=before, after=after,
        )
        await self.db.commit()
        return row

    async def _is_settled(self, shift: Shift) -> bool:
        if shift.ended_at is None:
            return False
        month = utc_to_cairo(shift.started_at).date().replace(day=1)
        until = (await SettlementService(self.db).cutoffs(SETTLEMENT_PARKING)).get(month)
        return until is not None and shift.ended_at <= until

    async def last_edits(self, collection_ids: list[int]) -> dict[int, dict]:
        """collection id -> who edited it last, when, and what it was before that."""
        if not collection_ids:
            return {}
        res = await self.db.execute(
            select(AuditLog, User.full_name)
            .join(User, User.id == AuditLog.actor_id)
            .where(AuditLog.action == EDIT_ACTION, AuditLog.entity_type == "manual_collection",
                   AuditLog.entity_id.in_(collection_ids))
            .order_by(AuditLog.id)
        )
        return {
            log.entity_id: {"by": name, "at": log.created_at, **json.loads(log.payload_before or "{}")}
            for log, name in res.all()
        }


__all__ = ["ManualCollectionService", "ManualCollectionError", "parse_entry"]

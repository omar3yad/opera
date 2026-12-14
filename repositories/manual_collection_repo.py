from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.manual_collection import ManualCollection

MAX_NOTE_LENGTH = 300


class ManualCollectionRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def add(self, shift_id: int, operator_id: int, amount_piastres: int, note: str) -> ManualCollection:
        row = ManualCollection(
            shift_id=shift_id,
            operator_id=operator_id,
            amount_piastres=amount_piastres,
            note=note,
            collected_at=datetime.utcnow(),
        )
        self.db.add(row)
        await self.db.flush()
        return row

    async def get(self, collection_id: int) -> ManualCollection | None:
        return await self.db.get(ManualCollection, collection_id)

    async def cancel(self, row: ManualCollection, user_id: int) -> None:
        row.cancelled_at = datetime.utcnow()
        row.cancelled_by = user_id
        await self.db.flush()

    async def list_for_shift(self, shift_id: int) -> list[ManualCollection]:
        """Every entry of the shift, cancelled ones included, newest first."""
        res = await self.db.execute(
            select(ManualCollection)
            .where(ManualCollection.shift_id == shift_id)
            .order_by(ManualCollection.collected_at.desc(), ManualCollection.id.desc())
        )
        return list(res.scalars().all())

    async def totals_for_shifts(self, shift_ids: list[int]) -> dict[int, int]:
        """Sum of the live (not cancelled) manual collections per shift, in piastres."""
        if not shift_ids:
            return {}
        res = await self.db.execute(
            select(ManualCollection.shift_id, func.coalesce(func.sum(ManualCollection.amount_piastres), 0))
            .where(ManualCollection.shift_id.in_(shift_ids), ManualCollection.cancelled_at.is_(None))
            .group_by(ManualCollection.shift_id)
        )
        return {sid: int(total or 0) for sid, total in res.all()}

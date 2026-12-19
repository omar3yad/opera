"""Monthly settlement (تسوية) of parking and subscriptions cash.

The cashier counts his money at the end of the shift and hands it to the
accountant, who writes it in a paper book. The manager opens a month here,
types what the book says, sees the difference against the system, and
settles it. That can be done any time, also before the month ends: a
settlement covers what was recorded up to that moment. What is added to the
month afterwards (new subscriptions, shifts closed later) shows as "new"
and is settled by another settlement. Settled money can no longer change.

Which money belongs to a month:
- PARKING: every shift ENDED in the month (Cairo day of ended_at; a shift
  still open counts as the current month until it closes), with
  the money of the cars that exited in that shift (exit_shift_id), the same
  rule as the shifts page. A shift is settled once it is closed: it belongs
  to the first settlement made after it closed (by ended_at).
- SUBSCRIPTIONS: every subscription PAID in the month (paid_at, or
  created_at for old rows), amount > 0, grouped by who collected it — the
  same rule as the subscriptions report. It belongs to the first settlement
  made after it was recorded (by created_at).
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from models.parking_session import ParkingSession, SessionStatus
from models.settlement import (
    SETTLEMENT_KINDS,
    SETTLEMENT_PARKING,
    SETTLEMENT_SUBSCRIPTIONS,
    MonthlySettlement,
    SettlementLine,
)
from models.shift import Shift
from models.subscription import Subscription
from models.user import User
from services.audit_service import AuditService
from utils.time import cairo_date_to_utc_end, cairo_date_to_utc_start, cairo_now, utc_to_cairo
from repositories.manual_collection_repo import ManualCollectionRepository

UNKNOWN_COLLECTOR = "غير محدد"
MONTH_NAMES_AR = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)


class SettlementError(Exception):
    """A settlement action that is not allowed; message is shown to the admin."""

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class SettledMonthLockedError(SettlementError):
    """Settled money can't be changed."""


# A settlement covers what was recorded up to a few seconds before it is
# made, so a subscription or shift being saved at that very moment is not
# marked settled without being counted: it goes to the next settlement.
CUTOFF_MARGIN = timedelta(seconds=10)


def month_label(month: date) -> str:
    return f"{MONTH_NAMES_AR[month.month - 1]} {month.year}"


def parse_month(value: str | None) -> date | None:
    """'2026-11' -> date(2026, 11, 1); None when empty or invalid."""
    if not value:
        return None
    try:
        y, m = value.strip().split("-")[:2]
        return date(int(y), int(m), 1)
    except (ValueError, TypeError):
        return None


def month_bounds_utc(month: date) -> tuple[datetime, datetime]:
    """UTC [start, end) of a Cairo calendar month."""
    last = calendar.monthrange(month.year, month.month)[1]
    return (
        cairo_date_to_utc_start(month.replace(day=1)),
        cairo_date_to_utc_end(month.replace(day=last)),
    )


def shift_end_or_now():
    """The moment that decides a shift's month: its end, or now while open."""
    return func.coalesce(Shift.ended_at, datetime.utcnow())


def add_months(month: date, n: int) -> date:
    idx = month.year * 12 + (month.month - 1) + n
    return date(idx // 12, idx % 12 + 1, 1)


def current_month() -> date:
    return cairo_now().date().replace(day=1)


def parse_money_to_piastres(value: str | None) -> int | None:
    """'1,250.5' -> 125050. Empty -> None. Raises SettlementError if not a number."""
    if value is None:
        return None
    s = str(value).strip().replace(",", "").replace("٬", "")
    s = s.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    if not s:
        return None
    try:
        amount = Decimal(s)
    except InvalidOperation:
        raise SettlementError(f"المبلغ «{value}» ليس رقماً صحيحاً")
    if not amount.is_finite():
        raise SettlementError(f"المبلغ «{value}» ليس رقماً صحيحاً")
    if amount < 0:
        raise SettlementError("يجب أن يكون المبلغ صفراً أو أكبر")
    return int((amount * 100).to_integral_value())


@dataclass
class ShiftRow:
    id: int
    gate_number: int
    started_at: datetime
    ended_at: datetime | None
    total_piastres: int


@dataclass
class PersonRow:
    """One cashier / collector in the month, as the system sees it."""

    key: str  # str(user_id) or "none"
    user_id: int | None
    name: str
    item_count: int = 0
    system_piastres: int = 0
    shifts: list[ShiftRow] = field(default_factory=list)


@dataclass
class MonthView:
    """A month: its live settlements, and what is not settled yet ("new")."""

    kind: str
    month: date
    people: list[PersonRow]  # not settled yet
    item_count: int  # not settled yet
    system_total_piastres: int  # not settled yet
    open_shifts: int  # parking only: shifts of the month still open (settled after they close)
    is_finished: bool  # the month is over
    settlements: list[MonthlySettlement]  # live ones, oldest first
    history: list[MonthlySettlement]  # cancelled settlements of this month

    @property
    def label(self) -> str:
        return month_label(self.month)

    @property
    def settlement(self) -> MonthlySettlement | None:
        """The newest live settlement (the only one that can be cancelled)."""
        return self.settlements[-1] if self.settlements else None

    @property
    def settled_total_piastres(self) -> int:
        return sum(s.system_total_piastres for s in self.settlements)

    @property
    def settled_item_count(self) -> int:
        return sum(s.item_count for s in self.settlements)

    @property
    def has_new(self) -> bool:
        return bool(self.people)

    @property
    def fully_settled(self) -> bool:
        """Settled, nothing new, no open shift waiting, and the month is over."""
        return bool(self.settlements) and not self.people and not self.open_shifts and self.is_finished

    @property
    def blockers(self) -> list[str]:
        if self.people:
            return []
        if self.settlements:
            return ["لا يوجد جديد للتسوية: كل ما سُجّل في هذا الشهر تمت تسويته."]
        return ["لا يوجد شيء للتسوية في هذا الشهر بعد."]


class SettlementService:
    def __init__(self, db: AsyncSession, audit_service: AuditService | None = None):
        self.db = db
        self.audit_service = audit_service

    # ------------------------------------------------------------------ reads

    async def live_settlements(self, kind: str, month: date) -> list[MonthlySettlement]:
        """The month's live settlements, oldest first."""
        res = await self.db.execute(
            select(MonthlySettlement)
            .where(
                MonthlySettlement.kind == kind,
                MonthlySettlement.month == month,
                MonthlySettlement.cancelled_at.is_(None),
            )
            .order_by(MonthlySettlement.covered_until, MonthlySettlement.id)
        )
        return list(res.scalars().all())

    async def get_live(self, kind: str, month: date) -> MonthlySettlement | None:
        """The month's newest live settlement."""
        live = await self.live_settlements(kind, month)
        return live[-1] if live else None

    async def cutoffs(self, kind: str) -> dict[date, datetime]:
        """month -> up to when it is settled (newest live settlement's covered_until)."""
        res = await self.db.execute(
            select(MonthlySettlement.month, func.max(MonthlySettlement.covered_until))
            .where(MonthlySettlement.kind == kind, MonthlySettlement.cancelled_at.is_(None))
            .group_by(MonthlySettlement.month)
        )
        return {m: until for m, until in res.all()}

    async def get(self, settlement_id: int) -> MonthlySettlement | None:
        res = await self.db.execute(
            select(MonthlySettlement).where(MonthlySettlement.id == settlement_id)
        )
        return res.scalars().first()

    async def settled_months(self, kind: str) -> set[date]:
        res = await self.db.execute(
            select(MonthlySettlement.month).where(
                MonthlySettlement.kind == kind,
                MonthlySettlement.cancelled_at.is_(None),
            )
        )
        return {m for (m,) in res.all()}

    async def _has_new(self, kind: str, month: date, after: datetime | None) -> bool:
        """Anything in the month not settled yet (or, for parking, a shift still open)?"""
        start, end = month_bounds_utc(month)
        if kind == SETTLEMENT_PARKING:
            ended = shift_end_or_now()
            q = select(func.count(Shift.id)).where(ended >= start, ended < end)
            if after is not None:
                q = q.where((Shift.ended_at.is_(None)) | (Shift.ended_at > after))
        else:
            paid_col = func.coalesce(Subscription.paid_at, Subscription.created_at)
            q = select(func.count(Subscription.id)).where(
                Subscription.amount_paid_piastres > 0, paid_col >= start, paid_col < end
            )
            if after is not None:
                q = q.where(Subscription.created_at > after)
        return bool((await self.db.execute(q)).scalar())

    async def month_strip(self, kind: str, selected: date, count: int = 12) -> list[dict]:
        """The last `count` months up to the current one, newest first, with status:
        settled (nothing new), partial (settled, but something new came after),
        current (this month, not settled yet) or pending."""
        cutoffs = await self.cutoffs(kind)
        this_month = current_month()
        out = []
        for i in range(count):
            m = add_months(this_month, -i)
            if m in cutoffs:
                status = "partial" if await self._has_new(kind, m, cutoffs[m]) else "settled"
            elif m == this_month:
                status = "current"
            else:
                status = "pending"
            out.append({
                "month": m,
                "value": m.strftime("%Y-%m"),
                "label": MONTH_NAMES_AR[m.month - 1],
                "year": m.year,
                "status": status,
                "selected": m == selected,
            })
        return out

    async def _names(self, user_ids: set[int]) -> dict[int, str]:
        if not user_ids:
            return {}
        res = await self.db.execute(
            select(User.id, User.full_name, User.username).where(User.id.in_(user_ids))
        )
        return {r.id: (r.full_name or r.username) for r in res.all()}

    async def compute_parking(
        self, month: date, after: datetime | None = None, until: datetime | None = None
    ) -> tuple[list[PersonRow], int]:
        """Per cashier: the month's CLOSED shifts not settled yet (closed after
        `after`, up to `until`) and their money. Returns (people, open_shifts):
        open shifts are not counted, they are settled after they close."""
        start, end = month_bounds_utc(month)
        ended = shift_end_or_now()
        month_shifts = list(
            (
                await self.db.execute(
                    select(Shift)
                    .where(ended >= start, ended < end)
                    .order_by(Shift.started_at)
                )
            ).scalars().all()
        )
        open_shifts = sum(1 for s in month_shifts if s.ended_at is None or (until and s.ended_at > until))
        shifts = [
            s for s in month_shifts
            if s.ended_at is not None
            and (after is None or s.ended_at > after)
            and (until is None or s.ended_at <= until)
        ]
        totals: dict[int, int] = {}
        if shifts:
            rows = await self.db.execute(
                select(
                    ParkingSession.exit_shift_id,
                    func.coalesce(func.sum(ParkingSession.amount_charged), 0),
                )
                .where(
                    ParkingSession.exit_shift_id.in_([s.id for s in shifts]),
                    ParkingSession.status.in_(
                        [SessionStatus.COMPLETED, SessionStatus.LOST_CARD]
                    ),
                )
                .group_by(ParkingSession.exit_shift_id)
            )
            totals = {sid: int(t or 0) for sid, t in rows.all()}
            # Manual collections (تحصيل يدوي) are part of the shift's money.
            manual = await ManualCollectionRepository(self.db).totals_for_shifts([s.id for s in shifts])
            for sid, amount in manual.items():
                totals[sid] = totals.get(sid, 0) + amount

        names = await self._names({s.operator_id for s in shifts})
        people: dict[int, PersonRow] = {}
        for s in shifts:
            p = people.get(s.operator_id)
            if p is None:
                p = people[s.operator_id] = PersonRow(
                    key=str(s.operator_id),
                    user_id=s.operator_id,
                    name=names.get(s.operator_id, f"مستخدم #{s.operator_id}"),
                )
            amount = totals.get(s.id, 0)
            p.item_count += 1
            p.system_piastres += amount
            p.shifts.append(ShiftRow(s.id, s.gate_number, s.started_at, s.ended_at, amount))
        ordered = sorted(people.values(), key=lambda p: (-p.system_piastres, p.name))
        return ordered, open_shifts

    async def compute_subscriptions(
        self, month: date, after: datetime | None = None, until: datetime | None = None
    ) -> list[PersonRow]:
        """Per collector: the month's paid subscriptions not settled yet
        (recorded after `after`, up to `until`)."""
        start, end = month_bounds_utc(month)
        paid_col = func.coalesce(Subscription.paid_at, Subscription.created_at)
        conds = [Subscription.amount_paid_piastres > 0, paid_col >= start, paid_col < end]
        if after is not None:
            conds.append(Subscription.created_at > after)
        if until is not None:
            conds.append(Subscription.created_at <= until)
        rows = (
            await self.db.execute(
                select(
                    Subscription.collected_by,
                    func.count(Subscription.id),
                    func.coalesce(func.sum(Subscription.amount_paid_piastres), 0),
                )
                .where(*conds)
                .group_by(Subscription.collected_by)
            )
        ).all()
        names = await self._names({uid for uid, _, _ in rows if uid is not None})
        people = [
            PersonRow(
                key=str(uid) if uid is not None else "none",
                user_id=uid,
                name=names.get(uid, f"مستخدم #{uid}") if uid is not None else UNKNOWN_COLLECTOR,
                item_count=int(cnt or 0),
                system_piastres=int(total or 0),
            )
            for uid, cnt, total in rows
        ]
        return sorted(people, key=lambda p: (-p.system_piastres, p.name))

    async def month_view(self, kind: str, month: date, until: datetime | None = None) -> MonthView:
        """The month with what is not settled yet; `until` limits "new" to
        what was recorded up to then (used when settling)."""
        if kind not in SETTLEMENT_KINDS:
            raise SettlementError("نوع تسوية غير معروف")
        settlements = await self.live_settlements(kind, month)
        after = settlements[-1].covered_until if settlements else None
        if kind == SETTLEMENT_PARKING:
            people, open_shifts = await self.compute_parking(month, after, until)
        else:
            people, open_shifts = await self.compute_subscriptions(month, after, until), 0

        history = list(
            (
                await self.db.execute(
                    select(MonthlySettlement)
                    .where(
                        MonthlySettlement.kind == kind,
                        MonthlySettlement.month == month,
                        MonthlySettlement.cancelled_at.isnot(None),
                    )
                    .order_by(MonthlySettlement.settled_at.desc())
                )
            ).scalars().all()
        )
        return MonthView(
            kind=kind,
            month=month,
            people=people,
            item_count=sum(p.item_count for p in people),
            system_total_piastres=sum(p.system_piastres for p in people),
            open_shifts=open_shifts,
            is_finished=month < current_month(),
            settlements=settlements,
            history=history,
        )

    # ----------------------------------------------------------------- writes

    async def settle(
        self,
        kind: str,
        month: date,
        admin_id: int,
        book_total: str | None,
        book_by_person: dict[str, str | None],
        note_by_person: dict[str, str | None],
        note: str | None,
    ) -> MonthlySettlement:
        """Settle what the month has that is not settled yet, as recorded up to
        now. `book_by_person` / `note_by_person` are keyed by PersonRow.key.
        The book total is the typed total, or the sum of the per-person
        amounts when no total was typed."""
        # One settlement at a time per kind and month (two admins clicking
        # together would otherwise settle the same money twice).
        if self.db.bind.dialect.name == "postgresql":
            await self.db.execute(
                text("SELECT pg_advisory_xact_lock(:k)"),
                {"k": 7_300_000 + (1 if kind == SETTLEMENT_PARKING else 2) * 10_000 + month.year * 12 + month.month},
            )
        until = datetime.utcnow() - CUTOFF_MARGIN
        view = await self.month_view(kind, month, until=until)
        if view.blockers:
            raise SettlementError(view.blockers[0])
        previous = view.settlement

        per_person: dict[str, int | None] = {
            p.key: parse_money_to_piastres(book_by_person.get(p.key)) for p in view.people
        }
        total = parse_money_to_piastres(book_total)
        if total is None:
            entered = [v for v in per_person.values() if v is not None]
            if not entered and view.people:
                raise SettlementError("أدخل المبلغ المسجل في الدفتر (الإجمالي أو لكل شخص).")
            total = sum(entered)

        now = datetime.utcnow()
        settlement = MonthlySettlement(
            kind=kind,
            month=month,
            item_count=view.item_count,
            system_total_piastres=view.system_total_piastres,
            book_total_piastres=total,
            difference_piastres=total - view.system_total_piastres,
            note=(note or "").strip() or None,
            settled_by=admin_id,
            settled_at=now,
            covered_from=previous.covered_until if previous else None,
            covered_until=until,
        )
        for p in view.people:
            settlement.lines.append(
                SettlementLine(
                    user_id=p.user_id,
                    user_name=p.name,
                    item_count=p.item_count,
                    system_piastres=p.system_piastres,
                    book_piastres=per_person.get(p.key),
                    note=(note_by_person.get(p.key) or "").strip() or None,
                )
            )
        self.db.add(settlement)
        await self.db.flush()

        # Audit in the same transaction as the settlement.
        if self.audit_service:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SETTLEMENT_CREATED",
                entity_type="settlement",
                entity_id=settlement.id,
                after={
                    "kind": kind,
                    "month": month.strftime("%Y-%m"),
                    "covered_until": until.isoformat(),
                    "system_total_piastres": settlement.system_total_piastres,
                    "book_total_piastres": settlement.book_total_piastres,
                    "difference_piastres": settlement.difference_piastres,
                },
            )
        await self.db.commit()
        await self.db.refresh(settlement)
        return settlement

    async def cancel(self, settlement_id: int, admin_id: int, reason: str | None) -> MonthlySettlement:
        reason = (reason or "").strip()
        if not reason:
            raise SettlementError("أدخل سبب إلغاء التسوية.")
        settlement = await self.get(settlement_id)
        if settlement is None:
            raise SettlementError("التسوية غير موجودة.")
        if settlement.cancelled_at is not None:
            raise SettlementError("هذه التسوية أُلغيت من قبل.")
        newest = await self.get_live(settlement.kind, settlement.month)
        if newest is not None and newest.id != settlement.id:
            raise SettlementError(
                "يمكن إلغاء آخر تسوية في الشهر فقط. ألغِ التسويات الأحدث منها أولاً."
            )
        settlement.cancelled_at = datetime.utcnow()
        settlement.cancelled_by = admin_id
        settlement.cancel_reason = reason

        if self.audit_service:
            await self.audit_service.log(
                actor_id=admin_id,
                action="SETTLEMENT_CANCELLED",
                entity_type="settlement",
                entity_id=settlement.id,
                before={"kind": settlement.kind, "month": settlement.month.strftime("%Y-%m")},
                after={"cancel_reason": reason},
            )
        await self.db.commit()
        await self.db.refresh(settlement)
        return settlement

    # ------------------------------------------------------------------ locks

    async def ensure_subscriptions_unlocked(self, subscriptions: list[Subscription]) -> None:
        """Raise if any of these subscriptions is part of a live settlement."""
        paid = [
            s for s in subscriptions
            if (s.amount_paid_piastres or 0) > 0 and (s.paid_at or s.created_at)
        ]
        if not paid:
            return
        cutoffs = await self.cutoffs(SETTLEMENT_SUBSCRIPTIONS)
        if not cutoffs:
            return
        for s in paid:
            m = utc_to_cairo(s.paid_at or s.created_at).date().replace(day=1)
            until = cutoffs.get(m)
            if until is not None and s.created_at is not None and s.created_at <= until:
                raise SettledMonthLockedError(
                    f"غير ممكن: يوجد اشتراك مدفوع في {month_label(m)} وقد تمت تسويته. "
                    "إذا لزم التعديل، ألغِ التسوية أولاً من صفحة تسوية الاشتراكات."
                )


__all__ = [
    "SettlementService",
    "SettlementError",
    "SettledMonthLockedError",
    "MonthView",
    "PersonRow",
    "month_label",
    "parse_month",
    "current_month",
    "SETTLEMENT_PARKING",
    "SETTLEMENT_SUBSCRIPTIONS",
]

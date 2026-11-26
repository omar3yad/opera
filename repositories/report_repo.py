from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any
import asyncio

from sqlalchemy import select, func, text, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession

from models.parking_session import ParkingSession, SessionStatus
from models.parking_card import ParkingCard, CardStatus
from models.shift import Shift
from schemas.admin_reports import ReportFilters
from utils.time import cairo_date_to_utc_start, cairo_date_to_utc_end


class ReportRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def count_active_sessions(self) -> int:
        """Counts parking sessions where status = 'ACTIVE'."""
        result = await self.db.execute(
            select(func.count(ParkingSession.id)).where(
                ParkingSession.status == SessionStatus.ACTIVE
            )
        )
        return result.scalar_one_or_none() or 0

    async def count_total_card_capacity(self) -> int:
        """Counts cards where status != 'DAMAGED'."""
        result = await self.db.execute(
            select(func.count(ParkingCard.id)).where(
                ParkingCard.status != CardStatus.DAMAGED
            )
        )
        return result.scalar_one_or_none() or 0

    async def sum_revenue_today(self, start_utc: datetime, end_utc: datetime) -> int:
        """Sums amount_charged for sessions COMPLETED or LOST_CARD exited within
        [start_utc, end_utc).
        """
        result = await self.db.execute(
            select(func.coalesce(func.sum(ParkingSession.amount_charged), 0)).where(
                ParkingSession.status.in_(
                    [SessionStatus.COMPLETED, SessionStatus.LOST_CARD]
                ),
                ParkingSession.exit_time >= start_utc,
                ParkingSession.exit_time < end_utc,
            )
        )
        return int(result.scalar_one_or_none() or 0)

    async def count_open_shifts(self) -> int:
        """Counts shifts where ended_at IS NULL."""
        result = await self.db.execute(
            select(func.count(Shift.id)).where(Shift.ended_at.is_(None))
        )
        return result.scalar_one_or_none() or 0

    async def get_gate_panel(self) -> list[dict[str, Any]]:
        """Returns per-gate occupancy and open shift info."""
        bind = self.db.get_bind()
        dialect_name = bind.dialect.name if bind else "postgresql"
        if dialect_name == "sqlite":
            active_expr = "SUM(CASE WHEN ps.status = 'ACTIVE' THEN 1 ELSE 0 END)"
        else:
            active_expr = "COUNT(ps.id) FILTER (WHERE ps.status = 'ACTIVE')"

        query = text(f"""
            SELECT
                s.gate_number,
                u.full_name AS operator_name,
                u.id AS operator_id,
                s.started_at AS shift_start,
                COALESCE({active_expr}, 0) AS active_sessions
            FROM shifts s
            JOIN users u ON s.operator_id = u.id
            LEFT JOIN parking_sessions ps ON ps.shift_id = s.id
            WHERE s.ended_at IS NULL
            GROUP BY s.gate_number, u.full_name, u.id, s.started_at
            ORDER BY s.gate_number
        """)
        rows = (await self.db.execute(query)).mappings().all()
        return [
            {
                "gate_number": int(r["gate_number"]),
                "operator_name": r["operator_name"],
                "operator_id": (
                    int(r["operator_id"]) if r["operator_id"] is not None else None
                ),
                "shift_start": r["shift_start"],
                "active_sessions": int(r["active_sessions"] or 0),
            }
            for r in rows
        ]

    async def count_long_stay_sessions(self, threshold_utc: datetime) -> int:
        """Counts active sessions whose entry_time is earlier than threshold_utc."""
        result = await self.db.execute(
            select(func.count(ParkingSession.id)).where(
                ParkingSession.status == SessionStatus.ACTIVE,
                ParkingSession.entry_time < threshold_utc,
            )
        )
        return result.scalar_one_or_none() or 0

    async def count_overdue_shifts(self, threshold_utc: datetime) -> int:
        """Counts open shifts started earlier than threshold_utc."""
        result = await self.db.execute(
            select(func.count(Shift.id)).where(
                Shift.ended_at.is_(None),
                Shift.started_at < threshold_utc,
            )
        )
        return result.scalar_one_or_none() or 0

    async def get_revenue_summary(
        self,
        start_utc: datetime | None,
        end_utc: datetime | None,
        gate_number: int | None,
        operator_id: int | None,
    ) -> dict[str, int]:
        """Returns total_sessions, total_revenue, total_duration for
        completed/lost sessions.
        """
        clauses = ["status IN ('COMPLETED', 'LOST_CARD')"]
        params: dict[str, Any] = {}

        if start_utc is not None:
            clauses.append("exit_time >= :start_utc")
            params["start_utc"] = start_utc
        if end_utc is not None:
            clauses.append("exit_time < :end_utc")
            params["end_utc"] = end_utc
        if gate_number is not None:
            clauses.append("gate_number = :gate_number")
            params["gate_number"] = gate_number
        if operator_id is not None:
            clauses.append("COALESCE(exit_operator_id, operator_id) = :operator_id")
            params["operator_id"] = operator_id

        where_sql = " AND ".join(clauses)
        sql = text(f"""
            SELECT
                COUNT(*) AS total_sessions,
                COALESCE(SUM(amount_charged), 0) AS total_revenue,
                COALESCE(SUM(duration_minutes), 0) AS total_duration
            FROM parking_sessions
            WHERE {where_sql}
        """)
        res = (await self.db.execute(sql, params)).mappings().one()
        sess_count = int(res["total_sessions"] or 0)
        sess_rev = int(res["total_revenue"] or 0)
        sess_dur = int(res["total_duration"] or 0)

        sub_total = 0
        if gate_number is None:
            sub_clauses = ["amount_paid_piastres > 0"]
            sub_params: dict[str, Any] = {}
            if start_utc is not None:
                sub_clauses.append("((COALESCE(paid_at, created_at) >= :sub_start_utc) OR (start_date >= :sub_start_date))")
                sub_params["sub_start_utc"] = start_utc
                sub_params["sub_start_date"] = start_utc.date()
            if end_utc is not None:
                sub_clauses.append("((COALESCE(paid_at, created_at) < :sub_end_utc) OR (start_date <= :sub_end_date))")
                sub_params["sub_end_utc"] = end_utc
                sub_params["sub_end_date"] = end_utc.date()
            if operator_id is not None:
                sub_clauses.append("collected_by = :operator_id")
                sub_params["operator_id"] = operator_id

            sub_sql = text(f"""
                SELECT COALESCE(SUM(amount_paid_piastres), 0) AS sub_total
                FROM subscriptions
                WHERE {' AND '.join(sub_clauses)}
            """)
            sub_res = (await self.db.execute(sub_sql, sub_params)).scalar()
            sub_total = int(sub_res or 0)

        return {
            "total_sessions": sess_count,
            "total_revenue": sess_rev + sub_total,
            "ticket_revenue": sess_rev,
            "sub_revenue": sub_total,
            "total_duration": sess_dur,
        }

    async def get_revenue_by_gate(
        self,
        start_utc: datetime | None,
        end_utc: datetime | None,
        operator_id: int | None,
    ) -> list[dict[str, int]]:
        """Returns session count and revenue grouped by gate."""
        clauses = ["status IN ('COMPLETED', 'LOST_CARD')"]
        params: dict[str, Any] = {}

        if start_utc is not None:
            clauses.append("exit_time >= :start_utc")
            params["start_utc"] = start_utc
        if end_utc is not None:
            clauses.append("exit_time < :end_utc")
            params["end_utc"] = end_utc
        if operator_id is not None:
            clauses.append("COALESCE(exit_operator_id, operator_id) = :operator_id")
            params["operator_id"] = operator_id

        where_sql = " AND ".join(clauses)
        sql = text(f"""
            SELECT
                gate_number,
                COUNT(*) AS session_count,
                COALESCE(SUM(amount_charged), 0) AS total_piastres
            FROM parking_sessions
            WHERE {where_sql}
            GROUP BY gate_number
            ORDER BY gate_number
        """)
        rows = (await self.db.execute(sql, params)).mappings().all()
        return [
            {
                "gate_number": int(r["gate_number"]),
                "session_count": int(r["session_count"]),
                "total_piastres": int(r["total_piastres"]),
            }
            for r in rows
        ]

    async def get_revenue_by_service_type(
        self,
        start_utc: datetime | None,
        end_utc: datetime | None,
        operator_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Returns revenue and counts broken down by service type:
        1. Regular Tickets (Hourly / Casual)
        2. Subscriptions (Monthly Plans)
        3. Lost Cards / Penalties
        """
        # 1. Regular Tickets
        ticket_clauses = [
            "status = 'COMPLETED'",
            "is_lost_card = FALSE",
            "session_type = 'REGULAR'",
        ]
        ticket_params: dict[str, Any] = {}
        if start_utc is not None:
            ticket_clauses.append("exit_time >= :start_utc")
            ticket_params["start_utc"] = start_utc
        if end_utc is not None:
            ticket_clauses.append("exit_time < :end_utc")
            ticket_params["end_utc"] = end_utc
        if operator_id is not None:
            ticket_clauses.append("COALESCE(exit_operator_id, operator_id) = :operator_id")
            ticket_params["operator_id"] = operator_id

        ticket_sql = text(
            f"SELECT COUNT(*) AS cnt, COALESCE(SUM(amount_charged), 0) AS total "
            f"FROM parking_sessions WHERE {' AND '.join(ticket_clauses)}"
        )
        ticket_row = (await self.db.execute(ticket_sql, ticket_params)).mappings().one()

        # 1b. Club members (free): counts only, never money
        club_clauses = [
            "status = 'COMPLETED'",
            "is_lost_card = FALSE",
            "session_type = 'CLUB'",
        ]
        club_params: dict[str, Any] = {}
        if start_utc is not None:
            club_clauses.append("exit_time >= :start_utc")
            club_params["start_utc"] = start_utc
        if end_utc is not None:
            club_clauses.append("exit_time < :end_utc")
            club_params["end_utc"] = end_utc
        if operator_id is not None:
            club_clauses.append("COALESCE(exit_operator_id, operator_id) = :operator_id")
            club_params["operator_id"] = operator_id
        club_sql = text(
            f"SELECT COUNT(*) AS cnt FROM parking_sessions WHERE {' AND '.join(club_clauses)}"
        )
        club_row = (await self.db.execute(club_sql, club_params)).mappings().one()
        c_cnt = int(club_row["cnt"] or 0)

        # 2. Lost Cards
        lost_clauses = [
            "(is_lost_card = TRUE OR status = 'LOST_CARD' OR (lost_card_penalty_applied IS NOT NULL AND lost_card_penalty_applied > 0))"
        ]
        lost_params: dict[str, Any] = {}
        if start_utc is not None:
            lost_clauses.append("exit_time >= :start_utc")
            lost_params["start_utc"] = start_utc
        if end_utc is not None:
            lost_clauses.append("exit_time < :end_utc")
            lost_params["end_utc"] = end_utc
        if operator_id is not None:
            lost_clauses.append("COALESCE(exit_operator_id, operator_id) = :operator_id")
            lost_params["operator_id"] = operator_id

        lost_sql = text(
            f"SELECT COUNT(*) AS cnt, COALESCE(SUM(amount_charged), 0) AS total "
            f"FROM parking_sessions WHERE {' AND '.join(lost_clauses)}"
        )
        lost_row = (await self.db.execute(lost_sql, lost_params)).mappings().one()

        # 3. Monthly Subscriptions
        sub_clauses = ["amount_paid_piastres > 0"]
        sub_params: dict[str, Any] = {}
        if start_utc is not None:
            sub_clauses.append("((COALESCE(paid_at, created_at) >= :sub_start_utc) OR (start_date >= :sub_start_date))")
            sub_params["sub_start_utc"] = start_utc
            sub_params["sub_start_date"] = start_utc.date()
        if end_utc is not None:
            sub_clauses.append("((COALESCE(paid_at, created_at) < :sub_end_utc) OR (start_date <= :sub_end_date))")
            sub_params["sub_end_utc"] = end_utc
            sub_params["sub_end_date"] = end_utc.date()
        if operator_id is not None:
            sub_clauses.append("collected_by = :operator_id")
            sub_params["operator_id"] = operator_id

        sub_sql = text(
            f"SELECT COUNT(*) AS cnt, COALESCE(SUM(amount_paid_piastres), 0) AS total "
            f"FROM subscriptions WHERE {' AND '.join(sub_clauses)}"
        )
        sub_row = (await self.db.execute(sub_sql, sub_params)).mappings().one()

        t_cnt = int(ticket_row["cnt"] or 0)
        t_total = int(ticket_row["total"] or 0)

        s_cnt = int(sub_row["cnt"] or 0)
        s_total = int(sub_row["total"] or 0)

        l_cnt = int(lost_row["cnt"] or 0)
        l_total = int(lost_row["total"] or 0)

        grand_total = t_total + s_total + l_total

        def pct(val: int) -> float:
            return round((val / grand_total * 100), 1) if grand_total > 0 else 0.0

        return [
            {
                "service_type": "tickets",
                "label": "تذاكر عادية (انتظار بالساعة)",
                "session_count": t_cnt,
                "total_piastres": t_total,
                "percentage": pct(t_total),
            },
            {
                "service_type": "subscriptions",
                "label": "اشتراكات شهرية (باقات وتجديد)",
                "session_count": s_cnt,
                "total_piastres": s_total,
                "percentage": pct(s_total),
            },
            {
                "service_type": "lost_cards",
                "label": "غرامات وكروت مفقودة",
                "session_count": l_cnt,
                "total_piastres": l_total,
                "percentage": pct(l_total),
            },
            {
                "service_type": "club",
                "label": "أعضاء النادي (مجاني)",
                "session_count": c_cnt,
                "total_piastres": 0,
                "percentage": 0.0,
            },
        ]

    async def get_revenue_by_operator(
        self,
        start_utc: datetime | None,
        end_utc: datetime | None,
        gate_number: int | None,
        operator_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Returns session count, subscriptions, and revenue grouped by operator."""
        clauses = ["ps.status IN ('COMPLETED', 'LOST_CARD')"]
        params: dict[str, Any] = {}

        if start_utc is not None:
            clauses.append("ps.exit_time >= :start_utc")
            params["start_utc"] = start_utc
        if end_utc is not None:
            clauses.append("ps.exit_time < :end_utc")
            params["end_utc"] = end_utc
        if gate_number is not None:
            clauses.append("ps.gate_number = :gate_number")
            params["gate_number"] = gate_number
        if operator_id is not None:
            clauses.append("COALESCE(ps.exit_operator_id, ps.operator_id) = :operator_id")
            params["operator_id"] = operator_id

        where_sql = " AND ".join(clauses)
        sql = text(f"""
            SELECT
                COALESCE(ps.exit_operator_id, ps.operator_id) AS operator_id,
                u.full_name AS operator_name,
                COUNT(*) AS session_count,
                COALESCE(SUM(ps.amount_charged), 0) AS total_piastres
            FROM parking_sessions ps
            JOIN users u ON COALESCE(ps.exit_operator_id, ps.operator_id) = u.id
            WHERE {where_sql}
            GROUP BY COALESCE(ps.exit_operator_id, ps.operator_id), u.full_name
            ORDER BY total_piastres DESC
        """)
        rows = (await self.db.execute(sql, params)).mappings().all()

        sub_map: dict[int, dict[str, Any]] = {}
        if gate_number is None:
            sub_clauses = ["s.amount_paid_piastres > 0", "s.collected_by IS NOT NULL"]
            sub_params: dict[str, Any] = {}
            if start_utc is not None:
                sub_clauses.append("((COALESCE(s.paid_at, s.created_at) >= :sub_start_utc) OR (s.start_date >= :sub_start_date))")
                sub_params["sub_start_utc"] = start_utc
                sub_params["sub_start_date"] = start_utc.date()
            if end_utc is not None:
                sub_clauses.append("((COALESCE(s.paid_at, s.created_at) < :sub_end_utc) OR (s.start_date <= :sub_end_date))")
                sub_params["sub_end_utc"] = end_utc
                sub_params["sub_end_date"] = end_utc.date()

            sub_where_sql = " AND ".join(sub_clauses)
            sub_sql = text(f"""
                SELECT
                    s.collected_by AS operator_id,
                    u.full_name AS operator_name,
                    COUNT(*) AS sub_count,
                    COALESCE(SUM(s.amount_paid_piastres), 0) AS sub_piastres
                FROM subscriptions s
                JOIN users u ON s.collected_by = u.id
                WHERE {sub_where_sql}
                GROUP BY s.collected_by, u.full_name
            """)
            sub_rows = (await self.db.execute(sub_sql, sub_params)).mappings().all()
            for sr in sub_rows:
                sub_map[int(sr["operator_id"])] = {
                    "operator_id": int(sr["operator_id"]),
                    "operator_name": str(sr["operator_name"]),
                    "subscription_count": int(sr["sub_count"]),
                    "subscription_piastres": int(sr["sub_piastres"]),
                }

        combined: dict[int, dict[str, Any]] = {}
        for r in rows:
            op_id = int(r["operator_id"])
            s_cnt = int(r["session_count"])
            t_pias = int(r["total_piastres"])
            sub_info = sub_map.pop(op_id, None)
            sub_cnt = sub_info["subscription_count"] if sub_info else 0
            sub_pias = sub_info["subscription_piastres"] if sub_info else 0

            combined[op_id] = {
                "operator_id": op_id,
                "operator_name": str(r["operator_name"]),
                "session_count": s_cnt,
                "tickets_piastres": t_pias,
                "subscription_count": sub_cnt,
                "subscription_piastres": sub_pias,
                "total_piastres": t_pias + sub_pias,
            }

        for op_id, sub_info in sub_map.items():
            combined[op_id] = {
                "operator_id": op_id,
                "operator_name": sub_info["operator_name"],
                "session_count": 0,
                "tickets_piastres": 0,
                "subscription_count": sub_info["subscription_count"],
                "subscription_piastres": sub_info["subscription_piastres"],
                "total_piastres": sub_info["subscription_piastres"],
            }

        result = sorted(combined.values(), key=lambda x: x["total_piastres"], reverse=True)
        return result

    async def get_daily_revenue_raw(
        self,
        start_utc: datetime,
        end_utc: datetime,
        gate_number: int | None,
        operator_id: int | None,
    ) -> list[dict[str, Any]]:
        """Groups revenue by Cairo calendar date."""
        bind = self.db.get_bind()
        dialect_name = bind.dialect.name if bind else "postgresql"

        if dialect_name == "sqlite":
            date_expr = "DATE(exit_time, '+2 hours')"
        else:
            date_expr = "DATE((exit_time + INTERVAL '2 hours'))"

        clauses = [
            "status IN ('COMPLETED', 'LOST_CARD')",
            "exit_time >= :start_utc",
            "exit_time < :end_utc",
        ]
        params: dict[str, Any] = {
            "start_utc": start_utc,
            "end_utc": end_utc,
        }
        if gate_number is not None:
            clauses.append("gate_number = :gate_number")
            params["gate_number"] = gate_number
        if operator_id is not None:
            clauses.append("COALESCE(exit_operator_id, operator_id) = :operator_id")
            params["operator_id"] = operator_id

        where_sql = " AND ".join(clauses)
        sql = text(f"""
            SELECT
                {date_expr} AS cairo_date,
                COUNT(*) AS session_count,
                COALESCE(SUM(amount_charged), 0) AS total_piastres
            FROM parking_sessions
            WHERE {where_sql}
            GROUP BY cairo_date
            ORDER BY cairo_date
        """)
        rows = (await self.db.execute(sql, params)).mappings().all()
        return [
            {
                "cairo_date": str(r["cairo_date"]),
                "session_count": int(r["session_count"]),
                "total_piastres": int(r["total_piastres"]),
            }
            for r in rows
        ]


    async def get_monthly_revenue_raw(
        self,
        start_utc: datetime | None,
        end_utc: datetime | None,
        gate_number: int | None = None,
        operator_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Groups revenue by Cairo calendar month (YYYY-MM)."""
        bind = self.db.get_bind()
        dialect_name = bind.dialect.name if bind else "postgresql"

        if dialect_name == "sqlite":
            month_expr = "SUBSTR(DATE(exit_time, '+2 hours'), 1, 7)"
        else:
            month_expr = "TO_CHAR((exit_time + INTERVAL '2 hours'), 'YYYY-MM')"

        clauses = ["status IN ('COMPLETED', 'LOST_CARD')", "exit_time IS NOT NULL"]
        params: dict[str, Any] = {}
        if start_utc is not None:
            clauses.append("exit_time >= :start_utc")
            params["start_utc"] = start_utc
        if end_utc is not None:
            clauses.append("exit_time < :end_utc")
            params["end_utc"] = end_utc
        if gate_number is not None:
            clauses.append("gate_number = :gate_number")
            params["gate_number"] = gate_number
        if operator_id is not None:
            clauses.append("COALESCE(exit_operator_id, operator_id) = :operator_id")
            params["operator_id"] = operator_id

        where_sql = " AND ".join(clauses)
        sql = text(f"""
            SELECT
                {month_expr} AS cairo_month,
                COUNT(*) AS session_count,
                COALESCE(SUM(amount_charged), 0) AS total_piastres
            FROM parking_sessions
            WHERE {where_sql}
            GROUP BY cairo_month
            ORDER BY cairo_month ASC
        """)
        rows = (await self.db.execute(sql, params)).mappings().all()

        sub_map: dict[str, dict[str, Any]] = {}
        if gate_number is None:
            try:
                sub_clauses = ["status = 'ACTIVE'", "paid_at IS NOT NULL"]
                sub_params: dict[str, Any] = {}
                if start_utc is not None:
                    sub_clauses.append("paid_at >= :start_utc")
                    sub_params["start_utc"] = start_utc
                if end_utc is not None:
                    sub_clauses.append("paid_at < :end_utc")
                    sub_params["end_utc"] = end_utc
                if operator_id is not None:
                    sub_clauses.append("collected_by = :operator_id")
                    sub_params["operator_id"] = operator_id

                if dialect_name == "sqlite":
                    sub_month_expr = "SUBSTR(DATE(paid_at, '+2 hours'), 1, 7)"
                else:
                    sub_month_expr = "TO_CHAR((paid_at + INTERVAL '2 hours'), 'YYYY-MM')"

                sub_sql = text(f"""
                    SELECT
                        {sub_month_expr} AS cairo_month,
                        COUNT(*) AS sub_count,
                        COALESCE(SUM(amount_paid_piastres), 0) AS sub_piastres
                    FROM subscriptions
                    WHERE {' AND '.join(sub_clauses)}
                    GROUP BY cairo_month
                """)
                sub_rows = (await self.db.execute(sub_sql, sub_params)).mappings().all()
                sub_map = {str(r["cairo_month"]): dict(r) for r in sub_rows}
            except Exception:
                pass

        all_months: set[str] = set()
        sess_map: dict[str, dict[str, Any]] = {}
        for r in rows:
            m = str(r["cairo_month"])
            if m and m != "None":
                all_months.add(m)
                sess_map[m] = dict(r)
        for m in sub_map.keys():
            if m and m != "None":
                all_months.add(m)

        sorted_months = sorted(list(all_months))
        results: list[dict[str, Any]] = []
        for m in sorted_months:
            s_cnt = int(sess_map[m]["session_count"]) if m in sess_map else 0
            s_piastres = int(sess_map[m]["total_piastres"]) if m in sess_map else 0
            sub_cnt = int(sub_map[m]["sub_count"]) if m in sub_map else 0
            sub_piastres = int(sub_map[m]["sub_piastres"]) if m in sub_map else 0
            results.append({
                "month_str": m,
                "session_count": s_cnt,
                "ticket_piastres": s_piastres,
                "sub_count": sub_cnt,
                "sub_piastres": sub_piastres,
                "total_piastres": s_piastres + sub_piastres,
            })
        return results

    def _build_session_filter_conditions(self, filters: ReportFilters) -> list[Any]:
        conditions = []
        session_time = func.coalesce(
            ParkingSession.exit_time, ParkingSession.entry_time
        )
        if filters.start_date:
            conditions.append(
                session_time >= cairo_date_to_utc_start(filters.start_date)
            )
        if filters.end_date:
            conditions.append(
                session_time < cairo_date_to_utc_end(filters.end_date)
            )
        if filters.gate_number is not None:
            conditions.append(ParkingSession.gate_number == filters.gate_number)
        if filters.operator_id is not None:
            conditions.append(
                or_(
                    ParkingSession.operator_id == filters.operator_id,
                    ParkingSession.exit_operator_id == filters.operator_id,
                )
            )
        if filters.status is not None:
            conditions.append(ParkingSession.status == filters.status)
        if filters.session_type:
            conditions.append(ParkingSession.session_type == filters.session_type)
        if filters.card_code:
            escaped_code = self._escape_like(filters.card_code)
            conditions.append(ParkingSession.card_code.like(f"%{escaped_code}%"))
        if filters.plate_number:
            from services.plate_service import PlateService

            norm_plate = PlateService().search_normalized(filters.plate_number)
            escaped_plate = self._escape_like(norm_plate)
            conditions.append(ParkingSession.plate_number.like(f"%{escaped_plate}%"))
        if filters.long_stay:
            threshold = datetime.utcnow() - timedelta(hours=24)
            conditions.append(ParkingSession.status == SessionStatus.ACTIVE)
            conditions.append(ParkingSession.entry_time < threshold)
        return conditions

    async def get_sessions_filtered(
        self,
        filters: ReportFilters,
        page: int,
        size: int,
    ) -> tuple[list[ParkingSession], int]:
        """Returns paginated sessions and total count matching filters."""
        conditions = self._build_session_filter_conditions(filters)

        count_q = select(func.count(ParkingSession.id))
        if conditions:
            count_q = count_q.where(and_(*conditions))
        total_count = (await self.db.execute(count_q)).scalar_one_or_none() or 0

        data_q = select(ParkingSession)
        if conditions:
            data_q = data_q.where(and_(*conditions))
        data_q = (
            data_q.order_by(ParkingSession.entry_time.desc())
            .offset((page - 1) * size)
            .limit(size)
        )
        sessions = list((await self.db.execute(data_q)).scalars().all())
        return sessions, total_count

    async def get_sessions_for_export(
        self,
        filters: ReportFilters,
        chunk_size: int = 500,
    ) -> AsyncIterator[ParkingSession]:
        """Yields sessions matching filters in chunks without loading all
        into memory.
        """
        conditions = self._build_session_filter_conditions(filters)
        offset = 0
        while True:
            data_q = select(ParkingSession)
            if conditions:
                data_q = data_q.where(and_(*conditions))
            data_q = (
                data_q.order_by(ParkingSession.entry_time.desc())
                .offset(offset)
                .limit(chunk_size)
            )
            chunk = list((await self.db.execute(data_q)).scalars().all())
            if not chunk:
                break
            for s in chunk:
                yield s
            offset += chunk_size
            await asyncio.sleep(0)

    @staticmethod
    def _escape_like(value: str) -> str:
        """Escapes % and _ characters for SQL LIKE queries."""
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


__all__ = ["ReportRepository"]

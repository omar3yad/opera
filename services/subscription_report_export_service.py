"""Printable Excel workbook of the subscriptions report (تقرير الاشتراكات).

Same filters and order as the report page. Sheet 1 lists each subscriber
once (their latest renewal) with a totals row and the new/renewal split; sheet 2 sums the money
per plan. Uses the look of the shifts and subscribers workbooks so the
printed reports match. Money is written as real numbers in EGP, so the sheet
can still be summed and filtered.
"""
from __future__ import annotations

import io
from datetime import datetime

import openpyxl
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from services.shift_export_service import (
    MONEY_FMT,
    TOTAL_FILL,
    ZEBRA,
    _egp,
    _header,
    _page_setup,
    _style_row,
    _title_block,
)
from utils.time import utc_to_cairo

STATUS_LABELS = {"ACTIVE": "نشط", "PENDING": "معلق", "EXPIRED": "منتهي", "CANCELLED": "ملغي"}
DATE_FMT = "yyyy-mm-dd"
_RIGHT = Alignment(horizontal="right", vertical="center", wrap_text=True)


def is_renewal(row: dict) -> bool:
    """Same rule as the report page: linked to an older subscription, or renewed before."""
    return bool(row.get("previous_subscription_id") or (row.get("renewal_count") or 0) > 0)


def _paid_day(row: dict):
    paid = row.get("paid_at") or row.get("created_at")  # same as the report page
    return utc_to_cairo(paid).date() if paid else None


def latest_per_subscriber(rows: list[dict]) -> list[dict]:
    """One row per subscriber: their latest subscription (newest start date,
    then newest payment), with how many payments they made among `rows` and
    their total. Keeps the order `rows` came in (the page's sort)."""
    def newest(r):
        return (r.get("start_date"), r.get("paid_at") or r.get("created_at"), r.get("id") or 0)

    latest: dict = {}
    count: dict = {}
    total: dict = {}
    for r in rows:
        key = r.get("subscriber_id")
        count[key] = count.get(key, 0) + 1
        total[key] = total.get(key, 0) + (r.get("amount_paid_piastres") or 0)
        if key not in latest or newest(r) > newest(latest[key]):
            latest[key] = r
    keep = {id(r) for r in latest.values()}
    return [
        {**r, "payments": count[r.get("subscriber_id")], "paid_total": total[r.get("subscriber_id")]}
        for r in rows if id(r) in keep
    ]


def build_subscriptions_report_workbook(
    *,
    rows: list[dict],
    summary: dict,
    plan_labels: dict[int, str],
    garage_name: str,
    filter_lines: str,
    printed_by: str,
    printed_at: datetime,
) -> bytes:
    """Sheet 1 has one row per subscriber (their latest renewal), so a monthly
    subscriber is not listed twelve times; the payment count and the total
    they paid in the period keep the money equal to the report page."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "الاشتراكات"
    headers = [
        "م", "المشترك", "الهاتف", "رقم اللوحة", "كود الكارت", "الباقة", "النوع",
        "تاريخ البدء", "تاريخ الانتهاء", "يوم الدفع", "المحصل", "الحالة",
        "مبلغ آخر تجديد (ج.م)", "عدد الدفعات", "إجمالي المدفوع في الفترة (ج.م)",
    ]
    n = len(headers)
    people = latest_per_subscriber(rows)
    total_amount = sum(r.get("amount_paid_piastres") or 0 for r in rows)
    stamp = printed_at.strftime("%Y-%m-%d %H:%M")
    hdr = _title_block(ws, n, [
        (garage_name, 18, True),
        (f"تقرير الاشتراكات — {len(people):,} مشترك ({len(rows):,} دفعة) — الإجمالي {total_amount / 100:,.2f} ج.م", 14, True),
        (filter_lines + "   —   لكل مشترك آخر تجديد فقط", 11, False),
        (f"تاريخ الطباعة: {stamp}   —   بواسطة: {printed_by}", 10, False),
    ])
    _header(ws, hdr, headers)

    r = hdr
    for i, row in enumerate(people, start=1):
        r += 1
        values = [
            i,
            row.get("subscriber_name") or "",
            row.get("phone_number") or "",
            row.get("plate_number") or "",
            row.get("card_code") or "",
            row.get("plan_name") or "",
            "تجديد" if is_renewal(row) else "جديد",
            row.get("start_date"),
            row.get("end_date"),
            _paid_day(row),
            row.get("collector_name") or "",
            STATUS_LABELS.get(row.get("status") or "", row.get("status") or ""),
            _egp(row.get("amount_paid_piastres") or 0),
            row["payments"],
            _egp(row["paid_total"]),
        ]
        for col, v in enumerate(values, start=1):
            ws.cell(row=r, column=col, value=v)
        _style_row(ws, r, n, ZEBRA if i % 2 == 0 else None)
        ws.cell(row=r, column=2).alignment = _RIGHT
        for col in (8, 9, 10):
            ws.cell(row=r, column=col).number_format = DATE_FMT
        ws.cell(row=r, column=13).number_format = MONEY_FMT
        ws.cell(row=r, column=15).number_format = MONEY_FMT
    last_data_row = r

    # Totals row, then the new / renewal split (over every payment).
    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=n - 2)
    ws.cell(row=r, column=1, value=f"الإجمالي ({len(people):,} مشترك)")
    ws.cell(row=r, column=n - 1, value=len(rows))
    ws.cell(row=r, column=n, value=_egp(total_amount))
    _style_row(ws, r, n, TOTAL_FILL, bold=True)
    ws.cell(row=r, column=n).number_format = MONEY_FMT
    for key, label in (("new", "منها اشتراكات جديدة"), ("renewal", "منها تجديدات")):
        part = summary.get(key) or {"count": 0, "amount": 0}
        r += 1
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=n - 2)
        ws.cell(row=r, column=1, value=label)
        ws.cell(row=r, column=n - 1, value=part["count"])
        ws.cell(row=r, column=n, value=_egp(part["amount"]))
        _style_row(ws, r, n, None)
        ws.cell(row=r, column=n).number_format = MONEY_FMT

    for col, width in enumerate((6, 28, 15, 18, 12, 24, 9, 12, 12, 12, 18, 9, 14, 10, 16), start=1):
        ws.column_dimensions[get_column_letter(col)].width = width
    if rows:
        ws.auto_filter.ref = f"A{hdr}:{get_column_letter(n)}{last_data_row}"
    _page_setup(ws, hdr, f"{garage_name} — تقرير الاشتراكات")

    # Sheet 2: money per plan (all matching rows, most money first).
    ws2 = wb.create_sheet("حسب الباقة")
    headers2 = ["م", "الباقة", "عدد الاشتراكات", "الإجمالي (ج.م)"]
    hdr2 = _title_block(ws2, len(headers2), [
        (garage_name, 16, True),
        ("إجمالي كل باقة", 13, True),
        (filter_lines, 10, False),
    ])
    _header(ws2, hdr2, headers2)
    r2 = hdr2
    plans = summary.get("plans") or []
    for i, p in enumerate(plans, start=1):
        r2 += 1
        for col, v in enumerate(
            (i, plan_labels.get(p["plan_id"], "—"), p["count"], _egp(p["amount"])), start=1
        ):
            ws2.cell(row=r2, column=col, value=v)
        _style_row(ws2, r2, 4, ZEBRA if i % 2 == 0 else None)
        ws2.cell(row=r2, column=2).alignment = _RIGHT
        ws2.cell(row=r2, column=3).number_format = "#,##0"
        ws2.cell(row=r2, column=4).number_format = MONEY_FMT
    r2 += 1
    for col, v in enumerate(
        ("", "الإجمالي", sum(p["count"] for p in plans), _egp(sum(p["amount"] for p in plans))), start=1
    ):
        ws2.cell(row=r2, column=col, value=v)
    _style_row(ws2, r2, 4, TOTAL_FILL, bold=True)
    ws2.cell(row=r2, column=3).number_format = "#,##0"
    ws2.cell(row=r2, column=4).number_format = MONEY_FMT
    for col, width in enumerate((6, 34, 16, 18), start=1):
        ws2.column_dimensions[get_column_letter(col)].width = width
    _page_setup(ws2, hdr2, f"{garage_name} — تقرير الاشتراكات حسب الباقة")
    ws2.page_setup.orientation = "portrait"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

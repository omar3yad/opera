"""Excel list of subscribers, matching the filters of the subscribers page.

One row per subscriber with their current subscription (plan, status, end
date, days left). Uses the same look as the shifts workbook so the printed
reports feel like one set.
"""
from __future__ import annotations

import io
from datetime import date, datetime

import openpyxl
from openpyxl.utils import get_column_letter

from services.shift_export_service import (
    MONEY_FMT,
    ZEBRA,
    _egp,
    _header,
    _page_setup,
    _style_row,
    _title_block,
)
from utils.grace import grace_left

# Row state on the subscribers page, Excel and print view: (key, label).
STATE_LABELS = {
    "active": "ساري",
    "expiring": "ينتهي قريبًا",
    "pending": "لم يبدأ بعد",
    "grace": "فترة سماح",
    "expired": "منتهي",
    "cancelled": "ملغي",
    "none": "بدون اشتراك",
}
EXPIRING_SOON_DAYS = 7


def subscription_state(sub, today: date) -> tuple[str, int | None]:
    """(state key, days left) for a subscriber's current subscription.

    Days left counts today as a valid day: a subscription ending today has 0
    days left and is still running. An ACTIVE subscription past its end date
    counts as expired, the same way the status tabs count it."""
    cur = getattr(sub, "active_subscription", None)
    if cur is None:
        return "none", None
    days_left = (cur.end_date - today).days if cur.end_date else None
    status = cur.status.value
    if status == "CANCELLED":
        return "cancelled", days_left
    if grace_left(cur, today) is not None:
        return "grace", days_left
    if status == "EXPIRED" or (days_left is not None and days_left < 0):
        return "expired", days_left
    if status == "PENDING":
        return "pending", days_left
    if days_left is not None and days_left <= EXPIRING_SOON_DAYS:
        return "expiring", days_left
    return "active", days_left


def build_subscribers_workbook(
    *,
    subscribers: list,
    today: date,
    garage_name: str,
    filter_lines: str,
    printed_by: str,
    printed_at: datetime,
) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "المشتركين"
    headers = [
        "م", "الاسم", "الشركة", "رقم اللوحة", "كود الكارت", "الهاتف",
        "الباقة", "الحالة", "تاريخ البدء", "تاريخ الانتهاء", "الأيام المتبقية", "سعر الباقة (ج.م)",
    ]
    n = len(headers)
    stamp = printed_at.strftime("%Y-%m-%d %H:%M")
    hdr = _title_block(ws, n, [
        (garage_name, 18, True),
        (f"قائمة المشتركين — {len(subscribers)} مشترك", 14, True),
        (filter_lines, 11, False),
        (f"تاريخ الطباعة: {stamp}   —   بواسطة: {printed_by}", 10, False),
    ])
    _header(ws, hdr, headers)

    r = hdr
    for i, sub in enumerate(subscribers, start=1):
        r += 1
        cur = getattr(sub, "active_subscription", None)
        key, days_left = subscription_state(sub, today)
        price = getattr(cur, "plan_price", None) if cur is not None else None
        if cur is not None and price is None:
            price = cur.plan_price_snapshot
        values = [
            i,
            sub.full_name,
            sub.company_name or "",
            sub.plate_number or "",
            (getattr(cur, "card_code", None) or "") if cur is not None else "",
            sub.phone_number or "",
            (getattr(cur, "plan_label", None) or "") if cur is not None else "",
            STATE_LABELS[key],
            cur.start_date if cur is not None else None,
            cur.end_date if cur is not None else None,
            days_left if key in ("active", "expiring", "pending") else None,
            _egp(price),
        ]
        for col, v in enumerate(values, start=1):
            ws.cell(row=r, column=col, value=v)
        _style_row(ws, r, n, ZEBRA if i % 2 == 0 else None)
        for col in (9, 10):
            ws.cell(row=r, column=col).number_format = "yyyy-mm-dd"
        ws.cell(row=r, column=12).number_format = MONEY_FMT

    for col, width in enumerate((6, 28, 22, 16, 12, 15, 22, 13, 13, 13, 11, 14), start=1):
        ws.column_dimensions[get_column_letter(col)].width = width
    if subscribers:
        ws.auto_filter.ref = f"A{hdr}:{get_column_letter(n)}{r}"
    _page_setup(ws, hdr, f"{garage_name} — قائمة المشتركين")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

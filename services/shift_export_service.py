"""Printable Excel workbook of shifts, for the manager to review with staff.

Sheet 1 lists every shift (oldest first) with its computed revenue, the
cash the worker handed in, the difference and a signature column. Sheet 2
sums the same numbers per worker. Money is stored in piastres and written
to Excel as real numbers in EGP, so the sheet can still be summed/filtered.
"""
from __future__ import annotations

import io
from datetime import date, datetime

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from models.shift import Shift
from utils.time import utc_to_cairo

FONT = "Arial"
NAVY = "1E3A8A"
ZEBRA = "F1F5F9"
TOTAL_FILL = "E2E8F0"
RED = "B91C1C"
GREEN = "15803D"
MONEY_FMT = '#,##0.00;[Red]-#,##0.00;"-"'
DT_FMT = "yyyy-mm-dd  hh:mm"

_thin = Side(style="thin", color="94A3B8")
BORDER = Border(left=_thin, right=_thin, top=_thin, bottom=_thin)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _egp(piastres: int | None) -> float | None:
    return None if piastres is None else piastres / 100


def _duration(start: datetime, end: datetime | None) -> str:
    if end is None:
        return "—"
    minutes = max(int((end - start).total_seconds() // 60), 0)
    return f"{minutes // 60}س {minutes % 60:02d}د"


def _title_block(ws: Worksheet, ncols: int, lines: list[tuple[str, int, bool]]) -> int:
    """Merged title lines across the table width; returns the next free row."""
    row = 1
    for text, size, bold in lines:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=ncols)
        c = ws.cell(row=row, column=1, value=text)
        c.font = Font(name=FONT, size=size, bold=bold, color=NAVY if bold else "334155")
        c.alignment = CENTER
        ws.row_dimensions[row].height = size * 1.9
        row += 1
    return row + 1  # one blank spacer row


def _header(ws: Worksheet, row: int, headers: list[str]) -> None:
    for col, h in enumerate(headers, start=1):
        c = ws.cell(row=row, column=col, value=h)
        c.font = Font(name=FONT, size=11, bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", start_color=NAVY)
        c.alignment = CENTER
        c.border = BORDER
    ws.row_dimensions[row].height = 32


def _style_row(ws: Worksheet, row: int, ncols: int, fill: str | None, bold=False) -> None:
    for col in range(1, ncols + 1):
        c = ws.cell(row=row, column=col)
        c.font = Font(name=FONT, size=10, bold=bold)
        c.alignment = CENTER
        c.border = BORDER
        if fill:
            c.fill = PatternFill("solid", start_color=fill)
    ws.row_dimensions[row].height = 22


def _diff_font(c, value: float | None, bold=False) -> None:
    if value:
        c.font = Font(name=FONT, size=10, bold=True, color=RED if value < 0 else GREEN)
    elif bold:
        c.font = Font(name=FONT, size=10, bold=True)


def _page_setup(ws: Worksheet, header_row: int, footer_note: str) -> None:
    ws.sheet_view.rightToLeft = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.6
    ws.print_title_rows = f"{header_row}:{header_row}"
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    ws.oddFooter.center.text = "صفحة &P من &N"
    ws.oddFooter.right.text = footer_note


def build_shifts_workbook(
    *,
    shifts: list[Shift],
    totals: dict[int, int],
    counts: dict[int, dict[str, int]],
    operator_names: dict[int, str],
    garage_name: str,
    filter_lines: str,
    printed_by: str,
    printed_at: datetime,
) -> bytes:
    shifts = sorted(shifts, key=lambda s: s.started_at)
    wb = openpyxl.Workbook()

    # ---------------- Sheet 1: shift by shift ----------------
    ws = wb.active
    ws.title = "الورديات"
    headers = [
        "م", "رقم الوردية", "العامل", "البوابة", "البداية", "النهاية", "المدة",
        "سيارات خرجت", "منها مشتركين", "كروت مفقودة",
        "الإيراد المحسوب (ج.م)", "النقدية المسلّمة (ج.م)",
        "الفارق (ج.م)", "الحالة", "توقيع العامل",
    ]
    n = len(headers)
    stamp = printed_at.strftime("%Y-%m-%d %H:%M")
    hdr = _title_block(ws, n, [
        (garage_name, 18, True),
        ("تقرير مراجعة الورديات", 14, True),
        (filter_lines, 11, False),
        (f"تاريخ الطباعة: {stamp}   —   بواسطة: {printed_by}", 10, False),
    ])
    _header(ws, hdr, headers)

    sum_exits = sum_subs = sum_lost = 0
    sum_rev = sum_cash = sum_diff = 0
    per_worker: dict[int, dict] = {}

    r = hdr
    for i, s in enumerate(shifts, start=1):
        r += 1
        computed = totals.get(s.id, 0)
        cnt = counts.get(s.id, {"exits": 0, "subscribers": 0, "lost": 0})
        cash = s.closing_cash_egp
        diff = None if cash is None else cash - computed
        start = utc_to_cairo(s.started_at)
        end = utc_to_cairo(s.ended_at) if s.ended_at else None
        values = [
            i, s.id, operator_names.get(s.operator_id, "—"), f"بوابة {s.gate_number}",
            start, end or "مفتوح", _duration(start, end),
            cnt["exits"], cnt["subscribers"], cnt["lost"],
            _egp(computed), _egp(cash) if cash is not None else "—",
            _egp(diff) if diff is not None else "—",
            "مغلق" if s.ended_at else "مفتوح", "",
        ]
        for col, v in enumerate(values, start=1):
            ws.cell(row=r, column=col, value=v)
        _style_row(ws, r, n, ZEBRA if i % 2 == 0 else None)
        ws.cell(row=r, column=5).number_format = DT_FMT
        if end:
            ws.cell(row=r, column=6).number_format = DT_FMT
        for col in (11, 12, 13):
            ws.cell(row=r, column=col).number_format = MONEY_FMT
        _diff_font(ws.cell(row=r, column=13), _egp(diff))

        sum_exits += cnt["exits"]
        sum_subs += cnt["subscribers"]
        sum_lost += cnt["lost"]
        sum_rev += computed
        w = per_worker.setdefault(s.operator_id, {
            "shifts": 0, "exits": 0, "lost": 0, "rev": 0, "cash": 0, "diff": 0,
        })
        w["shifts"] += 1
        w["exits"] += cnt["exits"]
        w["lost"] += cnt["lost"]
        w["rev"] += computed
        if cash is not None:
            sum_cash += cash
            sum_diff += diff
            w["cash"] += cash
            w["diff"] += diff

    # totals row
    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=7)
    ws.cell(row=r, column=1, value=f"الإجمالي ({len(shifts)} وردية)")
    for col, v in ((8, sum_exits), (9, sum_subs), (10, sum_lost),
                   (11, _egp(sum_rev)), (12, _egp(sum_cash)), (13, _egp(sum_diff))):
        ws.cell(row=r, column=col, value=v)
    _style_row(ws, r, n, TOTAL_FILL, bold=True)
    for col in (11, 12, 13):
        ws.cell(row=r, column=col).number_format = MONEY_FMT
    _diff_font(ws.cell(row=r, column=13), _egp(sum_diff), bold=True)
    ws.row_dimensions[r].height = 26

    # notes + signatures
    r += 2
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=n)
    note = ws.cell(row=r, column=1, value=(
        "ملاحظات: الإيراد المحسوب = مجموع السيارات التي خرجت أثناء الوردية. "
        "الفارق = النقدية المسلّمة − الإيراد المحسوب (بالأحمر = عجز، بالأخضر = زيادة). "
        "الورديات المفتوحة لا يُحسب لها فارق."
    ))
    note.font = Font(name=FONT, size=9, italic=True, color="475569")
    note.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
    ws.row_dimensions[r].height = 30
    r += 2
    for start_col, label in ((2, "توقيع المراجع"), (7, "توقيع المحاسب"), (12, "توقيع المدير")):
        ws.merge_cells(start_row=r, start_column=start_col, end_row=r, end_column=start_col + 2)
        c = ws.cell(row=r, column=start_col, value=f"{label}: ....................................")
        c.font = Font(name=FONT, size=11, bold=True)
        c.alignment = CENTER
    ws.row_dimensions[r].height = 34

    widths = [5, 10, 22, 10, 18, 18, 10, 11, 11, 10, 16, 16, 14, 9, 20]
    for idx, wdt in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = wdt
    _page_setup(ws, hdr, garage_name)

    # ---------------- Sheet 2: per worker ----------------
    ws2 = wb.create_sheet("ملخص العمال")
    headers2 = [
        "م", "العامل", "عدد الورديات", "سيارات خرجت", "كروت مفقودة",
        "الإيراد المحسوب (ج.م)", "النقدية المسلّمة (ج.م)", "الفارق (ج.م)", "التوقيع",
    ]
    n2 = len(headers2)
    hdr2 = _title_block(ws2, n2, [
        (garage_name, 18, True),
        ("ملخص الورديات حسب العامل", 14, True),
        (filter_lines, 11, False),
    ])
    _header(ws2, hdr2, headers2)
    r = hdr2
    workers = sorted(per_worker.items(), key=lambda kv: operator_names.get(kv[0], ""))
    for i, (op_id, w) in enumerate(workers, start=1):
        r += 1
        values = [i, operator_names.get(op_id, "—"), w["shifts"], w["exits"], w["lost"],
                  _egp(w["rev"]), _egp(w["cash"]), _egp(w["diff"]), ""]
        for col, v in enumerate(values, start=1):
            ws2.cell(row=r, column=col, value=v)
        _style_row(ws2, r, n2, ZEBRA if i % 2 == 0 else None)
        for col in (6, 7, 8):
            ws2.cell(row=r, column=col).number_format = MONEY_FMT
        _diff_font(ws2.cell(row=r, column=8), _egp(w["diff"]))
        ws2.row_dimensions[r].height = 26
    r += 1
    ws2.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
    ws2.cell(row=r, column=1, value="الإجمالي")
    for col, v in ((3, len(shifts)), (4, sum_exits), (5, sum_lost),
                   (6, _egp(sum_rev)), (7, _egp(sum_cash)), (8, _egp(sum_diff))):
        ws2.cell(row=r, column=col, value=v)
    _style_row(ws2, r, n2, TOTAL_FILL, bold=True)
    for col in (6, 7, 8):
        ws2.cell(row=r, column=col).number_format = MONEY_FMT
    _diff_font(ws2.cell(row=r, column=8), _egp(sum_diff), bold=True)

    for idx, wdt in enumerate([5, 26, 12, 12, 12, 18, 18, 15, 22], start=1):
        ws2.column_dimensions[get_column_letter(idx)].width = wdt
    _page_setup(ws2, hdr2, garage_name)
    ws2.page_setup.orientation = "portrait"

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def describe_filters(
    *, start: date | None, end: date | None, gate: int | None,
    operator: str | None, status: str | None, overdue: bool,
) -> str:
    if start and end:
        period = f"من {start} إلى {end}" if start != end else f"يوم {start}"
    elif start:
        period = f"من {start}"
    elif end:
        period = f"حتى {end}"
    else:
        period = "كل الفترات"
    parts = [f"الفترة: {period}"]
    parts.append(f"البوابة: {gate}" if gate else "كل البوابات")
    parts.append(f"العامل: {operator}" if operator else "كل العمال")
    if status:
        parts.append("الورديات المفتوحة فقط" if status == "open" else "الورديات المغلقة فقط")
    if overdue:
        parts.append("المتأخرة فقط")
    return "   |   ".join(parts)

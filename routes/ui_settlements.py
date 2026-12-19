"""Monthly settlement pages (تسوية الانتظار / تسوية الاشتراكات).

They live next to their reports: /ui/admin/reports/revenue/settlement and
/ui/admin/reports/subscriptions/settlement, shown as a second tab.
"""
import io
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import get_settings
from database import get_db
from models.user import User
from routes.ui_admin import require_admin_ui
from services.audit_service import AuditService
from utils.time import utc_to_cairo
from services.settlement_service import (
    SETTLEMENT_PARKING,
    SETTLEMENT_SUBSCRIPTIONS,
    SettlementError,
    SettlementService,
    current_month,
    month_label,
    parse_month,
)

router = APIRouter(prefix="/ui/admin", tags=["ui-settlements"])

# URL slug -> kind, and what the page says about it.
KINDS = {
    "revenue": {
        "kind": SETTLEMENT_PARKING,
        "title": "تسوية الانتظار",
        "report_url": "/ui/admin/reports/revenue",
        "report_title": "تقرير الإيرادات",
        "people_label": "الكاشير",
        "items_label": "ورديات",
        "rule": "تُحتسب الوردية على الشهر الذي فُتحت فيه، بمبالغ السيارات التي خرجت خلالها.",
    },
    "subscriptions": {
        "kind": SETTLEMENT_SUBSCRIPTIONS,
        "title": "تسوية الاشتراكات",
        "report_url": "/ui/admin/reports/subscriptions",
        "report_title": "تقرير الاشتراكات",
        "people_label": "المحصّل",
        "items_label": "اشتراكات",
        "rule": "يُحتسب الاشتراك على الشهر الذي دُفع فيه، باسم من حصّله.",
    },
}
SLUG_BY_KIND = {v["kind"]: k for k, v in KINDS.items()}


def _kind_or_404(slug: str) -> dict:
    meta = KINDS.get(slug)
    if meta is None:
        raise HTTPException(status_code=404, detail="Not found")
    return {**meta, "slug": slug}


def _page_url(slug: str, month_value: str, **params: str) -> str:
    url = f"/ui/admin/reports/{slug}/settlement?month={month_value}"
    for k, v in params.items():
        url += f"&{k}={quote(v)}"
    return url


async def _user_names(db: AsyncSession, ids: set[int | None]) -> dict[int, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    res = await db.execute(select(User.id, User.full_name, User.username).where(User.id.in_(ids)))
    return {r.id: (r.full_name or r.username) for r in res.all()}


@router.get("/reports/{slug}/settlement")
async def settlement_page(
    slug: str,
    request: Request,
    month: str | None = None,
    error: str | None = None,
    ok: str | None = None,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    meta = _kind_or_404(slug)
    svc = SettlementService(db)
    # Default: the current month (it can be settled any time now).
    selected = parse_month(month) or current_month()
    view = await svc.month_view(meta["kind"], selected)
    strip = await svc.month_strip(meta["kind"], selected)

    names = await _user_names(
        db,
        {x.settled_by for x in view.settlements}
        | {h.settled_by for h in view.history}
        | {h.cancelled_by for h in view.history},
    )

    return request.app.state.templates.TemplateResponse(
        "admin/reports/settlement.html",
        {
            "request": request,
            "user": current_user,
            "meta": meta,
            "view": view,
            "strip": strip,
            "month_value": selected.strftime("%Y-%m"),
            "month_label": month_label(selected),
            "names": names,
            "error": error,
            "ok": ok,
        },
    )


@router.post("/reports/{slug}/settlement")
async def settlement_create(
    slug: str,
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    meta = _kind_or_404(slug)
    form = await request.form()
    month_value = str(form.get("month") or "")
    selected = parse_month(month_value)
    if selected is None:
        raise HTTPException(status_code=422, detail="Invalid month")

    book_by_person = {k[len("book_"):]: str(v) for k, v in form.items() if k.startswith("book_")}
    note_by_person = {k[len("note_"):]: str(v) for k, v in form.items() if k.startswith("note_")}
    svc = SettlementService(db, AuditService(db))
    try:
        await svc.settle(
            kind=meta["kind"],
            month=selected,
            admin_id=current_user.id,
            book_total=str(form.get("book_total") or ""),
            book_by_person=book_by_person,
            note_by_person=note_by_person,
            note=str(form.get("note") or ""),
        )
    except SettlementError as e:
        await db.rollback()
        return RedirectResponse(_page_url(slug, month_value, error=e.message), status_code=303)
    return RedirectResponse(
        _page_url(slug, month_value, ok=f"تم اعتماد التسوية ({month_label(selected)}). ما يُسجَّل بعد الآن يظهر هنا كجديد لتسويته لاحقاً."),
        status_code=303,
    )


@router.post("/settlements/{settlement_id}/cancel")
async def settlement_cancel(
    settlement_id: int,
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    form = await request.form()
    svc = SettlementService(db, AuditService(db))
    existing = await svc.get(settlement_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Not found")
    slug = SLUG_BY_KIND[existing.kind]
    month_value = existing.month.strftime("%Y-%m")
    try:
        await svc.cancel(settlement_id, current_user.id, str(form.get("reason") or ""))
    except SettlementError as e:
        await db.rollback()
        return RedirectResponse(_page_url(slug, month_value, error=e.message), status_code=303)
    return RedirectResponse(
        _page_url(slug, month_value, ok="تم إلغاء التسوية، وعادت مبالغها إلى «جديد لم تتم تسويته»."),
        status_code=303,
    )


def _sheet_from_settlement(settlement) -> dict:
    """Rows and totals of an approved (or cancelled) settlement, for print / Excel."""
    return {
        "rows": [
            {"name": l.user_name, "count": l.item_count, "system": l.system_piastres,
             "book": l.book_piastres, "diff": l.difference_piastres, "note": l.note or "", "shifts": []}
            for l in settlement.lines
        ],
        "item_count": settlement.item_count,
        "system_total": settlement.system_total_piastres,
        "book_total": settlement.book_total_piastres,
        "diff_total": settlement.difference_piastres,
        "note": settlement.note or "",
    }


def _sheet_from_view(view) -> dict:
    """What the month has that is not settled yet, as the system sees it: book columns are left empty."""
    return {
        "after": view.settlement.covered_until if view.settlement else None,
        "rows": [
            {"name": p.name, "count": p.item_count, "system": p.system_piastres,
             "book": None, "diff": None, "note": "", "shifts": p.shifts}
            for p in view.people
        ],
        "item_count": view.item_count,
        "system_total": view.system_total_piastres,
        "book_total": None,
        "diff_total": None,
        "note": "",
    }


async def _month_sheet(db: AsyncSession, meta: dict, selected) -> tuple[dict, object, object]:
    """(sheet, view, settlement): what is not settled yet (system numbers) when
    there is something new, else the month's newest settlement."""
    view = await SettlementService(db).month_view(meta["kind"], selected)
    sheet = _sheet_from_view(view)
    if view.has_new:
        return sheet, view, None
    if view.settlement is not None:
        by_name = {r["name"]: r["shifts"] for r in sheet["rows"]}
        sheet = _sheet_from_settlement(view.settlement)
        for r in sheet["rows"]:
            r["shifts"] = by_name.get(r["name"], [])
    return sheet, view, view.settlement


def _render_print(request: Request, current_user: User, meta: dict, month, sheet: dict, settlement, names: dict):
    return request.app.state.templates.TemplateResponse(
        "admin/reports/settlement_print.html",
        {
            "request": request,
            "user": current_user,
            "meta": meta,
            "s": settlement,
            "sheet": sheet,
            "is_parking": meta["slug"] == "revenue",
            "month_value": month.strftime("%Y-%m"),
            "month_label": month_label(month),
            "names": names,
            "garage_name": get_settings().GARAGE_NAME,
        },
    )


@router.get("/settlements/{settlement_id}/print")
async def settlement_print(
    settlement_id: int,
    request: Request,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    svc = SettlementService(db)
    settlement = await svc.get(settlement_id)
    if settlement is None:
        raise HTTPException(status_code=404, detail="Not found")
    meta = {**KINDS[SLUG_BY_KIND[settlement.kind]], "slug": SLUG_BY_KIND[settlement.kind]}
    names = await _user_names(db, {settlement.settled_by, settlement.cancelled_by})
    return _render_print(request, current_user, meta, settlement.month,
                         _sheet_from_settlement(settlement), settlement, names)


@router.get("/reports/{slug}/settlement/print")
async def settlement_month_print(
    slug: str,
    request: Request,
    month: str | None = None,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    """Paper copy of a month: the approved settlement, or (not settled yet) the system's
    numbers with empty book columns to fill in by hand."""
    meta = _kind_or_404(slug)
    selected = parse_month(month) or current_month()
    sheet, _view, settlement = await _month_sheet(db, meta, selected)
    names = await _user_names(db, {settlement.settled_by} if settlement else set())
    return _render_print(request, current_user, meta, selected, sheet, settlement, names)


def _xlsx(meta: dict, month, sheet: dict, settlement, names: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    egp = lambda p: None if p is None else p / 100  # noqa: E731
    money = '#,##0.##'
    thin = Side(style="thin", color="BBBBBB")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="E5E7EB")
    bold = Font(bold=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "التسوية"
    ws.sheet_view.rightToLeft = True
    ws.append([f"{meta['title']} — {month_label(month)}"])
    ws["A1"].font = Font(bold=True, size=14)
    if settlement is not None:
        status = (
            f"تسوية #{settlement.id} — اعتمدها {names.get(settlement.settled_by, '—')} يوم "
            f"{utc_to_cairo(settlement.settled_at):%Y-%m-%d %H:%M} — تشمل ما سُجّل حتى "
            f"{utc_to_cairo(settlement.covered_until):%Y-%m-%d %H:%M}"
        )
        if settlement.cancelled_at:
            status = "تسوية ملغاة"
    else:
        status = "لم تتم تسويته بعد — أرقام النظام فقط"
        if sheet.get("after"):
            status += f" (ما سُجّل بعد آخر تسوية في {utc_to_cairo(sheet['after']):%Y-%m-%d %H:%M})"
    ws.append([status])
    ws.append([])
    header = [meta["people_label"], meta["items_label"], "النظام (ج.م)", "الدفتر (ج.م)", "الفرق (ج.م)", "ملاحظة"]
    ws.append(header)
    hr = ws.max_row
    for c in ws[hr]:
        c.font, c.fill, c.border = bold, head_fill, box
    for r in sheet["rows"]:
        ws.append([r["name"], r["count"], egp(r["system"]), egp(r["book"]), egp(r["diff"]), r["note"]])
    ws.append(["الإجمالي", sheet["item_count"], egp(sheet["system_total"]), egp(sheet["book_total"]),
               egp(sheet["diff_total"]), sheet["note"]])
    for row in ws.iter_rows(min_row=hr + 1, max_row=ws.max_row):
        for c in row:
            c.border = box
        for c in row[2:5]:
            c.number_format = money
    for c in ws[ws.max_row]:
        c.font = bold
    for col, width in zip("ABCDEF", (28, 12, 16, 16, 16, 34)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = ws.cell(row=hr + 1, column=1)

    shifts = [(r["name"], sh) for r in sheet["rows"] for sh in r["shifts"]]
    if shifts:
        ws2 = wb.create_sheet("الورديات")
        ws2.sheet_view.rightToLeft = True
        ws2.append(["الكاشير", "الوردية", "البوابة", "من", "إلى", "مبلغ النظام (ج.م)"])
        for c in ws2[1]:
            c.font, c.fill, c.border = bold, head_fill, box
        for name, sh in shifts:
            ws2.append([
                name, sh.id, sh.gate_number,
                f"{utc_to_cairo(sh.started_at):%Y-%m-%d %H:%M}",
                f"{utc_to_cairo(sh.ended_at):%Y-%m-%d %H:%M}" if sh.ended_at else "ما زالت مفتوحة",
                egp(sh.total_piastres),
            ])
        for row in ws2.iter_rows(min_row=2):
            for c in row:
                c.border = box
            row[5].number_format = money
        for col, width in zip("ABCDEF", (28, 10, 10, 18, 18, 18)):
            ws2.column_dimensions[col].width = width
        ws2.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@router.get("/settlements/{settlement_id}/export.xlsx")
async def settlement_excel(
    settlement_id: int,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    settlement = await SettlementService(db).get(settlement_id)
    if settlement is None:
        raise HTTPException(status_code=404, detail="Not found")
    slug = SLUG_BY_KIND[settlement.kind]
    meta = {**KINDS[slug], "slug": slug}
    names = await _user_names(db, {settlement.settled_by})
    data = _xlsx(meta, settlement.month, _sheet_from_settlement(settlement), settlement, names)
    filename = f"settlement-{slug}-{settlement.month:%Y-%m}-{settlement.id}.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/reports/{slug}/settlement/export.xlsx")
async def settlement_month_excel(
    slug: str,
    month: str | None = None,
    current_user: User = Depends(require_admin_ui),
    db: AsyncSession = Depends(get_db),
):
    meta = _kind_or_404(slug)
    selected = parse_month(month) or current_month()
    sheet, _view, settlement = await _month_sheet(db, meta, selected)
    names = await _user_names(db, {settlement.settled_by} if settlement else set())
    data = _xlsx(meta, selected, sheet, settlement, names)
    filename = f"settlement-{slug}-{selected:%Y-%m}.xlsx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


__all__ = ["router"]

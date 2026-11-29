# Plan: Club-member cards (عضو نادي) for pgms-elnady
> Terminology note (2026-11-29): the user-facing Arabic name is now "عضو جيم" (gym member), not "عضو نادي". Code identifiers stay `CLUB`.

Status: NOT STARTED. Written 2026-11-26 for an implementing agent.
Repo: `/srv/pgms-elnady/app` (FastAPI + SQLAlchemy async + Jinja, PostgreSQL in prod, SQLite in tests).

Read this whole file before writing any code. Do the phases in order and commit after each one.

---

## 0. Hard rules (production safety)

This server also runs three other live garages: `pgms` (port 8000), `pgms-saas` (8002) and `pgms-babelooq` (8003). They must not go down.

- Only touch `/srv/pgms-elnady/app`, the `pgms_elnady_db` database and the `pgms-elnady` systemd service.
- Never edit, restart or run commands inside `/srv/pgms`, `/srv/pgms-babelooq` or `/srv/pgms-saas`.
- Don't touch nginx. This feature needs no nginx change.
- Tests are safe to run in `/srv/pgms-elnady/app`, because `tests/conftest.py` overrides the DB with SQLite (`test_temp.db`). Delete `test_temp.db*` afterwards.
- Run the full suite before starting. You will see 22 failures that already exist (auth tests expecting 401 but getting redirects, and similar). Save that list. When you finish, the failing set must be the same list or a subset of it. A new failure means you broke something.
  ```
  .venv/bin/python -m pytest -q -p no:cacheprovider 2>&1 | grep -E "^FAILED|passed|failed" | sed 's/ - .*//' > /tmp/baseline.txt
  ```
- Files must stay owned by `deploy` (`chown -R deploy:deploy /srv/pgms-elnady/app` after editing as root).
- Commit with author `omar3yad <3yad29112003@gmail.com>`. End every commit message with
  `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Do not push; the user pushes.

---

## 1. What the business wants

The garage has three kinds of car:

| Arabic | code value | who | price |
|---|---|---|---|
| انتظار | `REGULAR` | anyone, normal ticket card | hourly pricing rule (unchanged) |
| مشترك | `SUBSCRIBER` | card linked to an active monthly subscription | 0 at exit (unchanged) |
| عضو نادي | `CLUB` | anyone holding one of the gym/club cards | **0 at entry and exit** |

Rules for club cards:
1. There are 20 physical club cards. They are **bearer cards**: they are not tied to a person, and whoever holds one enters free.
2. **At most 20 club cars may be inside at the same time.** The 21st club entry must be refused with a clear message. The limit is a setting (`CLUB_MAX_ACTIVE`, default 20).
3. The admin manages which cards are club cards: mark a card as club, turn it back into a regular card, see all club cards and their state.
4. The admin gets reports on club usage: entries and exits, cars currently inside, per card, per day, and CSV export.
5. Club sessions must never add money to revenue or to the exit worker's expected cash. They must not be counted as "تذاكر عادية" (regular tickets) either.

---

## 2. Design decisions (do not change these without asking the user)

1. **Card type lives on the card**: new column `parking_cards.card_type` (`REGULAR` | `CLUB`).
2. **Session type is snapshotted on the session**: new column `parking_sessions.session_type` (`REGULAR` | `SUBSCRIBER` | `CLUB`), set when the session opens. Reports filter on `session_type` and never join back to the card, so changing a card's type later does not rewrite history.
3. Both columns are `String(16)`, not DB enums (the project already does this for `plate_capture_status`, so adding a type later needs no enum migration). Add a Python `str` enum for type safety.
4. Keep `is_subscribed` as it is (existing code and templates use it). For subscriber sessions, set both `is_subscribed=True` and `session_type='SUBSCRIBER'`.
5. **A club card can never carry a subscription.**
   - Creating or renewing a subscription with a club card fails.
   - Converting a card to club fails if it has an ACTIVE or PENDING subscription.
6. **A card's type cannot change while it has an open session** (`exit_time IS NULL`).
7. **Limit enforcement must be race-safe.** On PostgreSQL, take `pg_advisory_xact_lock(<constant>)` inside the open-session transaction, then count active club sessions, then insert. On SQLite (tests), skip the lock.
8. **Where the limit is set**: env var `CLUB_MAX_ACTIVE` in `config.py` (default 20, must be ≥ 0). The admin sees it read-only on the club pages, with a note that it changes in `.env` plus a service restart. Don't build a settings table.
9. **Lost club card** (`/ui/operator/lost-card` flow): charge **only** the pricing rule's `lost_card_penalty`, no hourly amount. The session is still `session_type='CLUB'`, `is_lost_card=True`. Mark this as an open question in your final report so the user can confirm.
10. **Exit for club**: amount 0, `is_paid=True`, `pricing_rule_id=None`, and the card goes back to `AVAILABLE` (unlike subscriber cards, which stay `IN_USE`).

---

## 3. Phase 1: Data model and migration

### 3.1 `models/parking_card.py`
```python
class CardType(str, enum.Enum):
    REGULAR = "REGULAR"
    CLUB = "CLUB"

# in ParkingCard:
card_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default="REGULAR", index=True)
```
Export `CardType` in `__all__`.

### 3.2 `models/parking_session.py`
```python
class SessionType(str, enum.Enum):
    REGULAR = "REGULAR"
    SUBSCRIBER = "SUBSCRIBER"
    CLUB = "CLUB"

# in ParkingSession:
session_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default="REGULAR", index=True)
```

### 3.3 Alembic migration
Create `alembic/versions/<newrev>_add_card_and_session_type.py` with `down_revision = 'c9f5e1a82d06'` (the current head; check with `.venv/bin/alembic heads`).
- `upgrade()`:
  - add both columns with `server_default='REGULAR'`, `nullable=False`
  - create indexes `ix_parking_cards_card_type` and `ix_parking_sessions_session_type`
  - backfill: `UPDATE parking_sessions SET session_type='SUBSCRIBER' WHERE is_subscribed = TRUE`
  - add a partial index to make the active-club count fast:
    `CREATE INDEX ix_sessions_active_club ON parking_sessions (session_type) WHERE exit_time IS NULL` (PostgreSQL only; guard with `op.get_bind().dialect.name == 'postgresql'`)
- `downgrade()`: drop the indexes and the columns.

Test the migration against a throwaway SQLite file, never the prod DB:
```
DATABASE_URL=sqlite+aiosqlite:///./mig_check.db .venv/bin/alembic upgrade head && rm mig_check.db
```
(`config.py` reads `.env`, and environment variables override it.)

### 3.4 Schemas
- `schemas/parking_card.py`: add `card_type: str` to `ParkingCardResponse`. Add:
  ```python
  class ParkingCardTypeUpdate(BaseModel):
      card_type: Literal["REGULAR", "CLUB"]
  class ParkingCardBulkTypeUpdate(BaseModel):
      card_codes: list[str] = Field(min_length=1, max_length=500)
      card_type: Literal["REGULAR", "CLUB"]
  ```
- `schemas/admin_reports.py` `ReportFilters`: add `session_type: Literal["REGULAR","SUBSCRIBER","CLUB"] | None = None`.

### 3.5 Config
`config.py` → `CLUB_MAX_ACTIVE: int = 20`, and in the validator: `if self.CLUB_MAX_ACTIVE < 0: raise ValueError(...)`.
Add `CLUB_MAX_ACTIVE=20` to `.env.example`. Do not edit the live `.env`; the default applies.

**Commit:** `feat(club): card_type and session_type columns`

---

## 4. Phase 2: Domain logic (services)

### 4.1 New exceptions (`services/exceptions.py`)
Same style as the existing ones (each takes a `message`):
- `ClubCapacityReachedError`
- `ClubCardNotAllowedError` (subscription on a club card)
- `CardTypeChangeNotAllowedError` (open session, or active/pending subscription)

Translations (`translations/ar.json`), exact text:
- `"errors.club_capacity_reached": "تم الوصول للحد الأقصى لعربيات النادي داخل الجراج. مينفعش دخول بكارت نادي دلوقتي."`
- `"errors.club_card_not_allowed": "ده كارت نادي — مينفعش يتربط باشتراك."`
- `"errors.card_type_change_not_allowed": "مينفعش تغيير نوع الكارت وهو داخل الجراج أو عليه اشتراك."`

Add these to the mapping in `get_error_translation_key()` in `routes/ui_operator.py` (around line 58).

### 4.2 Club helpers: new file `services/club_service.py`
```python
class ClubService:
    def __init__(self, db, settings): ...
    async def count_active(self) -> int          # sessions with session_type='CLUB', exit_time IS NULL, is_deleted = false
    async def lock_for_entry(self) -> None       # PostgreSQL: SELECT pg_advisory_xact_lock(724001); SQLite: no-op
    def limit(self) -> int                       # settings.CLUB_MAX_ACTIVE
    async def status(self) -> dict               # {"active": n, "limit": L, "available": max(L-n,0)}
```
Detect the dialect with `self.db.bind.dialect.name` (for an AsyncSession use `self.db.get_bind().dialect.name`).

### 4.3 `services/session_service.py` → `open_session`
Right after the card is fetched and the LOST/DAMAGED check:
```python
is_club = card.card_type == CardType.CLUB.value
```
- If `is_club`:
  - **skip** the subscription lookup entirely (subscription stays `None`)
  - **skip** the check "`subscription is None and card.status == IN_USE` → CardAlreadyActiveError"? **No, keep it.** A club card with status IN_USE and no open session means a broken state, so treat it the same way.
  - before `session_repo.create(...)`: `await club.lock_for_entry()`, then `if await club.count_active() >= club.limit(): raise ClubCapacityReachedError(...)`
  - set `session.session_type = SessionType.CLUB.value`
- If a subscription was found: set `session.session_type = SessionType.SUBSCRIBER.value` (next to the existing `is_subscribed = True`).
- Otherwise it stays `REGULAR` (server default; set it explicitly anyway).
- Add `"session_type": session.session_type` to the `SESSION_OPENED` audit `after` dict.

Constructor: `SessionService` doesn't have `settings`. Build `ClubService(self.db, get_settings())` inside the method (`from config import get_settings`). Don't change the constructor signature, because many routes build `SessionService` by hand.

The lock must be in the **same transaction** as the insert and the commit. The existing code commits once at the end of the try block, so call the lock and the count inside that try, before `create`.

### 4.4 `close_session`
After the `is_subscribed` branch, add a branch for `session.session_type == 'CLUB'`. Mirror the subscriber branch except:
- set the card status to `CardStatus.AVAILABLE`
- audit `after` includes `"session_type": "CLUB"`, `"amount_charged": 0`
- return `session, None`

### 4.5 `resolve_lost_card`
If `session.session_type == 'CLUB'`: amount = `rule.lost_card_penalty` only (no hourly calculation), and set `is_lost_card=True` and `lost_card_penalty_applied`. Keep the rest of the existing flow (status, exit operator, exit shift, card → LOST or whatever it does now). Read the function first and keep its card-status behaviour.

### 4.6 `admin_override_close_session`
Leave it alone (the admin types the amount). Make sure it doesn't reset `session_type`.

### 4.7 Subscriptions (`services/subscription_service.py`)
In `create_subscription`, `renew_subscription` and `bulk_renew_subscriptions`: after the card is resolved, `if card and card.card_type == 'CLUB': raise ClubCardNotAllowedError(...)` (in bulk renew, append to `errors` and `continue` instead of raising). Find every place that resolves a `ParkingCard` in that file (`grep -n "ParkingCard" services/subscription_service.py`). Also map the new exception to an HTTP 400 in `routes/subscriptions_api.py` and `routes/ui_subscriptions.py` wherever they catch the other subscription errors.

### 4.8 Card type changes: `services/card_service.py`
```python
async def set_card_type(self, card: ParkingCard, card_type: str, actor_id: int) -> ParkingCard
```
- no-op if it's already that type
- raise `CardTypeChangeNotAllowedError` if the card has an open session (`ParkingSessionRepository.get_active_by_card_id`)
- when changing to CLUB: raise if there is any subscription on this card with status ACTIVE or PENDING
- refuse cards with status LOST or DAMAGED? No, allow it; the type is independent of the status
- write audit `CARD_TYPE_CHANGED` with before and after
- commit

**Tests for phase 2** (new file `tests/integration/test_club_cards.py`; reuse the helpers in `tests/integration/test_ui_operator_routes.py` and `tests/integration/test_elnady_pos_entry.py`):
1. club card entry → session_type CLUB, `is_subscribed` False, card IN_USE
2. club card exit → amount 0, `is_paid` True, card AVAILABLE
3. capacity: monkeypatch `get_settings().CLUB_MAX_ACTIVE` (or use a settings override) to 2, enter 2 club cards OK, the 3rd → error message equals the translation above; exit one, and the 3rd now enters OK
4. regular cards still enter fine when the club limit is full
5. subscription creation with a club card → 400 and nothing is created
6. type change blocked while inside; type change blocked with an active subscription
7. lost club card → amount equals `lost_card_penalty` exactly
8. subscriber entry → session_type SUBSCRIBER

**Commit:** `feat(club): club entry/exit, capacity limit, subscription guard`

---

## 5. Phase 3: Operator screens (entry POS + exit PC)

### 5.1 API `routes/ui_operator.py` → `api_operator_scan`
- **Entry branch** (gate 1):
  - The "expired subscription" pre-check must be **skipped for club cards** (`card_obj.card_type == 'CLUB'`).
  - Response: add `"session_type": session.session_type`, `"is_club": session.session_type == "CLUB"`, and for club also `"club": {"active": n, "limit": L}` (from `ClubService.status()` after commit).
- **Exit branch** (gate 2): add `"session_type"` and `"is_club"`. For club, set `"rate_label": "عضو نادي (مجاني)"`, `"rate_per_hour": ""`, `"total_egp": "0"`.
- `/api/recent-sessions`: add `"session_type"` to each row.
- New read-only `GET /ui/operator/api/club-status` → `{"active": n, "limit": L, "available": a}` (any operator).

### 5.2 Entry POS screen (`templates/operator/dashboard.html`, gate 1 section `.pe-wrap`, + `static/js/dashboard.js`)
- Under the scan card, add a small always-visible line: `عربيات النادي جوه: <b id="pe-club-active">n</b> / <b id="pe-club-limit">L</b>`. Fill it from the dashboard route on render (pass `club_status` in the context of `dashboard_page`) and refresh it every time `refreshRecentSessions()` runs (call `/api/club-status`).
- Success result for club: title `دخول عضو نادي`, with a teal badge (`عضو نادي — مجاني`) in the same spot as the purple subscriber box. Add a new hidden block `id="entry-club-pill"` styled like `.pe-sub` but teal (`background:#042f2e;border-color:#14b8a6`).
- The capacity error simply shows through the existing red error box (the server message is the translation).
- Recent table (gate 1): add a "النوع" column with a small label: `انتظار` / `مشترك` / `نادي`. Update both the Jinja loop and the JS row builder in `refreshRecentSessions`, and keep the colspan of the empty row in sync.

**Important CSS gotcha:** inside `.pe-wrap`, the class `hidden` only works because of the rule `.pe-wrap .hidden { display:none !important; }`. Keep that rule. Any new element you hide must use the `hidden` class inside `.pe-wrap`.

The CSS file `static/css/tailwind.min.css` is **prebuilt**. New Tailwind classes that aren't already used somewhere won't exist. Use the `pe-*` custom classes in the template's `<style>` block.

Bump the script version query string `dashboard.js?v=...` whenever you change the JS.

### 5.3 Exit screen (gate 2)
In `showExitCompleted(data)` in `dashboard.js`:
- if `data.is_club`: badge text `عضو نادي — خروج مجاني`, rate label `عضو نادي (مجاني)`, price `0`.
- Recent table (gate 2): add the same "النوع" label column.

### 5.4 Receipt (`print_receipt_page` in `routes/ui_operator.py`)
For `session.session_type == 'CLUB'` and not a lost card: reuse `receipts/thermal.html` with `pricing_rule_label="عضو نادي"`, `payment_method="عضو نادي — مجاني"`, all amounts 0, `total_display=format_egp(0)`. The exit worker may still print it; that's optional.

### 5.5 Legacy pages
`/ui/operator/entry`, `/ui/operator/exit/lookup` and `exit_confirm.html` use the same services, so they get the logic for free. Check `exit_confirm.html`: where it shows `is_subscribed`, also handle `session_type == 'CLUB'` (`عضو نادي — مجاني`). Pass `session_type` into that template's context in `exit_lookup`.

**Tests:** extend `test_club_cards.py`:
- `/api/scan` entry with a club card → JSON has `is_club: true` and `club.active == 1`
- `/api/scan` exit with a club card → `total_egp == "0"` and `is_club: true`
- gate 1 dashboard HTML contains `pe-club-active`
- an expired-subscription card that was later converted to club does **not** get the expired prompt

**Commit:** `feat(club): POS entry and exit screens show club members`

---

## 6. Phase 4: Admin card management

### 6.1 API (`routes/cards.py`, admin only; check how the existing routes require admin and copy that)
- `PATCH /api/v1/cards/{card_code}/type` body `ParkingCardTypeUpdate` → calls `CardService.set_card_type`. 409 with the Arabic message on `CardTypeChangeNotAllowedError`.
- `POST /api/v1/cards/bulk-type` body `ParkingCardBulkTypeUpdate` → applies per card and returns `{"updated": [...], "errors": [{"card_code":..., "error":...}]}`. One bad card must not stop the others.
- `GET /api/v1/cards/` gets an optional `card_type` query filter.

### 6.2 Repo (`repositories/card_repo.py`)
- `get_all(..., card_type: str | None = None)` filter.
- `get_counts()` adds `"club"` (count of club cards) and `"club_in_use"`.
- **Fix an existing bug while you're here:** `routes/ui_admin.py` `admin_cards_page` does `CardStatus(status.upper())`, but the enum values are lowercase (`"available"`), so the status filter never works. Use `CardStatus(status.lower())`.

### 6.3 Page `templates/admin/cards.html` + `admin_cards_page`
- New query param `card_type` (`""` | `REGULAR` | `CLUB`), and filter tabs: `الكل` / `كروت انتظار` / `كروت النادي (n)`.
- A "النوع" column with a badge (`نادي` teal / `عادي` gray) and a per-row button: `تحويل لكارت نادي` or `تحويل لكارت عادي`. Use `confirm()`, then PATCH, then reload; show the server error with `alert()` on failure.
- Bulk box: a textarea "أكواد الكروت (كل كود في سطر)" + select type + button `تطبيق`. It POSTs to `/bulk-type` and shows the per-card errors in a list.
- When creating cards (range/bulk/single), an optional checkbox `كروت نادي` sets `card_type=CLUB` on the new cards. Add an optional `card_type` field to the three create schemas and the repo `create`/`bulk_create`.
- Show at the top: `حد عربيات النادي جوه الجراج: L (يتغير من إعدادات السيرفر)`.

**Tests:** type change via API (OK / 409), bulk-type partial success, the cards page filters by `card_type=CLUB`.

**Commit:** `feat(club): admin manages club cards`

---

## 7. Phase 5: Reports

All "money" numbers must stay exactly the same as before for REGULAR and SUBSCRIBER. Club only adds **counts and durations**.

### 7.1 Fix "regular tickets" so it excludes club
`repositories/report_repo.py` `get_revenue_by_service_type`, ticket clauses: replace
`"(is_subscribed = FALSE OR is_subscribed IS NULL)"` with
`"session_type = 'REGULAR'"`.
The migration backfill makes these the same for old rows (old rows can't be CLUB).
Add a 4th entry to the returned list:
```python
{"service_type": "club", "label": "أعضاء النادي (مجاني)", "session_count": c_cnt, "total_piastres": 0, "percentage": 0.0}
```
where `c_cnt` counts `session_type='CLUB' AND status='COMPLETED' AND is_lost_card = FALSE`, with the same date and operator filters as tickets. Lost club cards are already counted under lost cards (they paid a penalty).
Then check every consumer of `get_revenue_by_service_type` (`grep -rn "service_type" routes templates utils services`) and make sure the template and the CSV export render the 4th row without breaking (`templates/admin/reports/revenue.html`, `utils/csv_export.py`).

Grep every other SQL in `report_repo.py` that counts "tickets" or sessions with `is_subscribed`, and decide case by case. Rule: revenue sums don't need changing (club = 0), but anything **labelled** as tickets/regular must exclude CLUB.

### 7.2 Session list filter and type column
- `_build_session_filter_conditions`: `if filters.session_type: conditions.append(ParkingSession.session_type == filters.session_type)`
- `routes/admin_api.py` `get_report_filters` and `routes/ui_admin.py` `admin_sessions_page`: accept the `session_type` query param (empty string → None; this file already has `_empty_to_none`).
- `templates/admin/sessions.html`: a filter select `النوع: الكل / انتظار / مشترك / عضو نادي`, and a "النوع" column with a badge. Keep the empty-row `colspan` in sync (it's 12 now, so it becomes 13).
- `templates/admin/session_detail.html`: show the type badge in the header.
- `utils/csv_export.py` `generate_sessions_csv`: add the column `"النوع"` with Arabic labels. Check that the sessions CSV routes pass the filters through.

### 7.3 New page: Club report
Route `GET /ui/admin/reports/club` in `routes/ui_admin.py` (admin only, same pattern as `admin_revenue_report_page`), template `templates/admin/reports/club.html` extending `admin/base_admin.html`. Add a nav link in `templates/admin/base_admin.html` right after the revenue report link: `تقرير أعضاء النادي`.

Inputs: `start_date`, `end_date` (default = today in Cairo; there are helpers like `cairo_date_to_utc_start/end` in the repo, so use them).

Repository methods (new file `repositories/club_report_repo.py`, SQLAlchemy core or ORM, **must work on SQLite and PostgreSQL**, no `TO_CHAR`; group by day in Python if that's easier):
1. `kpis(start, end)` → entries in range (by `entry_time`), exits in range (by `exit_time`), average duration minutes of completed club sessions exited in range, lost club cards in range.
2. `currently_inside()` → list of open club sessions: card_code, plate_number, entry_time, entry operator name, minutes so far. Order by the oldest entry first.
3. `per_day(start, end)` → rows `{day (Cairo date), entries, exits, total_minutes}`.
4. `per_card(start, end)` → rows `{card_code, visits, total_minutes, last_entry}` for every club card (including cards with 0 visits: left join from `parking_cards where card_type='CLUB'`).

Page layout (dark admin style, copy the card styles from `templates/admin/reports/revenue.html`):
- KPI tiles: `داخل الجراج الآن: n / L`, `دخول`, `خروج`, `متوسط مدة الوقوف`, `كروت نادي مفقودة`
- Table: `عربيات النادي داخل الجراج الآن`
- Table: `حسب اليوم`
- Table: `حسب الكارت`
- Buttons: `تصدير CSV` for each of per-day and per-card. Add `GET /api/v1/admin/reports/club/export/csv?type=per_day|per_card&start_date&end_date` in `routes/admin_api.py` using new generators in `utils/csv_export.py` (copy the BOM and `_row_to_str` pattern there).

### 7.4 Admin dashboard
`templates/admin/dashboard.html` + `admin_dashboard` route: add a tile `عربيات النادي جوه: n / L` (teal). If the live stats come from `/api/v1/admin/stats/live`, add `club_active` and `club_limit` to `LiveStatsResponse` (`schemas/admin_reports.py`) and `ReportService.get_live_stats`, and update `static/js/admin_dashboard.js` if it renders those tiles.

### 7.5 Shifts
- `services/shift_summary.py` `ShiftSummary`: add `club_sessions: int = 0` (give it a default so nothing else breaks; it's a frozen dataclass, so put the field last).
- `ShiftService._compute_summary`: `club_sessions = sum(1 for s in exited_sessions if s.session_type == 'CLUB')`. Money is unchanged.
- Entry shift end stats (`routes/ui_operator.py` `end_shift_page`, the gate 1 `entry_stats`): add `club_count` (sessions in the shift with `session_type='CLUB'`). Show it in `templates/operator/shift_end.html` next to `subs_count`, as `أعضاء نادي`.
- `templates/admin/shift_detail.html`: show `أعضاء النادي: n` next to the completed/lost counts.

**Tests:**
- `get_revenue_by_service_type` returns 4 rows, the ticket count excludes club, and the totals are unchanged for a mixed fixture (2 regular paid, 1 subscriber, 2 club)
- the sessions page `?session_type=CLUB` only lists club sessions
- `/ui/admin/reports/club` renders 200 with a club session inside, and the per-card table lists a club card with 0 visits
- the CSV export returns `text/csv` and contains the card code
- the shift summary `club_sessions` count is correct, and `computed_total_piastres` is unchanged

**Commit:** `feat(club): club reports, filters and dashboard tile`

---

## 8. Phase 6: Verify, then hand over

1. Run the full test suite and compare it with `/tmp/baseline.txt`. There must be no new failures.
2. `.venv/bin/python -c "import main"` must succeed.
3. Delete `test_temp.db*` and any `mig_check.db`.
4. `chown -R deploy:deploy /srv/pgms-elnady/app`.
5. **Deploying is for the user to approve.** Ask before you do it. When approved:
   ```
   cd /srv/pgms-elnady/app
   sudo -u deploy .venv/bin/alembic upgrade head
   systemctl restart pgms-elnady
   systemctl is-active pgms-elnady
   curl -s -o /dev/null -w "%{http_code}\n" https://elnady.garage4u.io/ui/login   # expect 200
   for s in pgms pgms-babelooq pgms-saas; do systemctl is-active $s; done           # all active, untouched
   ```
   Run `alembic upgrade head` only from `/srv/pgms-elnady/app`. Its `.env` points at `pgms_elnady_db`.
6. Final report to the user, in Egyptian Arabic, short. Include: what changed per screen; the tests you added and the before/after failure counts; the open question about lost club cards (decision 9); and how to change the limit (`CLUB_MAX_ACTIVE` in `.env` + `systemctl restart pgms-elnady`).

---

## 9. Checklist of every file you are expected to touch

- `models/parking_card.py`, `models/parking_session.py`
- `alembic/versions/<new>_add_card_and_session_type.py`
- `config.py`, `.env.example`
- `schemas/parking_card.py`, `schemas/admin_reports.py`
- `services/exceptions.py`, `services/club_service.py` (new), `services/session_service.py`, `services/subscription_service.py`, `services/card_service.py`, `services/shift_service.py`, `services/shift_summary.py`, `services/report_service.py`
- `repositories/card_repo.py`, `repositories/report_repo.py`, `repositories/club_report_repo.py` (new)
- `routes/ui_operator.py`, `routes/cards.py`, `routes/ui_admin.py`, `routes/admin_api.py`, `routes/subscriptions_api.py`, `routes/ui_subscriptions.py`
- `translations/ar.json`
- `utils/csv_export.py`
- `templates/operator/dashboard.html`, `templates/operator/exit_confirm.html`, `templates/operator/shift_end.html`
- `templates/admin/cards.html`, `templates/admin/sessions.html`, `templates/admin/session_detail.html`, `templates/admin/dashboard.html`, `templates/admin/shift_detail.html`, `templates/admin/base_admin.html`, `templates/admin/reports/revenue.html`, `templates/admin/reports/club.html` (new)
- `static/js/dashboard.js`, possibly `static/js/admin_dashboard.js`
- `tests/integration/test_club_cards.py` (new)

If you find you need to change something outside this list, stop and explain why in your report before doing it.

## 10. Known traps in this codebase

- `close_session` starts with `await self.db.rollback()` to see fresh data. Don't rely on objects loaded before it.
- `/api/scan` (exit) reads ORM attributes into plain variables before and after commit, to avoid detached-instance errors. Keep doing that for `session_type`.
- Prices are stored in **piastres** (1 EGP = 100). `format_egp` expects piastres.
- Times are stored as naive **UTC**. Display through the Jinja filters (`format_datetime`, `format_cairo_12h`). Group "per day" by **Cairo** date, not the UTC date.
- `report_repo.py` mixes raw SQL `text()` with an explicit `is_sqlite` branch. New raw SQL must work on both, or use the ORM.
- Gunicorn runs 2 workers, so nothing in-memory (counters, caches) is shared. The club count must always come from the DB.

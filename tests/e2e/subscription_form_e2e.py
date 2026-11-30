"""Browser end-to-end test of the new subscriber page against the isolated test server."""
import json
import sys
import urllib.request
from playwright.sync_api import sync_playwright, expect

BASE = "http://127.0.0.1:8097"
SHOTS = sys.argv[1]
TODAY = sys.argv[2]          # Cairo date from the server, YYYY-MM-DD
NEXT_MONTH_END = sys.argv[3]  # expected default end when few days are left
results = []


def ok(name, cond, extra=""):
    results.append((name, bool(cond), extra))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="ar-EG")
    page = ctx.new_page()
    errors = []
    # A 409 from the deliberate race test is logged by the browser as a failed resource; that's expected.
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "409" not in m.text else None)
    page.on("pageerror", lambda e: errors.append(str(e)))

    # login
    page.goto(BASE + "/ui/login")
    page.fill("#username", "admin"); page.fill("#password", "pass12345")
    page.click("button[type=submit]")
    page.wait_for_url("**/ui/admin/**")

    # ---------------------------------------------------------- new subscriber page
    page.goto(BASE + "/ui/admin/subscribers/new")
    ok("page loads with 4 sections", page.locator(".sf-sec").count() == 4)
    ok("submit disabled at start", page.locator("#sf-submit").is_disabled())
    ok("default plan العادي checked", page.locator('input[name=plan][data-label="العادي"]').is_checked())
    ok("amount prefilled from plan (1500)", page.input_value("#f-amount") in ("1500", "1500.00"), page.input_value("#f-amount"))
    ok("start date = server Cairo today", page.input_value("#f-start") == TODAY, page.input_value("#f-start"))
    ok("few days left -> default end of next month", page.input_value("#f-end") == NEXT_MONTH_END, page.input_value("#f-end"))
    ok("month-end hint shown", "آخر الشهر" in page.inner_text("#m-period-hint"))
    left = sys.argv[4]
    hint = page.inner_text("#m-period-hint")
    ok("hint wording for days left", ("يوم واحد" in hint) if left == "1" else (left in hint or "يومين" in hint), hint)
    page.screenshot(path=f"{SHOTS}/1_empty.png", full_page=True)

    # duplicate plate
    page.fill("#f-name", "كريم حسن")
    page.fill("#f-plate", "عمر ٣٢١")
    page.wait_for_function("document.getElementById('m-plate').textContent.includes('مسجلة')", timeout=4000)
    ok("duplicate plate warning with link", page.locator("#m-plate a").get_attribute("href") == "/ui/admin/subscribers/1")
    ok("submit disabled on duplicate plate", page.locator("#sf-submit").is_disabled())
    page.fill("#f-plate", "ك ر م 777")
    page.wait_for_function("document.getElementById('m-plate').textContent.includes('مش مسجلة')", timeout=4000)
    ok("new plate accepted", True)

    # bad phone
    page.fill("#f-phone", "abc")
    ok("bad phone flagged", "مش صحيح" in page.inner_text("#m-phone"))
    page.fill("#f-phone", "01012345678")
    ok("good phone clears error", page.inner_text("#m-phone").strip() == "")

    # cards
    page.fill("#f-card", "LOST1")
    page.wait_for_function("document.getElementById('m-card').textContent.includes('مفقود')", timeout=4000)
    ok("lost card rejected", True)
    page.fill("#f-card", "9999")
    page.wait_for_function("document.getElementById('m-card').textContent.includes('مش متسجل')", timeout=4000)
    ok("unknown card rejected with cards link", page.locator("#m-card a").get_attribute("href") == "/ui/admin/cards")
    page.fill("#f-card", "")
    page.type("#f-card", "3100")
    page.keyboard.press("Enter")   # scanner Enter must not submit
    page.wait_for_function("document.getElementById('m-card').textContent.includes('متاح')", timeout=4000)
    ok("scanner Enter did not navigate", "/subscribers/new" in page.url)
    ok("available card accepted", page.locator("#f-card").evaluate("e => e.classList.contains('is-ok')"))

    # plans & amount
    page.locator('input[name=plan][data-label="اشتراك داخلي"]').check(force=True)
    ok("plan change updates amount (2000)", page.input_value("#f-amount") in ("2000", "2000.00"), page.input_value("#f-amount"))
    page.locator('input[name=plan][value=""]').check(force=True)
    ok("custom price clears amount", page.input_value("#f-amount") == "")
    ok("submit disabled without amount", page.locator("#sf-submit").is_disabled())
    page.fill("#f-amount", "1750")
    page.locator('input[name=plan][data-label="العادي"]').check(force=True)
    ok("typed amount kept after plan change", page.input_value("#f-amount") == "1750")
    ok("price mismatch warning", "مختلف" in page.inner_text("#m-amount"))
    page.fill("#f-amount", "1500")
    ok("matching price clears warning", page.inner_text("#m-amount").strip() == "")

    # periods
    page.locator('input[name=period][value=a]').check(force=True)
    ok("option A ends this month", page.input_value("#f-end").startswith(TODAY[:7]))
    page.locator('input[name=period][value=custom]').check(force=True)
    ok("custom shows date inputs", page.locator("#box-dates").is_visible())
    page.fill("#f-end", "2020-01-01")
    page.dispatch_event("#f-end", "change")
    ok("end before start blocked", page.locator("#sf-submit").is_disabled() and "بعد البداية" in page.inner_text("#m-period"))
    page.locator('input[name=period][value=b]').check(force=True)
    ok("back to option B hides dates", not page.locator("#box-dates").is_visible())

    # notes toggles
    page.click("text=+ ملاحظات عن العميل"); page.fill("#f-notes", "عميل VIP")
    page.fill("#f-company", "شركة النيل")

    # summary
    ok("summary name", page.inner_text("#s-name") == "كريم حسن")
    ok("summary card", page.inner_text("#s-card") == "3100")
    ok("summary amount", "1,500" in page.inner_text("#s-amount"), page.inner_text("#s-amount"))
    ok("all checks green", page.locator("#sf-todo li:not(.ok)").count() == 0,
       page.inner_text("#sf-todo"))
    ok("submit enabled", page.locator("#sf-submit").is_enabled())
    page.screenshot(path=f"{SHOTS}/2_filled.png", full_page=True)

    page.click("#sf-submit")
    page.wait_for_url("**/ui/admin/subscribers/*?created=1", timeout=8000)
    ok("redirect to subscriber with success banner", "تم تسجيل الاشتراك وتفعيل الكارت بنجاح" in page.content())
    ok("detail shows card 3100", "3100" in page.content())
    ok("detail shows company", "شركة النيل" in page.content())
    page.screenshot(path=f"{SHOTS}/3_created.png", full_page=False)

    # ---------------------------------------------------------- race: card taken between check and submit
    page.goto(BASE + "/ui/admin/subscribers/new")
    page.fill("#f-name", "سباق"); page.fill("#f-plate", "س ب ق 1")
    page.fill("#f-card", "3101")
    page.wait_for_function("document.getElementById('m-card').textContent.includes('متاح')", timeout=4000)
    page.wait_for_function("document.getElementById('m-plate').textContent.includes('مش مسجلة')", timeout=4000)
    # someone else takes 3101 now (through the API, same session)
    status = page.evaluate("""async () => (await fetch('/api/v1/subscriptions/onboard', {method:'POST',
        headers:{'Content-Type':'application/json'}, body: JSON.stringify({full_name:'تاني', plate_number:'ت ن 2',
        card_code:'3101', plan_id:1, start_date:'%s', end_date:'%s', amount_paid_egp:1500})})).status""" % (TODAY, NEXT_MONTH_END))
    ok("other user took the card", status == 201, status)
    page.click("#sf-submit")
    page.wait_for_function("!document.getElementById('sf-error').classList.contains('sf-hidden')", timeout=5000)
    ok("server rejection shown in Arabic", "3101" in page.inner_text("#sf-error"), page.inner_text("#sf-error"))
    ok("card field marked bad after rejection", page.locator("#f-card").evaluate("e => e.classList.contains('is-bad')"))
    ok("stayed on page (nothing saved)", "/subscribers/new" in page.url)
    cnt = page.evaluate("async () => (await (await fetch('/api/v1/subscriptions/lookup/plate?plate=' + encodeURIComponent('س ب ق 1'))).json()).exists")
    ok("no orphan subscriber after failed submit", cnt is False)

    # save-only
    page.click("#sf-save-only")
    page.wait_for_url("**/ui/admin/subscribers/*?created=0", timeout=8000)
    ok("save-only creates subscriber without subscription", "تم حفظ العميل" in page.content())

    # ---------------------------------------------------------- existing subscriber (expired)
    page.goto(BASE + "/ui/admin/subscribers/1/subscribe")
    ok("existing mode title", "اشتراك جديد لـ عمر أيمن" in page.content())
    page.wait_for_function("document.getElementById('m-card').textContent.includes('متاح')", timeout=4000)
    ok("previous card prefilled and available", page.input_value("#f-card") == "3200")
    ok("existing: submit enabled", page.locator("#sf-submit").is_enabled(), page.inner_text("#sf-todo"))
    page.screenshot(path=f"{SHOTS}/4_existing.png", full_page=True)
    page.click("#sf-submit")
    page.wait_for_url("**/ui/admin/subscribers/1?created=1", timeout=8000)
    ok("existing subscription created", "تم تسجيل الاشتراك" in page.content())
    page.goto(BASE + "/ui/admin/subscribers/1/subscribe")
    ok("running subscription redirects to renew", "/renew" in page.url)

    # ---------------------------------------------------------- mobile layout
    m = browser.new_context(viewport={"width": 390, "height": 844}, storage_state=ctx.storage_state())
    mp = m.new_page()
    mp.on("pageerror", lambda e: errors.append(str(e)))
    mp.goto(BASE + "/ui/admin/subscribers/new")
    overflow = mp.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    ok("mobile: no horizontal overflow", overflow <= 1, overflow)
    ok("mobile: fixed confirm bar visible", mp.locator(".sf-mbar").is_visible())
    ok("mobile: bar button disabled when empty", mp.locator("#sf-submit-m").is_disabled())
    mp.fill("#f-name", "موبايل"); mp.fill("#f-plate", "م و ب 9")
    mp.fill("#f-card", "3102")
    mp.wait_for_function("document.getElementById('m-card').textContent.includes('متاح')", timeout=4000)
    mp.wait_for_function("document.getElementById('m-plate').textContent.includes('مش مسجلة')", timeout=4000)
    ok("mobile: bar shows amount", "1,500" in mp.inner_text("#s-amount-m"), mp.inner_text("#s-amount-m"))
    mp.screenshot(path=f"{SHOTS}/5_mobile.png", full_page=False)
    mp.click("#sf-submit-m")
    mp.wait_for_url("**/ui/admin/subscribers/*?created=1", timeout=8000)
    ok("mobile: bar submit creates subscription", "تم تسجيل الاشتراك" in mp.content())

    ok("no JS errors in console", not errors, "; ".join(errors[:3]))
    browser.close()

failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)

"""Browser end-to-end test of the renewal page (run against a throwaway app on
the seed from seed_e2e_db.py). Usage: renewal_form_e2e.py SHOTS_DIR TODAY(YYYY-MM-DD)"""
import calendar
import sys
from datetime import date, timedelta
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8097"
SHOTS = sys.argv[1]
TODAY = date.fromisoformat(sys.argv[2])
results = []


def ok(name, cond, extra=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))


def eom(d, plus=0):
    y, m = d.year + (d.month - 1 + plus) // 12, (d.month - 1 + plus) % 12 + 1
    return date(y, m, calendar.monthrange(y, m)[1])


def sid(page, name):
    """subscriber id from the subscribers list"""
    return page.evaluate("""async (n) => {
        const r = await fetch('/api/v1/subscriptions/subscribers?search=' + encodeURIComponent(n));
        const j = await r.json(); return j.items ? j.items[0].id : (j.data ? j.data[0].id : null); }""", name)


with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = ctx.new_page()
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "409" not in m.text and "404" not in m.text else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE + "/ui/login")
    page.fill("#username", "admin"); page.fill("#password", "pass12345")
    page.click("button[type=submit]"); page.wait_for_url("**/ui/admin/**")

    ids = {n: sid(page, n) for n in ("سامي فؤاد", "منى سعيد", "شركة النور")}
    ok("found seeded subscribers", all(ids.values()), ids)

    # ------------------------------------------------ 1. active, 5 days left
    sami_end = TODAY + timedelta(days=5)
    start = sami_end + timedelta(days=1)
    page.goto(f"{BASE}/ui/admin/subscribers/{ids['سامي فؤاد']}/renew")
    ok("renew title", "تجديد اشتراك سامي فؤاد" in page.content())
    ok("status chip: 5 days left", "متبقٍ 5 يوم" in page.content())
    ok("same card shown", page.locator("#box-samecard").is_visible() and "3300" in page.inner_text("#box-samecard"))
    ok("card input hidden by default", not page.locator("#box-newcard").is_visible())
    ok("start = day after current end", page.input_value("#f-start") == start.isoformat(), page.input_value("#f-start"))
    exp_end = eom(start, 0) if (eom(start) - start).days + 1 > 7 else eom(start, 1)
    ok("end = end of that month (or next if few days)", page.input_value("#f-end") == exp_end.isoformat(), page.input_value("#f-end"))
    ok("period text uses the real start date", ("من " + str(start.day)) in page.inner_text("#period-tiles"))
    ok("amount = plan price", page.input_value("#f-amount") in ("1500", "1500.00"))
    ok("submit enabled with same card", page.locator("#sf-submit").is_enabled(), page.inner_text("#sf-todo"))
    ok("todo says same card", "نفس الكارت" in page.inner_text("#sf-todo"))
    page.screenshot(path=f"{SHOTS}/r1_active.png", full_page=True)

    # change card -> taken card -> back to same card
    page.click("#btn-change-card")
    ok("change card opens input", page.locator("#box-newcard").is_visible() and page.locator("#sf-submit").is_disabled())
    page.fill("#f-card", "3301")
    page.wait_for_function("document.getElementById('m-card').textContent.includes('هاني')", timeout=4000)
    ok("taken card names holder", True)
    page.click("#btn-same-card")
    ok("back to same card re-enables submit", page.locator("#sf-submit").is_enabled())

    # custom period starting before the allowed start (and not today) is refused
    page.locator('input[name=period][value=custom]').check(force=True)
    page.fill("#f-start", (TODAY + timedelta(days=2)).isoformat()); page.dispatch_event("#f-start", "change")
    ok("overlapping start blocked client-side", page.locator("#sf-submit").is_disabled() and "التجديد يبدأ" in page.inner_text("#m-period"))
    page.locator('input[name=period][value=a]').check(force=True)

    page.click("#sf-submit")
    page.wait_for_url("**?created=renewed", timeout=8000)
    ok("renewed -> success banner", "تم تجديد الاشتراك بنجاح" in page.content())

    page.goto(f"{BASE}/ui/admin/subscribers/{ids['سامي فؤاد']}/renew")
    ok("second renewal continues after the paid period", "مدفوع مقدماً" in page.content()
       and page.input_value("#f-start") == (exp_end + timedelta(days=1)).isoformat(), page.input_value("#f-start"))

    # ------------------------------------------------ 2. expired, old card now with someone else
    page.goto(f"{BASE}/ui/admin/subscribers/{ids['منى سعيد']}/renew")
    ok("card problem explained", "هاني رأفت" in page.content())
    ok("new-card input open and same-card hidden", page.locator("#box-newcard").is_visible() and not page.locator("#box-samecard").is_visible())
    ok("start = today for expired", page.input_value("#f-start") == TODAY.isoformat())
    ok("submit disabled until a card is chosen", page.locator("#sf-submit").is_disabled())
    page.fill("#f-card", "3105")
    page.wait_for_function("document.getElementById('m-card').textContent.includes('متاح')", timeout=4000)
    # someone else grabs 3105 before we submit
    st = page.evaluate("""async (t) => (await fetch('/api/v1/subscriptions/onboard', {method:'POST',
        headers:{'Content-Type':'application/json'}, body: JSON.stringify({full_name:'خطف', plate_number:'خ ط 1',
        card_code:'3105', plan_id:1, start_date:t, end_date:t, amount_paid_egp:1})})).status""", TODAY.isoformat())
    ok("card taken meanwhile", st == 201, st)
    page.click("#sf-submit")
    page.wait_for_function("!document.getElementById('sf-error').classList.contains('sf-hidden')", timeout=5000)
    ok("server rejection shown, nothing saved", "خطف" in page.inner_text("#sf-error") and "/renew" in page.url,
       page.inner_text("#sf-error"))
    page.fill("#f-card", "3106")
    page.wait_for_function("document.getElementById('m-card').textContent.includes('متاح')", timeout=4000)
    ok("old error cleared after changing the card", not page.locator("#sf-error").is_visible())
    page.screenshot(path=f"{SHOTS}/r2_card_problem.png", full_page=True)
    page.click("#sf-submit")
    page.wait_for_url("**?created=renewed", timeout=8000)
    ok("renewed with a new card", "3106" in page.content())

    # ------------------------------------------------ 3. custom price
    page.goto(f"{BASE}/ui/admin/subscribers/{ids['شركة النور']}/renew")
    page.locator('input[name=plan][value=""]').check(force=True)
    ok("custom price clears amount", page.input_value("#f-amount") == "")
    page.fill("#f-amount", "900")
    page.click("#sf-submit")
    page.wait_for_url("**?created=renewed", timeout=8000)
    ok("custom-price renewal saved", "900" in page.content())

    # ------------------------------------------------ 4. mobile
    m = browser.new_context(viewport={"width": 390, "height": 844}, storage_state=ctx.storage_state())
    mp = m.new_page()
    mp.on("pageerror", lambda e: errors.append(str(e)))
    mp.goto(f"{BASE}/ui/admin/subscribers/{ids['سامي فؤاد']}/renew")
    ok("mobile: no horizontal overflow",
       mp.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1)
    ok("mobile: bar says تأكيد التجديد", "تأكيد التجديد" in mp.inner_text("#sf-submit-m"))
    mp.screenshot(path=f"{SHOTS}/r3_mobile.png", full_page=False)

    ok("no JS errors", not errors, "; ".join(errors[:3]))
    browser.close()

failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)

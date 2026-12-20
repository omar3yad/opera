/* New subscriber / new subscription page (templates/admin/subscription_form.html). */
(function () {
  "use strict";

  var root = document.getElementById("sf");
  if (!root) return;
  var MODE = root.getAttribute("data-mode");            // "new" | "existing" | "renew" | "edit"
  var SUBSCRIBER_ID = root.getAttribute("data-subscriber-id");
  var TODAY = parseISO(root.getAttribute("data-today")); // Cairo date from the server
  var PREFILL_AMOUNT = root.getAttribute("data-prefill-amount");
  var SUBSCRIPTION_ID = root.getAttribute("data-subscription-id");
  // First day of the new period: today, or the day after a still-running subscription ends.
  var BASE_START = parseISO(root.getAttribute("data-renew-start")) || TODAY;
  var OLD_END = parseISO(root.getAttribute("data-old-end"));  // renew: last day of the renewed period
  var CURRENT_CARD = root.getAttribute("data-current-card") || "";
  var CARD_PROBLEM = root.getAttribute("data-card-problem") === "1";
  var SETTLED = root.getAttribute("data-settled") === "1";  // edit: the money is locked
  var MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"];

  function $(id) { return document.getElementById(id); }
  function val(id) { var el = $(id); return el ? el.value.trim() : ""; }

  // ------------------------------------------------------------ dates (UTC math, no TZ drift)
  function parseISO(s) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || "");
    if (!m) return null;
    var d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
    return (d.getUTCMonth() === +m[2] - 1) ? d : null;
  }
  function iso(d) {
    function p(n) { return n < 10 ? "0" + n : "" + n; }
    return d.getUTCFullYear() + "-" + p(d.getUTCMonth() + 1) + "-" + p(d.getUTCDate());
  }
  function endOfMonth(d, plusMonths) {
    return new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + (plusMonths || 0) + 1, 0));
  }
  function daysBetween(a, b) { return Math.round((b - a) / 86400000) + 1; }
  function human(d) { return d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + d.getUTCFullYear(); }
  function shortHuman(d) { return d.getUTCDate() + " " + MONTHS[d.getUTCMonth()]; }
  function money(n) {
    if (isNaN(n)) return "—";
    var s = (Math.round(n * 100) / 100).toLocaleString("en-US", { maximumFractionDigits: 2 });
    return s + " ج.م";
  }

  // ------------------------------------------------------------ state
  var state = {
    plate: { ok: MODE !== "new", dup: null },
    // Renewal keeps the current card unless it was changed (or can't be used).
    card: ((MODE === "renew" || MODE === "edit") && CURRENT_CARD && !CARD_PROBLEM)
      ? { ok: true, code: CURRENT_CARD, checking: false, same: true }
      : { ok: false, code: "", checking: false },
    amountTouched: false,
    submitting: false
  };

  function setMsg(id, cls, text, link) {
    var el = $(id);
    if (!el) return;
    el.className = "sf-msg " + (cls || "");
    el.textContent = text || "";
    if (link) {
      var a = document.createElement("a");
      a.href = link.href;
      a.textContent = link.text;
      a.target = "_blank";
      el.appendChild(document.createTextNode(" "));
      el.appendChild(a);
    }
  }
  function mark(el, ok) {
    if (!el) return;
    el.classList.remove("is-ok", "is-bad");
    if (ok === true) el.classList.add("is-ok");
    if (ok === false) el.classList.add("is-bad");
  }

  function getJSON(url) {
    return fetch(url, { headers: { "Accept": "application/json" }, credentials: "same-origin" }).then(function (r) {
      if (r.status === 401 || r.status === 403) { window.location.href = "/ui/login?next=" + encodeURIComponent(location.pathname); throw new Error("auth"); }
      return r.json();
    });
  }
  function debounce(fn, ms) {
    var t = null;
    return function () { var args = arguments; clearTimeout(t); t = setTimeout(function () { fn.apply(null, args); }, ms); };
  }

  // ------------------------------------------------------------ months & period
  // No packages: the admin types the price and the number of months; the
  // subscription ends on the last day of the month (start month + months - 1).
  var MAX_MONTHS = 12;
  var endManual = false;

  function months() {
    var n = parseInt($("f-months").value, 10);
    return (isNaN(n) || n < 1) ? 0 : Math.min(n, MAX_MONTHS);
  }
  function monthsText(n) {
    return n === 1 ? "شهر واحد" : n === 2 ? "شهران" : n <= 10 ? n + " شهور" : n + " شهراً";
  }
  function daysText(n) {
    return n === 1 ? "يوم واحد" : n === 2 ? "يومان" : n <= 10 ? n + " أيام" : n + " يوماً";
  }

  // Same rule as period_months() in utils/subscription_price.py.
  function periodMonths(s, e) {
    var n = iso(e) === iso(endOfMonth(e))
      ? (e.getUTCFullYear() - s.getUTCFullYear()) * 12 + e.getUTCMonth() - s.getUTCMonth() + 1
      : Math.round(daysBetween(s, e) / 30);
    return Math.max(1, Math.min(MAX_MONTHS, n));
  }
  // Both dates typed by hand: the number of months (and so the total) follows them.
  function onDates() {
    var s = parseISO($("f-start").value), e = parseISO($("f-end").value);
    if (endManual && s && e && e >= s) $("f-months").value = periodMonths(s, e);
    updateEnd();
  }
  // What is paid: the monthly price times the months. The edit page has the total itself.
  function total() {
    var v = $("f-amount").value === "" ? NaN : parseFloat($("f-amount").value);
    return MODE === "edit" ? v : Math.round(v * months() * 100) / 100;
  }

  function autoEnd() {
    var s = parseISO($("f-start").value), n = months();
    return (s && n) ? endOfMonth(s, n - 1) : null;
  }

  function updateEnd() {
    if (!endManual) {
      var e = autoEnd();
      $("f-end").value = e ? iso(e) : "";
    }
    $("box-end-auto").classList.toggle("sf-hidden", endManual);
    $("box-end-manual").classList.toggle("sf-hidden", !endManual);
    $("end-auto").classList.toggle("sf-hidden", endManual);
    var per = period();
    $("end-text").textContent = per.ok ? human(per.end) : "—";
    $("end-days").textContent = per.ok ? "(" + daysText(per.days) + ")" : "";
    $("btn-months-down").disabled = months() <= 1;
    $("btn-months-up").disabled = months() >= MAX_MONTHS;
    // A one-month subscription that starts near the end of the month is only a few days.
    var hint = $("m-period-hint");
    hint.innerHTML = "";
    if (per.ok && !endManual && per.days <= 7) {
      hint.className = "sf-msg warn";
      hint.appendChild(document.createTextNode("مدة الاشتراك " + daysText(per.days) + " فقط حتى نهاية الشهر."));
      if (months() < MAX_MONTHS) {
        var add = document.createElement("button");
        add.type = "button"; add.className = "sf-more"; add.textContent = "أضف شهراً";
        add.addEventListener("click", function () { setMonths(months() + 1); });
        hint.appendChild(add);
      }
    }
    if (per.ok && per.end < TODAY) {
      hint.className = "sf-msg warn";
      hint.textContent = "هذه فترة سابقة انتهت في " + human(per.end) + ".";
    }
    refresh();
  }

  // Edit page: a new length replaces the saved end date and the total (month price x months).
  var monthPrice = parseFloat(root.getAttribute("data-month-price"));
  function editMonths() {
    if (MODE !== "edit") return;
    endManual = false;
    if (!SETTLED && months() && !isNaN(monthPrice)) $("f-amount").value = Math.round(monthPrice * months() * 100) / 100;
  }

  function setMonths(n) {
    var before = months();
    $("f-months").value = Math.max(1, Math.min(MAX_MONTHS, n));
    if (months() !== before) editMonths();
    updateEnd();
  }

  function period() {
    var s = parseISO($("f-start").value), e = parseISO($("f-end").value);
    if (!months()) return { ok: false, msg: "اكتب عدد الشهور (من 1 إلى " + MAX_MONTHS + ")" };
    if (!s) return { ok: false, msg: "حدد تاريخ البداية" };
    if (!e) return { ok: false, msg: "حدد تاريخ النهاية" };
    if (e < s) return { ok: false, msg: "يجب أن يكون تاريخ النهاية بعد البداية" };
    if (MODE === "renew" && OLD_END && s <= OLD_END && s.getTime() !== TODAY.getTime()) {
      return { ok: false, msg: "يبدأ التجديد من اليوم أو بعد نهاية الاشتراك الحالي (" + human(OLD_END) + ")" };
    }
    var days = daysBetween(s, e);
    // A saved longer period (old system) can still be edited.
    if (days > 400 && MODE !== "edit") return { ok: false, msg: "المدة طويلة جداً (أكثر من 400 يوم)" };
    return { ok: true, start: s, end: e, days: days };
  }

  // ------------------------------------------------------------ live checks
  var checkPlate = debounce(function () {
    if (MODE !== "new") return;
    var plate = val("f-plate");
    var input = $("f-plate");
    if (!plate) { state.plate = { ok: false, dup: null }; setMsg("m-plate", "", ""); mark(input, null); refresh(); return; }
    getJSON("/api/v1/subscriptions/lookup/plate?plate=" + encodeURIComponent(plate)).then(function (res) {
      if (val("f-plate") !== plate) return;
      if (res.exists) {
        state.plate = { ok: false, dup: res.subscriber };
        mark(input, false);
        setMsg("m-plate", "bad", "هذه اللوحة مسجلة للمشترك «" + res.subscriber.full_name + "».",
          { href: "/ui/admin/subscribers/" + res.subscriber.id, text: "افتح ملفه" });
      } else {
        state.plate = { ok: true, dup: null };
        mark(input, true);
        setMsg("m-plate", "ok", "✓ اللوحة غير مسجلة من قبل");
      }
      refresh();
    }).catch(function () { state.plate = { ok: true, dup: null }; refresh(); });
  }, 350);

  var checkCard = debounce(function () {
    var code = val("f-card");
    var input = $("f-card");
    state.card = { ok: false, code: code, checking: !!code };
    if (!code) { setMsg("m-card", "", ""); mark(input, null); refresh(); return; }
    setMsg("m-card", "muted", "جارٍ التحقق من الكارت…");
    refresh();
    getJSON("/api/v1/subscriptions/lookup/card?code=" + encodeURIComponent(code)).then(function (res) {
      if (val("f-card") !== code) return;
      state.card = { ok: !!res.ok, code: code, checking: false };
      mark(input, !!res.ok);
      if (res.ok) setMsg("m-card", "ok", "✓ الكارت متاح");
      else if (res.state === "taken" && res.subscriber_id) {
        setMsg("m-card", "bad", res.message, { href: "/ui/admin/subscribers/" + res.subscriber_id, text: "افتح ملفه" });
      } else if (res.state === "not_found") {
        setMsg("m-card", "bad", res.message, { href: "/ui/admin/cards", text: "صفحة الكروت" });
      } else setMsg("m-card", "bad", res.message || "الكارت غير متاح");
      refresh();
    }).catch(function () {
      state.card = { ok: false, code: code, checking: false };
      setMsg("m-card", "bad", "تعذر التحقق من الكارت، حاول مرة أخرى");
      refresh();
    });
  }, 250);

  // ------------------------------------------------------------ validation & summary
  function checks() {
    var list = [];
    var per = period();
    var amount = total();
    var phone = val("f-phone");
    if (MODE === "new") {
      list.push({ ok: val("f-name").length > 0, text: "اسم العميل" });
      list.push({ ok: val("f-plate").length > 0 && state.plate.ok, text: state.plate.dup ? "اللوحة مسجلة من قبل" : "رقم اللوحة" });
      if (phone) list.push({ ok: /^[0-9+\-\s]{6,20}$/.test(phone), text: "رقم هاتف صحيح" });
    }
    list.push({ ok: state.card.ok, text: state.card.checking ? "جارٍ التحقق من الكارت…" : (state.card.same ? "نفس الكارت" : "كارت متاح") });
    list.push({ ok: !isNaN(amount) && amount >= 0 && amount <= 1000000, text: MODE === "edit" ? "المبلغ المدفوع" : "سعر الشهر" });
    list.push({ ok: per.ok, text: per.ok ? "المدة" : per.msg });
    if (MODE !== "edit") list.push({ ok: !!val("f-collector"), text: "العامل المستلم" });
    return list;
  }

  function setSum(id, text) {
    var el = $(id);
    el.textContent = text || "—";
    el.classList.toggle("dim", !text);
  }

  function refresh() {
    var per = period();
    var amount = total();

    if (MODE === "new") {
      setSum("s-name", val("f-name"));
      setSum("s-plate", val("f-plate"));
      var phone = val("f-phone");
      setMsg("m-phone", "bad", phone && !/^[0-9+\-\s]{6,20}$/.test(phone) ? "رقم الهاتف غير صحيح" : "");
    } else {
      setSum("s-name", root.querySelector(".sf-who b").textContent);
      setSum("s-plate", root.querySelector(".sf-who .sf-mono").textContent);
    }
    setSum("s-card", state.card.ok ? state.card.code : "");
    setSum("s-plan", months() ? monthsText(months()) : "");
    setSum("s-period", per.ok ? (shortHuman(per.start) + " ← " + human(per.end) + " (" + per.days + " يوم)") : "");
    $("s-amount").textContent = isNaN(amount) ? "0 ج.م" : money(amount);
    $("s-amount-m").textContent = $("s-amount").textContent;
    setMsg("m-period", "bad", per.ok ? "" : per.msg);

    if (!isNaN(amount) && amount === 0) {
      setMsg("m-amount", "warn", "المبلغ صفر: سيُسجل الاشتراك مجاناً.");
    } else if (MODE !== "edit" && amount > 0 && months() > 1) {
      setMsg("m-amount", "ok", "الإجمالي: " + money(parseFloat($("f-amount").value)) + " × " + months() + " = " + money(amount));
    } else setMsg("m-amount", "", "");
    if ($("s-price")) setSum("s-price", isNaN(parseFloat($("f-amount").value)) ? "" : money(parseFloat($("f-amount").value)));

    var list = checks();
    var todo = $("sf-todo");
    todo.innerHTML = "";
    var allOk = true;
    list.forEach(function (c) {
      var li = document.createElement("li");
      li.textContent = c.text;
      if (c.ok) li.className = "ok"; else allOk = false;
      todo.appendChild(li);
    });
    $("sf-submit").disabled = !allOk || state.submitting;
    $("sf-submit-m").disabled = $("sf-submit").disabled;

    toggleDone("sec-who", MODE === "existing" || MODE === "edit" || (val("f-name") && state.plate.ok));
    toggleDone("sec-card", state.card.ok);
    toggleDone("sec-plan", per.ok && !isNaN(amount) && amount >= 0 && (MODE === "edit" || !!val("f-collector")));
  }
  function toggleDone(id, on) { var el = $(id); if (el) el.classList.toggle("done", !!on); }

  // ------------------------------------------------------------ submit
  function showError(text) {
    var box = $("sf-error");
    box.textContent = text;
    box.classList.toggle("sf-hidden", !text);
    if (text) box.scrollIntoView({ behavior: "smooth", block: "center" });
  }
  function errorText(data, fallback) {
    if (!data) return fallback;
    if (typeof data.detail === "string") return data.detail;
    if (Array.isArray(data.detail)) return "توجد بيانات ناقصة أو غير صحيحة، راجع الحقول المحددة.";
    return fallback;
  }
  function setBusy(btn, on) {
    state.submitting = on;
    if (btn) { btn.disabled = on; btn.classList.toggle("busy", on); }
  }
  function post(url, body, method) {
    return fetch(url, {
      method: method || "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) { return { ok: r.ok, status: r.status, data: data }; });
    });
  }

  function onSubmit(e) {
    e.preventDefault();
    if (state.submitting) return;
    refresh();
    if ($("sf-submit").disabled) return;
    showError("");
    var per = period();
    var common = {
      plan_id: null,              // no packages: the server files it under the free-price plan
      card_code: state.card.code,
      start_date: iso(per.start),
      end_date: iso(per.end),
      amount_paid_egp: total(),
      collected_by: parseInt(val("f-collector"), 10) || null
    };
    var url, body;
    if (MODE === "renew") {
      url = "/api/v1/subscriptions/" + SUBSCRIPTION_ID + "/renew";
      body = {
        plan_id: null, use_custom_plan: true,
        card_code: state.card.same ? null : state.card.code,
        start_date: common.start_date, end_date: common.end_date,
        amount_paid_egp: common.amount_paid_egp, collected_by: common.collected_by,
        notes: val("f-paynotes") || null
      };
    } else if (MODE === "edit") {
      url = "/api/v1/subscriptions/" + SUBSCRIPTION_ID;
      body = {
        card_code: state.card.same ? null : state.card.code,
        start_date: common.start_date, end_date: common.end_date, notes: val("f-paynotes")
      };
      if (!SETTLED) { body.amount_paid_egp = common.amount_paid_egp; body.collected_by = common.collected_by; }
    } else if (MODE === "new") {
      url = "/api/v1/subscriptions/onboard";
      body = Object.assign({
        full_name: val("f-name"), plate_number: val("f-plate"),
        phone_number: val("f-phone") || null, company_name: val("f-company") || null,
        notes: val("f-notes") || null, subscription_notes: val("f-paynotes") || null
      }, common);
    } else {
      url = "/api/v1/subscriptions/";
      body = Object.assign({ subscriber_id: parseInt(SUBSCRIBER_ID, 10), notes: val("f-paynotes") || null }, common);
    }
    var btn = $("sf-submit");
    setBusy(btn, true);
    $("sf-submit-m").disabled = true;
    post(url, body, MODE === "edit" ? "PATCH" : "POST").then(function (res) {
      if (res.ok) {
        if (MODE === "edit") { window.location.href = "/ui/admin/subscribers/" + SUBSCRIBER_ID + "?created=updated"; return; }
        var id = MODE === "new" ? res.data.data.subscriber_id : SUBSCRIBER_ID;
        var newSub = res.data && res.data.data && res.data.data.id;
        window.location.href = "/ui/admin/subscribers/" + id + "?created=" + (MODE === "renew" ? "renewed" : "1") +
          (MODE !== "new" && newSub ? "&sub=" + newSub : "");
        return;
      }
      setBusy(btn, false);
      var field = res.data && res.data.field;
      if (field === "card") {
        if (state.card.same) showCardInput();
        state.card.ok = false; state.card.same = false;
        mark($("f-card"), false); setMsg("m-card", "bad", errorText(res.data, ""));
      }
      if (field === "plate") { state.plate.ok = false; mark($("f-plate"), false); setMsg("m-plate", "bad", errorText(res.data, "")); }
      showError(errorText(res.data, MODE === "edit" ? "حدث خطأ ولم يُحفظ التعديل. حاول مرة أخرى." : "حدث خطأ ولم يُسجل الاشتراك. حاول مرة أخرى."));
      refresh();
    }).catch(function () {
      setBusy(btn, false);
      showError(MODE === "edit" ? "لا يوجد اتصال بالخادم ولم يُحفظ التعديل. حاول مرة أخرى." : "لا يوجد اتصال بالخادم ولم يُسجل الاشتراك. حاول مرة أخرى.");
      refresh();
    });
  }

  function onSaveOnly() {
    if (state.submitting) return;
    if (!val("f-name") || !val("f-plate") || !state.plate.ok) {
      showError("أدخل اسم العميل ورقم لوحة غير مسجل من قبل أولاً.");
      return;
    }
    showError("");
    var btn = $("sf-save-only");
    setBusy(btn, true);
    post("/api/v1/subscriptions/subscribers", {
      full_name: val("f-name"), plate_number: val("f-plate"),
      phone_number: val("f-phone") || null, company_name: val("f-company") || null, notes: val("f-notes") || null
    }).then(function (res) {
      if (res.ok && res.data.data) { window.location.href = "/ui/admin/subscribers/" + res.data.data.id + "?created=0"; return; }
      setBusy(btn, false);
      showError(errorText(res.data, "حدث خطأ أثناء حفظ العميل."));
      refresh();
    }).catch(function () { setBusy(btn, false); showError("لا يوجد اتصال بالخادم."); refresh(); });
  }

  // ------------------------------------------------------------ wiring
  document.querySelectorAll("[data-toggle]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var box = $(btn.getAttribute("data-toggle"));
      box.classList.remove("sf-hidden");
      btn.classList.add("sf-hidden");
      var f = box.querySelector("textarea,input");
      if (f) f.focus();
    });
  });
  $("f-months").addEventListener("input", function () { editMonths(); updateEnd(); });
  $("f-months").addEventListener("change", function () { if (months()) setMonths(months()); else updateEnd(); });
  $("btn-months-up").addEventListener("click", function () { setMonths(months() + 1); });
  $("btn-months-down").addEventListener("click", function () { setMonths(months() - 1); });
  ["input", "change"].forEach(function (ev) {
    $("f-start").addEventListener(ev, onDates);
    $("f-end").addEventListener(ev, onDates);
  });
  $("btn-end-edit").addEventListener("click", function () { endManual = true; updateEnd(); $("f-end").focus(); });
  $("btn-end-auto").addEventListener("click", function () { endManual = false; updateEnd(); });
  $("f-amount").addEventListener("input", function () {
    state.amountTouched = true;
    if (MODE === "edit" && months()) monthPrice = parseFloat($("f-amount").value) / months();
    refresh();
  });
  $("f-collector").addEventListener("change", refresh);
  if (MODE === "new") {
    ["f-name", "f-phone", "f-company"].forEach(function (id) { $(id).addEventListener("input", refresh); });
    $("f-plate").addEventListener("input", function () { state.plate.ok = false; refresh(); checkPlate(); });
    $("sf-save-only").addEventListener("click", onSaveOnly);
  }
  $("f-card").addEventListener("input", function () {
    state.card.ok = false; state.card.same = false;
    showError("");  // an earlier server rejection no longer applies
    checkCard(); refresh();
  });
  function showCardInput() {
    var same = $("box-samecard"); if (same) same.classList.add("sf-hidden");
    $("box-newcard").classList.remove("sf-hidden");
    state.card = { ok: false, code: "", checking: false, same: false };
    $("f-card").value = ""; setMsg("m-card", "", ""); mark($("f-card"), null);
    $("f-card").focus();
    refresh();
  }
  if ($("btn-change-card")) $("btn-change-card").addEventListener("click", showCardInput);
  if ($("btn-same-card")) $("btn-same-card").addEventListener("click", function () {
    $("box-newcard").classList.add("sf-hidden");
    $("box-samecard").classList.remove("sf-hidden");
    state.card = { ok: true, code: CURRENT_CARD, checking: false, same: true };
    refresh();
  });
  // Scanners type the code and press Enter: never submit from here, go to the next step.
  $("f-card").addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); checkCard(); var a = $("f-amount"); if (a && !a.value) a.focus(); }
  });
  // Enter in a field never submits: it moves to the next visible field
  // (name -> plate -> phone -> ...), so the admin can type without the mouse.
  $("sf-form").addEventListener("keydown", function (e) {
    var t = e.target;
    if (e.key !== "Enter" || t.id === "f-card" || (t.tagName !== "INPUT" && t.tagName !== "SELECT")) return;
    e.preventDefault();
    var fields = Array.prototype.filter.call(
      $("sf-form").querySelectorAll("input, select, textarea"),
      function (el) {
        return !el.disabled && !el.readOnly && el.type !== "hidden" && el.tabIndex !== -1 && el.getClientRects().length > 0;
      }
    );
    var next = fields[fields.indexOf(t) + 1];
    if (next) { next.focus(); if (next.select && next.tagName === "INPUT" && next.type !== "date") next.select(); }
  });
  $("sf-form").addEventListener("submit", onSubmit);

  // Initial state
  if (PREFILL_AMOUNT !== "" && PREFILL_AMOUNT !== null) $("f-amount").value = PREFILL_AMOUNT;
  $("f-months").value = Math.max(1, Math.min(MAX_MONTHS, parseInt(root.getAttribute("data-prefill-months"), 10) || 1));
  $("f-start").value = iso(BASE_START);
  if (MODE === "edit") {
    var savedEnd = parseISO(root.getAttribute("data-end"));
    $("f-months").value = periodMonths(BASE_START, savedEnd);
    $("f-end").value = iso(savedEnd);
    endManual = iso(autoEnd()) !== iso(savedEnd);  // ends on another day than the automatic one
  }
  updateEnd();
  if (val("f-card")) checkCard();
  if (MODE === "existing" || (MODE === "renew" && CARD_PROBLEM)) $("f-card").focus();
})();

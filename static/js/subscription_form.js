/* New subscriber / new subscription page (templates/admin/subscription_form.html). */
(function () {
  "use strict";

  var root = document.getElementById("sf");
  if (!root) return;
  var MODE = root.getAttribute("data-mode");            // "new" | "existing" | "renew"
  var SUBSCRIBER_ID = root.getAttribute("data-subscriber-id");
  var TODAY = parseISO(root.getAttribute("data-today")); // Cairo date from the server
  var PREFILL_AMOUNT = root.getAttribute("data-prefill-amount");
  var SUBSCRIPTION_ID = root.getAttribute("data-subscription-id");
  // First day of the new period: today, or the day after a still-running subscription ends.
  var BASE_START = parseISO(root.getAttribute("data-renew-start")) || TODAY;
  var CURRENT_CARD = root.getAttribute("data-current-card") || "";
  var CARD_PROBLEM = root.getAttribute("data-card-problem") === "1";
  var MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"];
  var SHORT_MONTH_DAYS = 7; // when this few days are left, default to "until end of next month"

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
    card: (MODE === "renew" && CURRENT_CARD && !CARD_PROBLEM)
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

  // ------------------------------------------------------------ plan & period
  function selectedPlan() {
    var r = document.querySelector('input[name="plan"]:checked');
    if (!r) return null;
    return {
      id: r.value ? parseInt(r.value, 10) : null,
      price: r.getAttribute("data-price") === "" ? null : parseFloat(r.getAttribute("data-price")),
      days: parseInt(r.getAttribute("data-days") || "30", 10) || 30,
      label: r.getAttribute("data-label")
    };
  }
  function planMonths(p) { return Math.max(1, Math.round(((p && p.days) || 30) / 30)); }

  function fromText(d) { return d.getTime() === TODAY.getTime() ? "من اليوم" : "من " + shortHuman(d); }

  function periodOptions() {
    var months = planMonths(selectedPlan());
    var S = BASE_START;
    var endA = endOfMonth(S, months - 1);
    var endB = endOfMonth(S, months);
    return [
      { key: "a", start: S, end: endA, title: "لآخر " + MONTHS[endA.getUTCMonth()],
        sub: fromText(S) + " إلى " + shortHuman(endA) + " · " + daysBetween(S, endA) + " يوم" },
      { key: "b", start: S, end: endB, title: "لآخر " + MONTHS[endB.getUTCMonth()],
        sub: fromText(S) + " إلى " + shortHuman(endB) + " · " + daysBetween(S, endB) + " يوم" },
      { key: "custom", title: "تواريخ أخرى", sub: "حدّد البداية والنهاية بنفسك" }
    ];
  }

  function renderPeriods(keepKey) {
    var box = $("period-tiles");
    var opts = periodOptions();
    var leftThisMonth = daysBetween(BASE_START, endOfMonth(BASE_START, 0));
    var current = keepKey || (document.querySelector('input[name="period"]:checked') || {}).value;
    if (!current) current = (planMonths(selectedPlan()) === 1 && leftThisMonth <= SHORT_MONTH_DAYS) ? "b" : "a";
    box.innerHTML = "";
    opts.forEach(function (o) {
      var label = document.createElement("label");
      label.className = "sf-tile";
      var input = document.createElement("input");
      input.type = "radio"; input.name = "period"; input.value = o.key;
      if (o.start) { input.setAttribute("data-start", iso(o.start)); input.setAttribute("data-end", iso(o.end)); }
      if (o.key === current) input.checked = true;
      var b = document.createElement("span"); b.className = "sf-tile-b";
      var t = document.createElement("span"); t.className = "sf-tile-t"; t.textContent = o.title;
      var s = document.createElement("span"); s.className = "sf-tile-s"; s.textContent = o.sub;
      b.appendChild(t); b.appendChild(s);
      label.appendChild(input); label.appendChild(b);
      if (o.key === "b" && leftThisMonth <= SHORT_MONTH_DAYS && planMonths(selectedPlan()) === 1) {
        var badge = document.createElement("span"); badge.className = "sf-tile-badge"; badge.textContent = "مقترح";
        label.appendChild(badge);
      }
      box.appendChild(label);
    });
    var leftText = leftThisMonth === 1 ? "يوم واحد" : leftThisMonth === 2 ? "يومين" : leftThisMonth + " أيام";
    setMsg("m-period-hint", "warn", leftThisMonth <= SHORT_MONTH_DAYS
      ? "متبقٍ " + leftText + " فقط على نهاية الشهر. تأكد من المدة قبل التأكيد."
      : "");
    applyPeriod();
  }

  function applyPeriod() {
    var r = document.querySelector('input[name="period"]:checked');
    var custom = r && r.value === "custom";
    $("box-dates").classList.toggle("sf-hidden", !custom);
    if (r && !custom) {
      $("f-start").value = r.getAttribute("data-start");
      $("f-end").value = r.getAttribute("data-end");
    } else if (custom && !$("f-start").value) {
      $("f-start").value = iso(BASE_START);
      $("f-end").value = iso(endOfMonth(BASE_START, 0));
    }
    refresh();
  }

  function period() {
    var s = parseISO($("f-start").value), e = parseISO($("f-end").value);
    if (!s || !e) return { ok: false, msg: "حدد تاريخ البداية والنهاية" };
    if (e < s) return { ok: false, msg: "يجب أن يكون تاريخ النهاية بعد البداية" };
    if (MODE === "renew" && s < BASE_START && s.getTime() !== TODAY.getTime()) {
      return { ok: false, msg: "يبدأ التجديد من اليوم أو بعد نهاية الاشتراك الحالي (" + shortHuman(BASE_START) + ")" };
    }
    var days = daysBetween(s, e);
    if (days > 400) return { ok: false, msg: "المدة طويلة جداً (أكثر من 400 يوم)" };
    return { ok: true, start: s, end: e, days: days };
  }

  function onPlanChange() {
    var p = selectedPlan();
    var amount = $("f-amount");
    if (p && p.price !== null && !state.amountTouched) amount.value = p.price;
    if (p && p.price === null && !state.amountTouched) { amount.value = ""; }
    renderPeriods(null);
    if (p && p.price === null) amount.focus();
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
    var p = selectedPlan();
    var per = period();
    var amount = $("f-amount").value === "" ? NaN : parseFloat($("f-amount").value);
    var phone = val("f-phone");
    if (MODE === "new") {
      list.push({ ok: val("f-name").length > 0, text: "اسم العميل" });
      list.push({ ok: val("f-plate").length > 0 && state.plate.ok, text: state.plate.dup ? "اللوحة مسجلة من قبل" : "رقم اللوحة" });
      if (phone) list.push({ ok: /^[0-9+\-\s]{6,20}$/.test(phone), text: "رقم هاتف صحيح" });
    }
    list.push({ ok: state.card.ok, text: state.card.checking ? "جارٍ التحقق من الكارت…" : (state.card.same ? "نفس الكارت" : "كارت متاح") });
    list.push({ ok: !!p, text: "الباقة" });
    list.push({ ok: per.ok, text: per.ok ? "المدة" : per.msg });
    list.push({ ok: !isNaN(amount) && amount >= 0 && amount <= 1000000, text: "المبلغ المدفوع" });
    list.push({ ok: !!val("f-collector"), text: "العامل المستلم" });
    return list;
  }

  function setSum(id, text) {
    var el = $(id);
    el.textContent = text || "—";
    el.classList.toggle("dim", !text);
  }

  function refresh() {
    var p = selectedPlan();
    var per = period();
    var amountRaw = $("f-amount").value;
    var amount = amountRaw === "" ? NaN : parseFloat(amountRaw);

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
    setSum("s-plan", p ? p.label : "");
    setSum("s-period", per.ok ? (shortHuman(per.start) + " ← " + human(per.end) + " (" + per.days + " يوم)") : "");
    $("s-amount").textContent = isNaN(amount) ? "0 ج.م" : money(amount);
    $("s-amount-m").textContent = $("s-amount").textContent;
    setMsg("m-period", "bad", per.ok ? "" : ($("box-dates").classList.contains("sf-hidden") ? "" : per.msg));

    if (p && p.price !== null && !isNaN(amount) && Math.abs(amount - p.price) > 0.001) {
      setMsg("m-amount", "warn", "سعر الباقة " + money(p.price) + ". هذا المبلغ مختلف عنه.");
    } else if (!isNaN(amount) && amount === 0) {
      setMsg("m-amount", "warn", "المبلغ صفر: سيُسجل الاشتراك مجاناً.");
    } else setMsg("m-amount", "", "");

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

    toggleDone("sec-who", MODE === "existing" || (val("f-name") && state.plate.ok));
    toggleDone("sec-card", state.card.ok);
    toggleDone("sec-plan", !!p && per.ok);
    toggleDone("sec-pay", !isNaN(amount) && amount >= 0 && !!val("f-collector"));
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
  function post(url, body) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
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
    var p = selectedPlan(), per = period();
    var common = {
      plan_id: p.id,
      card_code: state.card.code,
      start_date: iso(per.start),
      end_date: iso(per.end),
      amount_paid_egp: parseFloat($("f-amount").value),
      collected_by: parseInt(val("f-collector"), 10) || null
    };
    var url, body;
    if (MODE === "renew") {
      url = "/api/v1/subscriptions/" + SUBSCRIPTION_ID + "/renew";
      body = {
        plan_id: p.id, use_custom_plan: p.id === null,
        card_code: state.card.same ? null : state.card.code,
        start_date: common.start_date, end_date: common.end_date,
        amount_paid_egp: common.amount_paid_egp, collected_by: common.collected_by,
        notes: val("f-paynotes") || null
      };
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
    post(url, body).then(function (res) {
      if (res.ok) {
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
      showError(errorText(res.data, "حدث خطأ ولم يُسجل الاشتراك. حاول مرة أخرى."));
      refresh();
    }).catch(function () {
      setBusy(btn, false);
      showError("لا يوجد اتصال بالخادم ولم يُسجل الاشتراك. حاول مرة أخرى.");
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
  document.querySelectorAll('input[name="plan"]').forEach(function (r) { r.addEventListener("change", onPlanChange); });
  $("period-tiles").addEventListener("change", function (e) { if (e.target.name === "period") applyPeriod(); });
  ["f-start", "f-end"].forEach(function (id) { $(id).addEventListener("input", refresh); $(id).addEventListener("change", refresh); });
  $("f-amount").addEventListener("input", function () { state.amountTouched = true; refresh(); });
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
  $("sf-form").addEventListener("keydown", function (e) {
    if (e.key === "Enter" && e.target.tagName === "INPUT" && e.target.id !== "f-card") e.preventDefault();
  });
  $("sf-form").addEventListener("submit", onSubmit);

  // Initial state
  var p0 = selectedPlan();
  if (PREFILL_AMOUNT !== "" && PREFILL_AMOUNT !== null && p0 && p0.price === null) {
    $("f-amount").value = PREFILL_AMOUNT;
  } else if (p0 && p0.price !== null) {
    $("f-amount").value = p0.price;
  }
  renderPeriods(null);
  if (val("f-card")) checkCard();
  if (MODE === "existing" || (MODE === "renew" && CARD_PROBLEM)) $("f-card").focus();
})();

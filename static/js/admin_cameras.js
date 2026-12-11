/* Admin camera management page (/ui/admin/cameras). */
(function () {
  "use strict";

  var toastTimer = null;
  function toast(msg, ok) {
    var el = document.getElementById("cm-toast");
    if (!el) return;
    el.textContent = msg;
    el.className = "cm-toast show " + (ok ? "ok" : "err");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.className = "cm-toast"; }, 3500);
  }

  function api(method, url, body) {
    var opts = { method: method, headers: { "Accept": "application/json" }, credentials: "same-origin" };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(url, opts).then(function (r) {
      if (r.status === 401 || r.status === 403 || r.redirected) {
        window.location.href = "/ui/login?next=/ui/admin/cameras";
        throw new Error("auth");
      }
      return r.json().then(function (data) {
        if (!r.ok || data.success === false) throw new Error(data.error || "حدث خطأ غير متوقع");
        return data;
      });
    });
  }

  function busy(btn, on) {
    if (!btn) return;
    btn.disabled = !!on;
    if (on) btn.classList.add("busy"); else btn.classList.remove("busy");
  }

  function camCard(gate) { return document.getElementById("cam-" + gate); }
  function q(card, role) { return card ? card.querySelector('[data-role="' + role + '"]') : null; }

  // ---------------------------------------------------------------- render

  function applyOverview(ov) {
    if (!ov || !ov.cameras) return;
    var agentEl = document.getElementById("kpi-agent");
    var agentSub = document.getElementById("kpi-agent-sub");
    var seen = document.getElementById("kpi-seen");
    if (agentEl) {
      agentEl.textContent = ov.agent ? "متصل" : "غير متصل";
      agentEl.className = ov.agent ? "cm-ok" : "cm-err";
    }
    if (agentSub) agentSub.textContent = ov.agent ? (ov.agent.node_id + " · v" + ov.agent.version) : "—";
    if (seen) seen.textContent = ov.agent && ov.agent.last_seen ? ov.agent.last_seen : "—";
    var active = document.getElementById("kpi-active");
    if (active) active.textContent = ov.active_count + " / " + ov.cameras.length;

    var master = document.getElementById("cm-master");
    var masterCard = document.getElementById("cm-master-card");
    var masterText = document.getElementById("cm-master-text");
    if (master) {
      master.checked = !!ov.system.master_enabled;
      var lbl = master.parentNode.querySelector(".cm-muted");
      if (lbl) lbl.textContent = ov.system.master_enabled ? "مُفعّل" : "متوقف";
    }
    if (masterCard) masterCard.classList.toggle("on", !!ov.system.master_enabled);
    if (masterText) {
      masterText.textContent = ov.system.master_enabled
        ? "مُفعّل: البوابات المفعّلة تصوّر السيارات تلقائياً."
        : "متوقف: لا يوجد تصوير، والبوابات تعمل بالكروت بشكل طبيعي.";
    }

    ov.cameras.forEach(function (c) {
      var card = camCard(c.gate);
      if (!card) return;
      var st = q(card, "state");
      if (st) {
        st.className = "cm-pill st-" + c.state;
        st.lastElementChild.textContent = c.state_label;
      }
      var en = q(card, "enabled");
      if (en) en.checked = !!c.enabled;
      var stats = q(card, "stats");
      if (stats) {
        stats.querySelector('[data-k="total"]').textContent = c.stats.total;
        stats.querySelector('[data-k="success"]').textContent = c.stats.success;
        stats.querySelector('[data-k="rate"]').textContent = c.stats.rate === null ? "—" : (c.stats.rate + "%");
      }
      var last = q(card, "last");
      if (last) last.textContent = c.stats.last ? ("آخر التقاط: " + c.stats.last) : "";
    });
    var stamp = document.getElementById("cm-refreshed");
    if (stamp) stamp.textContent = "آخر تحديث: " + new Date().toLocaleTimeString("ar-EG");
  }

  function refresh() {
    api("GET", "/ui/admin/cameras/status").then(applyOverview).catch(function () {});
  }

  // --------------------------------------------------------------- actions

  window.cmSetMaster = function (input) {
    var want = input.checked;
    input.disabled = true;
    api("POST", "/ui/admin/cameras/system", { master_enabled: want })
      .then(function (ov) {
        applyOverview(ov);
        toast(want ? "تم تشغيل نظام الكاميرات" : "تم إيقاف نظام الكاميرات", true);
      })
      .catch(function (e) { input.checked = !want; toast(e.message, false); })
      .then(function () { input.disabled = false; });
  };

  window.cmToggleCam = function (gate, input) {
    var want = input.checked;
    input.disabled = true;
    api("POST", "/ui/admin/cameras/" + gate, { enabled: want })
      .then(function (ov) {
        applyOverview(ov);
        toast(want ? "تم تشغيل الكاميرا" : "تم إيقاف الكاميرا", true);
      })
      .catch(function (e) { input.checked = !want; toast(e.message, false); })
      .then(function () { input.disabled = false; });
  };

  window.cmToggleForm = function (gate) {
    var form = q(camCard(gate), "form");
    if (form) form.classList.toggle("open");
  };

  window.cmSave = function (ev, gate) {
    ev.preventDefault();
    var form = ev.target;
    var btn = form.querySelector('button[type="submit"]');
    var data = {
      name: form.name.value,
      snapshot_url: form.snapshot_url.value,
      auth_mode: form.auth_mode.value,
      username: form.username.value,
      password: form.password.value,
      clear_password: form.clear_password ? form.clear_password.checked : false,
      notes: form.notes.value
    };
    if (form.run_ocr) data.run_ocr = form.run_ocr.checked;
    busy(btn, true);
    api("POST", "/ui/admin/cameras/" + gate, data)
      .then(function () {
        toast("تم حفظ إعدادات الكاميرا", true);
        setTimeout(function () { window.location.reload(); }, 600);
      })
      .catch(function (e) { toast(e.message, false); busy(btn, false); });
  };

  window.cmSaveSystem = function (ev) {
    ev.preventDefault();
    var form = ev.target;
    var btn = form.querySelector('button[type="submit"]');
    busy(btn, true);
    api("POST", "/ui/admin/cameras/system", {
      capture_timeout_s: form.capture_timeout_s.value,
      save_exit_snapshot: form.save_exit_snapshot.checked
    })
      .then(function () {
        toast("تم حفظ الإعدادات", true);
        setTimeout(function () { window.location.reload(); }, 600);
      })
      .catch(function (e) { toast(e.message, false); busy(btn, false); });
  };

  function renderTest(card, t) {
    var line = q(card, "test-line");
    var shot = q(card, "shot");
    if (t.image_url && shot) {
      shot.innerHTML = "";
      var img = document.createElement("img");
      img.alt = "صورة اختبار الكاميرا";
      img.src = t.image_url;
      shot.appendChild(img);
    }
    if (!line) return;
    var ms = t.ms ? (" · " + Math.round(t.ms) + "ms") : "";
    var cls, text;
    if (t.status === "PENDING") { cls = "cm-muted"; text = "جاري الالتقاط…"; }
    else if (t.status === "SUCCESS") {
      cls = "cm-ok";
      text = "نجح الاختبار" + (t.plate ? (" · اللوحة: " + t.plate) : "") +
        (typeof t.confidence === "number" ? (" (" + Math.round(t.confidence * 100) + "%)") : "") + ms;
    }
    else if (t.status === "NO_PLATE") { cls = "cm-warn"; text = "التُقطت الصورة لكن لم تُقرأ اللوحة" + ms; }
    else { cls = "cm-err"; text = "فشل الاختبار: " + (t.error || t.status || "—"); }
    line.innerHTML = "";
    var span = document.createElement("span");
    span.className = cls;
    span.textContent = text;
    line.appendChild(span);
  }

  window.cmTest = function (gate, btn) {
    var card = camCard(gate);
    busy(btn, true);
    renderTest(card, { status: "PENDING" });
    var started = Date.now();
    api("POST", "/ui/admin/cameras/" + gate + "/test")
      .then(function () {
        (function poll() {
          api("GET", "/ui/admin/cameras/" + gate + "/test").then(function (res) {
            var t = res.test;
            if (t.status === "PENDING" && Date.now() - started < 25000) {
              setTimeout(poll, 800);
              return;
            }
            renderTest(card, t);
            busy(btn, false);
            refresh();
          }).catch(function (e) { renderTest(card, { status: "ERROR", error: e.message }); busy(btn, false); });
        })();
      })
      .catch(function (e) { renderTest(card, { status: "ERROR", error: e.message }); busy(btn, false); });
  };

  setInterval(function () {
    if (document.visibilityState === "visible") refresh();
  }, 10000);
})();

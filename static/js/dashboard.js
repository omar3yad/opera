// static/js/dashboard.js — Fast Direct POS Scanner & Customer Display (IE11 & ES5 Compatible)

(function () {
  "use strict";

  // Polyfills for legacy browsers (IE11)
  if (!String.prototype.padStart) {
    String.prototype.padStart = function (targetLength, padString) {
      targetLength = targetLength >> 0;
      padString = String(typeof padString !== "undefined" ? padString : " ");
      if (this.length > targetLength) return String(this);
      targetLength = targetLength - this.length;
      if (targetLength > padString.length) {
        padString += padString.repeat ? padString.repeat(targetLength / padString.length) : padString;
      }
      return padString.slice(0, targetLength) + String(this);
    };
  }

  if (!String.prototype.trim) {
    String.prototype.trim = function () {
      return this.replace(/^\s+|\s+$/g, "");
    };
  }

  var currentExitSessionId = null;
  var currentEntrySessionId = null;
  var lastReceiptUrl = null;
  var autoResetTimer = null;
  var ENTRY_RESET_MS = 8000;
  // Edge camera capture (only active while the admin enables the gate camera)
  var captureToken = 0;
  var CAPTURE_CLIENT_SLACK_MS = 1500;
  var CAPTURE_POLL_RETRY_MS = 600;

  function esc(v) {
    return String(v === null || v === undefined ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function stopAutoReset() {
    if (autoResetTimer) {
      clearTimeout(autoResetTimer);
      autoResetTimer = null;
    }
  }

  function updatePlatePreview(val) {
    var plateEl = document.getElementById("entry-plate-text");
    if (plateEl) {
      var trimmed = (val || "").trim();
      plateEl.textContent = trimmed || "—";
    }
  }

  function saveManualPlate(val) {
    val = (val || "").trim();
    var plateEl = document.getElementById("entry-plate-text");
    if (plateEl) plateEl.textContent = val || "—";

    var plateInput = document.getElementById("plate-manual-input");
    var targetId = currentEntrySessionId || (plateInput ? plateInput.getAttribute("data-session-id") : null);
    if (!targetId) return;

    var xhr = new XMLHttpRequest();
    xhr.open("POST", "/ui/operator/api/sessions/" + targetId + "/plate-override", true);
    xhr.setRequestHeader("Content-Type", "application/json;charset=UTF-8");
    xhr.onreadystatechange = function () {
      if (xhr.readyState === 4) {
        if (xhr.status >= 200 && xhr.status < 300) {
          var ok = document.getElementById("pe-plate-saved");
          if (ok) ok.classList.remove("hidden");
          refreshRecentSessions();
          scheduleEntryReset();
        } else {
          showError("لم يتم حفظ رقم السيارة. حاول مرة أخرى.");
        }
      }
    };
    xhr.send(JSON.stringify({ plate_number: val }));
  }

  function padZero(num) {
    return (num < 10 ? "0" : "") + num;
  }

  // Web Audio API tactile feedback with safe fallback
  function playSound(type) {
    try {
      var AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      var ctx = new AudioCtx();
      var osc = ctx.createOscillator();
      var gain = ctx.createGain();
      osc.connect(gain);
      gain.connect(ctx.destination);

      if (type === "success") {
        osc.type = "sine";
        osc.frequency.setValueAtTime(587.33, ctx.currentTime);
        osc.frequency.exponentialRampToValueAtTime(880, ctx.currentTime + 0.15);
        gain.gain.setValueAtTime(0.15, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.2);
        osc.start(0);
        osc.stop(ctx.currentTime + 0.2);
      } else if (type === "checkout") {
        osc.type = "triangle";
        osc.frequency.setValueAtTime(523.25, ctx.currentTime);
        osc.frequency.setValueAtTime(659.25, ctx.currentTime + 0.08);
        osc.frequency.setValueAtTime(783.99, ctx.currentTime + 0.16);
        osc.frequency.setValueAtTime(1046.50, ctx.currentTime + 0.24);
        gain.gain.setValueAtTime(0.2, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.35);
        osc.start(0);
        osc.stop(ctx.currentTime + 0.35);
      } else if (type === "error") {
        osc.type = "sawtooth";
        osc.frequency.setValueAtTime(220, ctx.currentTime);
        osc.frequency.setValueAtTime(160, ctx.currentTime + 0.1);
        gain.gain.setValueAtTime(0.2, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.25);
        osc.start(0);
        osc.stop(ctx.currentTime + 0.25);
      }
    } catch (e) {
      // AudioContext unavailable or blocked
    }
  }

  // 100% ES5 Clock with no ES6+ dependencies and no complex Intl options
  function updateLiveClock() {
    var el = document.getElementById("live-clock");
    if (!el) return;

    var now = new Date();
    var hours = now.getHours();
    var minutes = now.getMinutes();
    var seconds = now.getSeconds();
    var isPM = hours >= 12;
    var ampm = isPM ? "م" : "ص";

    hours = hours % 12;
    hours = hours ? hours : 12;

    var timeStr = padZero(hours) + ":" + padZero(minutes) + ":" + padZero(seconds);
    var arabicDigits = {
      "0": "٠", "1": "١", "2": "٢", "3": "٣", "4": "٤",
      "5": "٥", "6": "٦", "7": "٧", "8": "٨", "9": "٩"
    };

    var arabicTime = "";
    for (var i = 0; i < timeStr.length; i++) {
      var c = timeStr.charAt(i);
      arabicTime += arabicDigits[c] ? arabicDigits[c] : c;
    }

    el.textContent = arabicTime + " " + ampm;
  }

  // The exit screen's manual-collection dialog (manual_collection.js) is open:
  // keep shortcuts and scanner focus away from it.
  function manualCollectionOpen() {
    return typeof window.isManualCollectionOpen === "function" && window.isManualCollectionOpen();
  }

  function startClock() {
    updateLiveClock();
    setInterval(updateLiveClock, 1000);
  }

  function initDirectPOSScanner() {
    var input = document.getElementById("card-code-input");
    if (!input) return;

    function maintainFocus() {
      if (manualCollectionOpen()) return;
      if (document.activeElement && (
        document.activeElement.tagName === "INPUT" ||
        document.activeElement.tagName === "BUTTON" ||
        document.activeElement.tagName === "TEXTAREA"
      )) {
        return;
      }
      input.focus();
    }

    document.addEventListener("click", function () {
      setTimeout(maintainFocus, 100);
    });

    maintainFocus();

    // Keyboard shortcuts (Escape, Enter, P)
    document.addEventListener("keydown", function (e) {
      if (manualCollectionOpen()) return; // typing in the manual-collection dialog
      var key = e.key || "";
      var code = e.keyCode || e.which;

      if (key === "Escape" || key === "Esc" || code === 27) {
        resetCustomerDisplay();
      } else if (key === "Enter" || code === 13 || key === "p" || key === "P" || code === 80) {
        var exitBox = document.getElementById("exit-display-box");
        if (exitBox && exitBox.className.indexOf("hidden") === -1 && lastReceiptUrl) {
          if ((key === "Enter" || code === 13) && input && input.value && input.value.replace(/^\s+|\s+$/g, "").length > 0) {
            return;
          }
          if (e.preventDefault) e.preventDefault();
          else e.returnValue = false;
          printLastReceipt();
        }
      }
    });

    // Load recent sessions immediately on startup
    refreshRecentSessions();

    // Auto poll session count every 10 seconds
    setInterval(refreshRecentSessions, 10000);
  }

  function showExpiredPrompt(data, cardCode) {
    var box = document.getElementById("pe-expired-box");
    if (!box) {
      showError(data.error || "الاشتراك منتهي");
      return;
    }
    var n = document.getElementById("pe-expired-name");
    var pl = document.getElementById("pe-expired-plan");
    if (n) n.textContent = data.subscriber_name || "—";
    if (pl) pl.textContent = data.plan_label || "—";
    var cd = document.getElementById("pe-expired-card");
    var ed = document.getElementById("pe-expired-end");
    if (cd) cd.textContent = cardCode || "—";
    if (ed) ed.textContent = data.end_date || "—";
    // the previous car's "entered" card must not stay on screen next to the refusal
    var result = document.getElementById("pe-result");
    if (result) result.classList.add("hidden");
    var standby = document.getElementById("pe-standby");
    if (standby) standby.classList.add("hidden");
    box.classList.remove("hidden");
  }

  function hideExpiredPrompt() {
    var box = document.getElementById("pe-expired-box");
    if (box) box.classList.add("hidden");
  }

  function handleDirectScan(e) {
    if (e) {
      if (e.preventDefault) e.preventDefault();
      else e.returnValue = false;
    }

    var input = document.getElementById("card-code-input");
    var spinner = document.getElementById("scan-spinner");
    if (!input) return;

    var cardCode = input.value ? input.value.replace(/^\s+|\s+$/g, "") : "";
    if (!cardCode) return;

    dismissError();
    hideExpiredPrompt();
    var submitBtn = document.getElementById("pe-submit-btn");
    if (submitBtn) submitBtn.disabled = true;
    if (autoResetTimer) {
      clearTimeout(autoResetTimer);
      autoResetTimer = null;
    }

    if (spinner) {
      spinner.className = spinner.className.replace(/\bhidden\b/g, "").replace(/\s+/g, " ");
    }

    var xhr = new XMLHttpRequest();
    xhr.open("POST", "/ui/operator/api/scan", true);
    xhr.setRequestHeader("Content-Type", "application/json;charset=UTF-8");
    xhr.setRequestHeader("Accept", "application/json");

    xhr.onreadystatechange = function () {
      if (xhr.readyState === 4) {
        if (spinner) {
          if (spinner.className.indexOf("hidden") === -1) {
            spinner.className += " hidden";
          }
        }
        if (submitBtn) submitBtn.disabled = false;

        var data = null;
        try {
          data = JSON.parse(xhr.responseText);
        } catch (parseErr) {
          data = null;
        }

        if (xhr.status === 401 || (data && data.code === "SESSION_EXPIRED")) {
          playSound("error");
          showError("انتهت صلاحية الجلسة. جاري تحويلك لصفحة تسجيل الدخول...");
          setTimeout(function () {
            window.location.href = "/ui/login?next=" + encodeURIComponent(window.location.pathname);
          }, 1200);
          return;
        }

        if (xhr.status >= 200 && xhr.status < 300 && data && data.success) {
          if (data.type === "entry") {
            playSound("success");
            showEntrySuccess(data);
            input.value = "";
            refreshRecentSessions();
          } else if (data.type === "exit_completed" || data.type === "exit_preview") {
            playSound("checkout");
            showExitCompleted(data);
            input.value = "";
            refreshRecentSessions();
          } else {
            playSound("success");
            input.value = "";
            refreshRecentSessions();
          }
        } else if (data && data.expired_subscription) {
          playSound("error");
          showExpiredPrompt(data, cardCode);
          input.value = "";
        } else {
          playSound("error");
          var errMsg = (data && data.error) ? data.error : "تعذر إتمام العملية";
          showError(errMsg);
          if (input.select) input.select();
        }
      }
    };

    xhr.onerror = function () {
      if (submitBtn) submitBtn.disabled = false;
      if (spinner) {
        if (spinner.className.indexOf("hidden") === -1) {
          spinner.className += " hidden";
        }
      }
      playSound("error");
      showError("حدث خطأ في الاتصال بالخادم. يرجى إعادة المحاولة.");
    };

    var payload = { card_code: cardCode };
    xhr.send(JSON.stringify(payload));
  }

  function showExitCompleted(data) {
    currentExitSessionId = data.session_id;
    lastReceiptUrl = data.receipt_url || null;

    var standbyBox = document.getElementById("standby-display");
    var exitBox = document.getElementById("exit-display-box");
    var entryBox = document.getElementById("entry-display-box");

    if (!exitBox) return;

    if (standbyBox) standbyBox.classList.add("hidden");
    if (entryBox) entryBox.classList.add("hidden");
    exitBox.classList.remove("hidden");

    var priceEl = document.getElementById("exit-huge-price");
    var badgeText = document.getElementById("exit-badge-text");
    var cardCodeEl = document.getElementById("exit-card-code");
    var plateEl = document.getElementById("exit-plate-number");
    var entryTimeEl = document.getElementById("exit-entry-time");
    var durationEl = document.getElementById("exit-duration");
    var rateLabelEl = document.getElementById("exit-rate-label");

    if (priceEl) {
      var p = (data.total_egp !== undefined && data.total_egp !== null) ? data.total_egp : "0";
      var pNum = parseFloat(p);
      if (!isNaN(pNum)) {
        priceEl.textContent = (pNum % 1 === 0) ? String(Math.round(pNum)) : pNum.toFixed(2);
      } else {
        priceEl.textContent = String(p).replace(/\.00$/, "");
      }
    }
    var gymNote = document.getElementById("exit-gym-note");
    if (gymNote) {
      if (data.is_club) gymNote.classList.remove("hidden");
      else gymNote.classList.add("hidden");
    }
    if (priceEl) priceEl.style.color = data.is_club ? "#5eead4" : "";

    if (cardCodeEl) cardCodeEl.textContent = data.card_code || "—";
    if (entryTimeEl) entryTimeEl.textContent = data.entry_time || "—";
    if (durationEl) durationEl.textContent = data.duration_display || "—";
    if (rateLabelEl) {
      rateLabelEl.textContent = data.is_club
        ? "عضو جيم (مجاني)"
        : data.is_subscribed
        ? "اشتراك معتمد (مجاني)"
        : (data.rate_label || "عادي") + " (" + (data.rate_per_hour || "") + ")";
    }

    if (badgeText) {
      badgeText.textContent = data.is_club
        ? "عضو جيم — خروج مجاني"
        : data.is_subscribed
        ? "مشترك معتمد — خروج مجاني"
        : "تم تأكيد الخروج بنجاح — المبلغ المستحق";
    }

    if (plateEl) {
      plateEl.textContent = data.plate_number || "—";
    }

    var input = document.getElementById("card-code-input");
    if (input) {
      input.focus();
    }
  }

  // One-step printing: load the receipt in a hidden frame inside this page.
  // The receipt page prints itself on load, so no popup opens and nothing
  // needs closing. With Chrome's --kiosk-printing flag the print dialog is
  // skipped too and the receipt goes straight to the default printer.
  var lastPrintAt = 0;
  function printLastReceipt() {
    if (!lastReceiptUrl) return;
    var now = new Date().getTime();
    if (now - lastPrintAt < 2000) return; // ignore a double press
    lastPrintAt = now;

    var old = document.getElementById("receipt-print-frame");
    if (old && old.parentNode) old.parentNode.removeChild(old);

    var frame = document.createElement("iframe");
    frame.id = "receipt-print-frame";
    frame.setAttribute("aria-hidden", "true");
    frame.setAttribute("tabindex", "-1");
    // Off-screen, not display:none: Chrome prints a blank page from a hidden frame.
    frame.style.cssText = "position:fixed;left:-10000px;top:0;width:80mm;height:600px;border:0;";
    frame.onload = function () {
      setTimeout(function () {
        if (manualCollectionOpen()) return;
        var input = document.getElementById("card-code-input");
        if (input) input.focus();
      }, 1500);
    };
    frame.src = lastReceiptUrl;
    document.body.appendChild(frame);
  }

  var TYPE_LABELS = { REGULAR: "انتظار", SUBSCRIBER: "مشترك", CLUB: "جيم" };

  function typeBadge(t) {
    var key = TYPE_LABELS[t] ? t : "REGULAR";
    return '<span class="pe-type pe-type-' + key + '">' + TYPE_LABELS[key] + '</span>';
  }

  function renderClubStatus(st) {
    if (!st) return;
    var a = document.getElementById("pe-club-active");
    var l = document.getElementById("pe-club-limit");
    var line = document.getElementById("pe-clubline");
    if (a) a.textContent = st.active;
    if (l) l.textContent = st.limit;
    if (line) {
      if (st.active >= st.limit) {
        if (line.className.indexOf("pe-full") === -1) line.className += " pe-full";
      } else {
        line.className = line.className.replace(/\s*pe-full/g, "");
      }
    }
  }

  function refreshClubStatus() {
    if (!document.getElementById("pe-clubline")) return;
    var xhr = new XMLHttpRequest();
    xhr.open("GET", "/ui/operator/api/club-status", true);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.onreadystatechange = function () {
      if (xhr.readyState === 4 && xhr.status >= 200 && xhr.status < 300) {
        try { renderClubStatus(JSON.parse(xhr.responseText)); } catch (e) { }
      }
    };
    xhr.send(null);
  }

  function setText(id, value) {
    var el = document.getElementById(id);
    if (el) el.textContent = value;
  }

  function showEntrySuccess(data) {
    currentEntrySessionId = data.session_id || null;

    var standby = document.getElementById("pe-standby");
    var result = document.getElementById("pe-result");
    if (standby) standby.classList.add("hidden");
    if (result) result.classList.remove("hidden");

    setText("entry-card-code", data.card_code || "—");
    setText("entry-time", data.entry_time || "—");

    var plate = data.plate_number || (data.subscription && data.subscription.plate_number) || "";
    var plateInput = document.getElementById("plate-manual-input");
    if (plateInput) {
      plateInput.value = plate;
      if (data.session_id) plateInput.setAttribute("data-session-id", data.session_id);
    }
    var saved = document.getElementById("pe-plate-saved");
    if (saved) saved.classList.add("hidden");

    var subBox = document.getElementById("entry-subscriber-pill");
    var clubBox = document.getElementById("entry-club-pill");
    if (clubBox) clubBox.classList.add("hidden");
    if (data.is_club) {
      setText("pe-result-title", "دخول عضو جيم");
      if (subBox) subBox.classList.add("hidden");
      if (clubBox) clubBox.classList.remove("hidden");
      renderClubStatus(data.club);
    } else if (data.is_subscribed && data.subscription) {
      setText("pe-result-title", "دخول مشترك");
      setText("pe-sub-name", data.subscription.subscriber_name || "مشترك");
      setText("pe-sub-plan", data.subscription.plan_label || "اشتراك");
      setText("pe-sub-end", data.subscription.end_date || "—");
      var grace = data.subscription.grace || null;
      var graceBox = document.getElementById("pe-sub-grace");
      setText("pe-sub-end-label", grace ? "انتهى" : "ينتهي");
      if (grace) {
        setText("pe-result-title", "دخول مشترك في فترة السماح");
        setText("pe-grace-left", grace.days_left > 0 ? "باقي " + (grace.days_left === 1 ? "يوم" : grace.days_left === 2 ? "يومين" : grace.days_left + " أيام") : "آخر يوم");
        setText("pe-grace-until", grace.until || "—");
      }
      if (graceBox) {
        if (grace) graceBox.classList.remove("hidden");
        else graceBox.classList.add("hidden");
      }
      if (subBox) subBox.classList.remove("hidden");
    } else {
      setText("pe-result-title", "تم تسجيل الدخول");
      if (subBox) subBox.classList.add("hidden");
    }

    // While a plate result is on its way, the reset waits for it.
    if (!startPlateCapture(data)) scheduleEntryReset();
  }

  // ---------------------------------------------------------------------
  // Edge camera plate capture (long-poll; XHR only for legacy browsers)
  // ---------------------------------------------------------------------
  var CAPTURE_MESSAGES = {
    PENDING: "جارٍ تصوير السيارة وقراءة اللوحة…",
    SUCCESS: "تمت قراءة اللوحة",
    NO_PLATE: "صُوّرت السيارة لكن لم تُقرأ اللوحة، اكتبها يدوياً",
    FAILED: "لم تستجب الكاميرا، تابع بشكل طبيعي",
    TIMEOUT: "تأخرت الكاميرا، تابع بشكل طبيعي",
    OFFLINE: "جهاز الكاميرات غير متصل، تابع بشكل طبيعي"
  };
  var CAPTURE_BADGE = { PENDING: "", SUCCESS: "ok", NO_PLATE: "warn", FAILED: "err", TIMEOUT: "warn", OFFLINE: "err" };
  var CAPTURE_BADGE_TEXT = { PENDING: "جارٍ التصوير…", SUCCESS: "تم", NO_PLATE: "بدون لوحة", FAILED: "خطأ", TIMEOUT: "تأخير", OFFLINE: "غير متصلة" };

  function startPlateCapture(data) {
    captureToken++;
    var cap = data && data.plate_capture;
    if (!cap || !cap.status || !document.getElementById("pe-camera")) return false;
    renderCapture(cap, data);
    if (cap.status !== "PENDING" || !cap.poll_url) return false;
    var deadline = new Date().getTime() + (cap.timeout_ms || 4000) + CAPTURE_CLIENT_SLACK_MS;
    pollPlateCapture(captureToken, cap.poll_url, deadline, data);
    return true;
  }

  function pollPlateCapture(token, url, deadline, entryData) {
    if (token !== captureToken) return;
    if (new Date().getTime() > deadline) {
      finishCapture(token, { status: "TIMEOUT" }, entryData);
      return;
    }
    var xhr = new XMLHttpRequest();
    xhr.open("GET", url + "?wait=1", true);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.timeout = 12000;
    function retry() {
      if (token !== captureToken) return;
      setTimeout(function () { pollPlateCapture(token, url, deadline, entryData); }, CAPTURE_POLL_RETRY_MS);
    }
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4 || token !== captureToken) return;
      if (xhr.status === 0) return;
      var res = null;
      try { res = JSON.parse(xhr.responseText); } catch (e) { res = null; }
      if (xhr.status >= 200 && xhr.status < 300 && res && res.status) {
        if (res.status === "PENDING") pollPlateCapture(token, url, deadline, entryData);
        else finishCapture(token, res, entryData);
      } else if (xhr.status === 404 || xhr.status === 401 || xhr.status === 403) {
        finishCapture(token, { status: "FAILED" }, entryData);
      } else {
        retry();
      }
    };
    xhr.onerror = retry;
    xhr.ontimeout = retry;
    xhr.send(null);
  }

  function finishCapture(token, res, entryData) {
    if (token !== captureToken) return;
    renderCapture(res, entryData);
    if (res.status !== "SUCCESS") playSound("error");
    scheduleEntryReset();
    refreshRecentSessions();
  }

  function renderCapture(res, entryData) {
    var state = res.status;
    var img = document.getElementById("entry-capture-img");
    var idle = document.getElementById("camera-standby-view");
    var badge = document.getElementById("pe-cam-badge");
    var msg = document.getElementById("pe-cam-msg");
    var plateText = document.getElementById("entry-plate-text");
    var plateInput = document.getElementById("plate-manual-input");

    if (img && res.image_url) {
      img.onload = function () {
        img.classList.remove("hidden");
        if (idle) idle.classList.add("hidden");
      };
      img.src = res.image_url;
    }
    if (badge) {
      badge.className = "pe-cam-badge " + (CAPTURE_BADGE[state] || "");
      badge.textContent = CAPTURE_BADGE_TEXT[state] || state;
    }
    var text = CAPTURE_MESSAGES[state] || "";
    if (state === "SUCCESS" && res.plate_number) {
      if (plateText) plateText.textContent = res.plate_number;
      // Never overwrite a plate the operator already typed.
      if (plateInput && !plateInput.value) plateInput.value = res.plate_number;
      if (typeof res.confidence === "number") {
        var conf = Math.round(res.confidence * 100);
        text += " · دقة " + conf + "%" + (conf < 50 ? " (راجعها)" : "");
      }
    } else if (state !== "PENDING") {
      var fallback = (entryData && (entryData.plate_number || (entryData.subscription && entryData.subscription.plate_number))) || "";
      if (plateText) plateText.textContent = fallback || "—";
    }
    if (msg) msg.textContent = text;
  }

  function resetCameraPanel() {
    var img = document.getElementById("entry-capture-img");
    if (img) { img.classList.add("hidden"); img.removeAttribute("src"); }
    var idle = document.getElementById("camera-standby-view");
    if (idle) idle.classList.remove("hidden");
    var badge = document.getElementById("pe-cam-badge");
    if (badge) { badge.className = "pe-cam-badge"; badge.textContent = "جاهزة"; }
    setText("entry-plate-text", "—");
    setText("pe-cam-msg", "");
  }

  function scheduleEntryReset() {
    var plateInput = document.getElementById("plate-manual-input");
    if (plateInput && document.activeElement === plateInput) {
      return;
    }
    if (autoResetTimer) clearTimeout(autoResetTimer);
    autoResetTimer = setTimeout(function () {
      resetCustomerDisplay();
    }, ENTRY_RESET_MS);
  }

  function resetCustomerDisplay() {
    currentExitSessionId = null;
    currentEntrySessionId = null;
    lastReceiptUrl = null;
    captureToken++;
    resetCameraPanel();
    if (autoResetTimer) {
      clearTimeout(autoResetTimer);
      autoResetTimer = null;
    }

    var standbyBox = document.getElementById("standby-display");
    var exitBox = document.getElementById("exit-display-box");
    if (exitBox) exitBox.classList.add("hidden");
    if (standbyBox) standbyBox.classList.remove("hidden");

    // Reset Gate 1 (POS) UI elements
    hideExpiredPrompt();
    var peResult = document.getElementById("pe-result");
    var peStandby = document.getElementById("pe-standby");
    if (peResult) peResult.classList.add("hidden");
    if (peStandby) peStandby.classList.remove("hidden");
    setText("entry-card-code", "—");
    setText("entry-time", "—");
    var entryInput = document.getElementById("plate-manual-input");
    if (entryInput) {
      entryInput.value = "";
      entryInput.removeAttribute("data-session-id");
    }
    var subPill = document.getElementById("entry-subscriber-pill");
    if (subPill) subPill.classList.add("hidden");
    var clubPill = document.getElementById("entry-club-pill");
    if (clubPill) clubPill.classList.add("hidden");

    var input = document.getElementById("card-code-input");
    if (input) {
      input.value = "";
      input.focus();
    }
  }

  function showError(msg) {
    var box = document.getElementById("status-error-box");
    var msgEl = document.getElementById("error-message");
    if (box && msgEl) {
      msgEl.textContent = msg;
      box.classList.remove("hidden");
    }
  }

  function dismissError() {
    var box = document.getElementById("status-error-box");
    if (box) box.classList.add("hidden");
  }

  function renderOccupancy(o) {
    var pill = document.getElementById("occ-pill");
    if (!pill || !o) return;
    var pct = parseInt(o.pct, 10) || 0;
    setText("occ-pct", pct + "%");
    setText("occ-inside", String(o.inside));
    setText("occ-capacity", String(o.capacity));
    var bar = document.getElementById("occ-bar");
    if (bar) bar.style.width = Math.min(pct, 100) + "%";
    var level = o.level === "full" || o.level === "busy" ? o.level : "ok";
    pill.className = "occ-pill occ-" + level;
  }

  function refreshRecentSessions() {
    refreshClubStatus();
    var xhr = new XMLHttpRequest();
    xhr.open("GET", "/ui/operator/api/recent-sessions", true);
    xhr.setRequestHeader("Accept", "application/json");

    xhr.onreadystatechange = function () {
      if (xhr.readyState === 4) {
        if (xhr.status === 401) {
          window.location.href = "/ui/login?next=" + encodeURIComponent(window.location.pathname);
          return;
        }
        if (xhr.status >= 200 && xhr.status < 300) {
        var data = null;
        try {
          data = JSON.parse(xhr.responseText);
        } catch (e) {
          return;
        }

        if (data && data.occupancy) renderOccupancy(data.occupancy);
        if (!data || !data.sessions) return;

        var countEl = document.getElementById("session-count");
        if (countEl && typeof data.total === "number") {
          countEl.textContent = data.total;
        }

        var tbody = document.getElementById("recent-sessions-tbody");
        if (!tbody) return;

        if (data.sessions.length === 0) {
          tbody.innerHTML = '<tr><td colspan="5" class="py-4 text-center text-xs text-slate-400">لا توجد عمليات مسجلة بعد في هذه الوردية.</td></tr>';
          return;
        }

        var meta = document.getElementById("pos-app-meta");
        var isGate1 = !!(meta && meta.getAttribute("data-gate") === "1");
        var html = "";
        for (var i = 0; i < data.sessions.length; i++) {
          var s = data.sessions[i];
          var amount = s.amount_formatted
            ? '<span class="font-bold text-emerald-400 font-digital text-sm">' + s.amount_formatted + '</span>'
            : '<span class="text-slate-500 font-bold">-</span>';

          if (isGate1) {
            var status = s.exit_time
              ? '<span class="text-slate-400 font-bold text-xs">' + s.exit_time + '</span>'
              : '<span class="text-emerald-400 font-bold bg-emerald-950/80 px-2.5 py-0.5 rounded-full border border-emerald-500/40 text-[11px]">داخل الجراج</span>';

            var plateDisplay = s.plate_number
              ? '<span class="font-bold text-cyan-300 font-digital text-xs sm:text-sm">' + esc(s.plate_number) + '</span>'
              : '<span class="text-slate-500 font-bold">—</span>';

            html += '<tr class="border-b border-slate-800/60 hover:bg-slate-800/40 transition">' +
              '<td class="py-2 px-3 font-digital text-slate-200 font-bold text-sm">' + esc(s.card_code || "—") + '</td>' +
              '<td class="py-2 px-3">' + typeBadge(s.session_type) + '</td>' +
              '<td class="py-2 px-3 text-slate-300 font-digital text-xs">' + (s.entry_time || "—") + '</td>' +
              '<td class="py-2 px-3 font-digital">' + plateDisplay + '</td>' +
              '<td class="py-2 px-3">' + status + '</td>' +
              '</tr>';
          } else {
            var exitStatus = s.exit_time
              ? s.exit_time
              : '<span class="text-emerald-400 font-bold bg-emerald-950/80 px-2.5 py-0.5 rounded-full border border-emerald-500/40 text-xs">داخل الجراج</span>';

            html += '<tr class="border-b border-slate-800/60 hover:bg-slate-800/40 transition">' +
              '<td class="py-2 px-3 font-digital text-slate-200 font-bold text-sm">' + esc(s.card_code || "—") + '</td>' +
              '<td class="py-2 px-3">' + typeBadge(s.session_type) + '</td>' +
              '<td class="py-2 px-3 text-slate-300 font-digital text-xs">' + (s.entry_time || "—") + '</td>' +
              '<td class="py-2 px-3 text-slate-300 font-digital text-xs">' + exitStatus + '</td>' +
              '<td class="py-2 px-3 font-digital">' + amount + '</td>' +
              '</tr>';
          }
        }
        tbody.innerHTML = html;
      }
    }
  };

    xhr.send(null);
  }

  // Export functions to window
  window.startClock = startClock;
  window.updateLiveClock = updateLiveClock;
  window.initDirectPOSScanner = initDirectPOSScanner;
  window.handleDirectScan = handleDirectScan;
  window.resetCustomerDisplay = resetCustomerDisplay;
  window.printLastReceipt = printLastReceipt;
  window.dismissError = dismissError;
  window.refreshRecentSessions = refreshRecentSessions;
  window.saveManualPlate = saveManualPlate;
  window.updatePlatePreview = updatePlatePreview;
  window.stopAutoReset = stopAutoReset;

  // Auto initialize clock immediately
  startClock();
})();


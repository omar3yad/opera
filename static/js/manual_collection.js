/* Manual collection (تحصيل يدوي) on the exit-gate screen.
 * The worker records money taken in the shift that is not a car exit, with
 * the reason; it is added to the shift's total. ES5 + XMLHttpRequest, like
 * dashboard.js, for the old gate PCs. */
(function () {
  "use strict";

  var modal = document.getElementById("mc-modal");
  if (!modal) return;
  var amountEl = document.getElementById("mc-amount");
  var noteEl = document.getElementById("mc-note");
  var errEl = document.getElementById("mc-error");
  var saveBtn = document.getElementById("mc-save");
  var busy = false;

  function esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function focusScanner() {
    var input = document.getElementById("card-code-input");
    if (input) input.focus();
  }

  function showErr(msg) {
    errEl.textContent = msg;
    errEl.style.display = msg ? "block" : "none";
  }

  function post(url, body, done) {
    var xhr = new XMLHttpRequest();
    xhr.open("POST", url, true);
    xhr.setRequestHeader("Content-Type", "application/json");
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      var data = null;
      try { data = JSON.parse(xhr.responseText); } catch (e) { data = null; }
      if (xhr.status === 401) { window.location.href = "/ui/login"; return; }
      done(xhr.status, data);
    };
    xhr.send(JSON.stringify(body || {}));
  }

  function render(state) {
    var card = document.getElementById("mc-card");
    var list = document.getElementById("mc-list");
    var total = document.getElementById("mc-total");
    if (!card || !list || !state) return;
    var html = "";
    for (var i = 0; i < state.items.length; i++) {
      var it = state.items[i];
      html += '<li class="mc-item" data-id="' + it.id + '" style="display:flex; align-items:center; gap:8px; padding:5px 0; border-top:1px solid rgba(51,65,85,.6);' + (it.cancelled ? " opacity:.5;" : "") + '">' +
        '<b class="font-digital" style="color:' + (it.cancelled ? "#94a3b8" : "#4ade80") + '; min-width:64px;' + (it.cancelled ? " text-decoration:line-through;" : "") + '">' + esc(it.amount_formatted) + "</b>" +
        '<span class="text-xs text-slate-200" style="flex:1; word-break:break-word;">' + esc(it.note) + "</span>" +
        '<span class="text-[11px] text-slate-500 font-digital" style="white-space:nowrap;">' + esc(it.time) + "</span>" +
        (it.cancelled
          ? '<span class="text-[11px] font-bold" style="color:#f87171;">ملغي</span>'
          : '<button type="button" onclick="cancelManualCollection(' + it.id + ')" class="text-[11px] font-bold cursor-pointer" style="background:none; border:1px solid #7f1d1d; color:#fca5a5; border-radius:8px; padding:2px 8px;">إلغاء</button>') +
        "</li>";
    }
    list.innerHTML = html;
    total.textContent = state.total_formatted;
    if (state.items.length) card.classList.remove("hidden");
    else card.classList.add("hidden");
  }

  window.isManualCollectionOpen = function () {
    return modal.style.display === "flex";
  };

  window.openManualCollection = function () {
    amountEl.value = "";
    noteEl.value = "";
    showErr("");
    modal.style.display = "flex";
    setTimeout(function () { amountEl.focus(); }, 30);
  };

  window.closeManualCollection = function () {
    modal.style.display = "none";
    focusScanner();
  };

  window.submitManualCollection = function (e) {
    if (e && e.preventDefault) e.preventDefault();
    if (busy) return;
    var amount = (amountEl.value || "").replace(/^\s+|\s+$/g, "");
    var note = (noteEl.value || "").replace(/^\s+|\s+$/g, "");
    if (!amount) { showErr("اكتب المبلغ المحصّل."); amountEl.focus(); return; }
    if (note.length < 3) { showErr("اكتب سبب التحصيل."); noteEl.focus(); return; }
    busy = true;
    saveBtn.disabled = true;
    saveBtn.textContent = "جارٍ الحفظ...";
    post("/ui/operator/api/manual-collections", { amount_egp: amount, note: note }, function (status, data) {
      busy = false;
      saveBtn.disabled = false;
      saveBtn.textContent = "حفظ وإضافة للوردية";
      if (data && data.success) {
        render(data);
        window.closeManualCollection();
      } else {
        showErr((data && data.error) || "تعذر الحفظ. حاول مرة أخرى.");
      }
    });
  };

  window.cancelManualCollection = function (id) {
    if (!window.confirm("إلغاء هذا التحصيل؟ لن يُحسب على الوردية، وسيظهر للإدارة أنه ملغي.")) return;
    post("/ui/operator/api/manual-collections/" + id + "/cancel", {}, function (status, data) {
      if (data && data.success) render(data);
      else window.alert((data && data.error) || "تعذر الإلغاء. حاول مرة أخرى.");
      focusScanner();
    });
  };

  // Keys inside the dialog: Esc closes it; Enter in the amount moves to the reason.
  modal.addEventListener("keydown", function (e) {
    var key = e.key || "";
    if (key === "Escape" || key === "Esc" || e.keyCode === 27) {
      window.closeManualCollection();
    } else if ((key === "Enter" || e.keyCode === 13) && e.target === amountEl) {
      if (e.preventDefault) e.preventDefault();
      noteEl.focus();
    }
  });
  // Click outside the form closes it.
  modal.addEventListener("click", function (e) {
    if (e.target === modal) window.closeManualCollection();
  });
})();

/* Sessions page, "more than 24 hours" list: pick some cars (or all) and let them out at 0 EGP. */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var rows = Array.prototype.slice.call(document.querySelectorAll('.bulk-row'));
  var all = $('bulkAll'), busy = false, last = null;

  function picked() { return rows.filter(function (r) { return r.checked; }); }

  function refresh() {
    var n = picked().length;
    all.checked = n === rows.length;
    all.indeterminate = n > 0 && n < rows.length;
    $('bulkCount').textContent = 'محدد ' + n + ' من ' + rows.length;
    $('bulkOpen').disabled = n === 0;
    $('bulkOpen').style.opacity = n ? '' : '0.4';
    // the list is long: keep the button on screen while something is picked
    $('bulkOpen').style.cssText += n ? ';position:fixed;bottom:24px;left:24px;z-index:40;box-shadow:0 8px 24px rgba(0,0,0,.6)'
                                     : ';position:static;box-shadow:none';
    $('bulkOpen').textContent = n ? 'إخراج المحددين (' + n + ')' : 'إخراج المحددين';
  }

  all.addEventListener('change', function () {
    rows.forEach(function (r) { r.checked = all.checked; });
    refresh();
  });
  rows.forEach(function (r, i) {
    r.addEventListener('click', function (e) {   // shift+click picks a range
      if (e.shiftKey && last !== null) {
        for (var k = Math.min(i, last); k <= Math.max(i, last); k++) rows[k].checked = r.checked;
      }
      last = i;
      refresh();
    });
  });

  $('bulkOpen').addEventListener('click', function () {
    var p = picked();
    var subs = p.filter(function (r) { return r.getAttribute('data-type') === 'SUBSCRIBER'; }).length;
    $('bulkTitle').textContent = 'إخراج ' + p.length + ' عربية';
    $('bulkKinds').textContent = 'منهم ' + subs + ' مشترك و' + (p.length - subs) + ' غير مشترك.';
    $('bulkConfirm').textContent = 'أيوه، خرّج ' + p.length;
    $('bulkStatus').textContent = '';
    $('bulkModal').style.display = 'flex';
  });

  function setBusy(v) {
    busy = v;
    $('bulkConfirm').disabled = $('bulkCancel').disabled = v;
    $('bulkConfirm').style.opacity = v ? '0.4' : '';
  }
  $('bulkCancel').addEventListener('click', function () { $('bulkModal').style.display = 'none'; });
  window.addEventListener('beforeunload', function (e) { if (busy) { e.preventDefault(); e.returnValue = ''; } });

  $('bulkConfirm').addEventListener('click', async function () {
    var ids = picked().map(function (r) { return parseInt(r.value, 10); });
    var done = 0, skipped = 0;
    setBusy(true);
    try {
      for (var i = 0; i < ids.length; i += 25) {
        $('bulkStatus').textContent = 'خرج ' + done + ' من ' + ids.length + '...';
        var res = await fetch('/api/v1/admin/sessions/bulk-close', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ session_ids: ids.slice(i, i + 25), override_note: $('bulkNote').value.trim() })
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        var d = await res.json();
        done += d.closed.length;
        skipped += d.skipped.length;
      }
    } catch (err) {
      setBusy(false);
      $('bulkConfirm').disabled = true;
      $('bulkConfirm').style.opacity = '0.4';
      $('bulkStatus').textContent = 'حصلت مشكلة بعد خروج ' + done + ' عربية على الأقل. حدّث الصفحة وشوف اللي فاضل.';
      return;
    }
    setBusy(false);
    $('bulkConfirm').disabled = true;
    $('bulkStatus').textContent = 'تم: خرج ' + done + ' عربية' + (skipped ? '، و' + skipped + ' كانت خرجت قبل كده' : '') + '.';
    setTimeout(function () { window.location.reload(); }, 1500);
  });

  rows.forEach(function (r) { r.checked = false; });   // browsers restore ticks on reload
  refresh();
})();

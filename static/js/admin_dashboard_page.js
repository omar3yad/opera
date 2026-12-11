/* Admin dashboard page: renders charts from the JSON payload, re-fetches on range change,
 * and refreshes every minute. Depends on admin_charts.js (window.VizCharts). */
(function () {
  'use strict';
  var V = window.VizCharts;
  var C = V.C;
  var data = JSON.parse(document.getElementById('dash-data').textContent);
  var body = document.getElementById('dv-body');
  var painters = {};

  function $(id) { return document.getElementById(id); }
  function setText(id, v) { var e = $(id); if (e) e.textContent = v; }
  function slice(days) { return data.daily.slice(-data.range.days); }

  // ----------------------------------------------------------------- hero + tiles
  function renderHero() {
    var t = data.today, d = data.daily;
    setText('hero-revenue', V.egp(t.revenue));
    V.delta($('hero-delta'), t.revenue, t.revenue_yesterday, 'أمس');
    V.sparkline($('hero-spark'), d.slice(-7).map(function (r) { return r.tickets + r.subs + r.lost; }), C.blue);

    var today = d[d.length - 1], box = $('hero-split');
    V.clear(box);
    [['تذاكر', today.tickets, C.blue], ['اشتراكات', today.subs, C.orange], ['غرامات', today.lost, C.yellow]].forEach(function (r) {
      var it = V.html('span', 'dv-split-item', null, box);
      var sw = V.html('span', 'viz-swatch', null, it); sw.style.background = r[2];
      V.html('span', null, r[0], it);
      V.html('b', 'dv-num', V.egp(r[1]) + ' ج.م', it);
    });

    setText('tile-entries', V.num(t.entries));
    V.delta($('tile-entries-delta'), t.entries, t.entries_yesterday, 'أمس');
    V.sparkline($('tile-entries-spark'), d.slice(-7).map(function (r) { return r.entries; }), C.blue);
    setText('tile-stay', V.duration(t.avg_stay_minutes));
  }

  function renderLive() {
    var l = data.live;
    setText('stat-active-sessions', V.num(l.active));
    setText('stat-open-shifts', V.num(l.open_shifts));
    setText('tile-active-sub', 'من ' + V.num(l.capacity) + ' مكان (' + V.num(l.capacity ? Math.round((l.active / l.capacity) * 100) : 0) + '٪)');
    var bar = $('tile-active-bar');
    if (bar) bar.style.width = (l.capacity ? Math.min(100, (l.active / l.capacity) * 100) : 0) + '%';
    var m = $('meters'); V.clear(m);
    V.meter(m, { name: 'الجراج كله', value: l.active, limit: l.capacity, accent: C.blue });
    if (window.PGMS_CLUB_ENABLED) V.meter(m, { name: 'سيارات الجيم', value: l.club_active, limit: l.club_limit, accent: C.aqua });
  }

  // ----------------------------------------------------------------- charts
  function mountAll() {
    painters.revenue = V.mountToggle($('card-revenue'), function (holder) {
      var days = slice();
      var tot = data.totals, sum = tot.tickets + tot.subs + tot.lost;
      setText('revenue-note', 'الإجمالي في الفترة: ' + V.egp(sum) + ' ج.م');
      return V.stackedColumns(holder, days, [
        { key: 'tickets', name: 'تذاكر', color: C.blue },
        { key: 'subs', name: 'اشتراكات', color: C.orange },
        { key: 'lost', name: 'غرامات كارت مفقود', color: C.yellow }
      ], { height: 270 });
    });
    painters.traffic = V.mountToggle($('card-traffic'), function (holder) {
      return V.lines(holder, slice(), [
        { key: 'entries', name: 'دخول', color: C.blue },
        { key: 'exits', name: 'خروج', color: C.orange }
      ], { height: 250 });
    });
    painters.hourly = V.mountToggle($('card-hourly'), function (holder) {
      var peak = data.peak_hour;
      setText('hourly-note', peak === null ? 'لا توجد حركة في الفترة' :
        'ساعة الذروة: ' + V.hourLabel(peak) + ' — مجموع ' + V.num(data.hourly[peak]) + ' سيارة');
      return V.hourly(holder, data.hourly, peak, { height: 250 });
    });
    painters.mix = V.mountToggle($('card-mix'), function (holder) {
      var mix = data.mix;
      setText('mix-note', 'آخر ' + V.num(data.range.days) + ' يوم');
      var kinds = window.PGMS_CLUB_ENABLED ? ['REGULAR', 'SUBSCRIBER', 'CLUB'] : ['REGULAR', 'SUBSCRIBER'];
      return V.segmented(holder, kinds.map(function (k) {
        return { name: V.TYPE[k].name, value: mix[k] || 0, color: V.TYPE[k].color };
      }));
    });
  }

  // ----------------------------------------------------------------- lists
  var timeFmt = new Intl.DateTimeFormat('ar-EG', { hour: 'numeric', minute: '2-digit', hour12: true });
  var dateFmt = new Intl.DateTimeFormat('ar-EG', { day: 'numeric', month: 'numeric' });
  function stamp(iso) {
    if (!iso) return '—';
    var p = iso.split('T'), d = p[0].split('-'), t = p[1].split(':');
    var dt = new Date(+d[0], +d[1] - 1, +d[2], +t[0], +t[1]);
    var same = p[0] === data.range.end;
    return (same ? '' : dateFmt.format(dt) + ' ') + timeFmt.format(dt);
  }
  function renderRecent() {
    var tb = $('recent-body'); V.clear(tb);
    if (!data.recent.length) {
      var tr0 = V.html('tr', null, null, tb), td0 = V.html('td', 'dv-empty', 'لا توجد حركات بعد', tr0);
      td0.colSpan = 6; return;
    }
    data.recent.forEach(function (r) {
      var tr = V.html('tr', null, null, tb);
      V.html('td', 'dv-num', r.card_code, tr).style.fontWeight = '800';
      var tdT = V.html('td', null, null, tr), ty = V.TYPE[r.type] || V.TYPE.REGULAR;
      var pill = V.html('span', 'dv-pill dv-pill-t', ty.name, tdT);
      pill.style.background = ty.color; pill.style.color = (r.type === 'CLUB' ? '#0b1220' : '#fff');
      V.html('td', 'dv-num', r.plate || '—', tr);
      V.html('td', 'dv-num', stamp(r.entry_time), tr);
      var tdX = V.html('td', 'dv-num', null, tr);
      if (r.exit_time) tdX.textContent = stamp(r.exit_time);
      else V.html('span', 'dv-pill dv-pill-in', 'داخل الجراج', tdX);
      var amt = r.amount === null ? '—' : (r.type === 'CLUB' ? 'مجاني' : V.egp(r.amount) + ' ج.م');
      V.html('td', 'dv-num', amt, tr);
    });
  }
  function renderExpiring() {
    var box = $('expiring-list'); V.clear(box);
    if (!data.expiring.length) { V.html('p', 'dv-empty', 'لا توجد اشتراكات تنتهي خلال ٧ أيام', box); return; }
    data.expiring.forEach(function (e) {
      var row = V.html('div', 'dv-exp', null, box);
      var left = V.html('div', null, null, row);
      V.html('div', 'dv-exp-name', e.name, left);
      V.html('div', 'dv-exp-plate', e.plate, left);
      var label = e.days_left === 0 ? 'ينتهي اليوم' : 'بعد ' + V.num(e.days_left) + (e.days_left === 1 ? ' يوم' : ' أيام');
      V.html('span', 'dv-pill ' + (e.days_left <= 1 ? 'dv-pill-crit' : 'dv-pill-warn'), label, row);
    });
  }

  function renderAll() { renderHero(); renderLive(); renderRecent(); renderExpiring(); }

  // ----------------------------------------------------------------- data loading
  var busy = false;
  function load(days, quiet) {
    if (busy) return;
    busy = true;
    if (!quiet) body.classList.add('dv-frame-busy');
    fetch('/api/v1/admin/dashboard/overview?days=' + days, { headers: { Accept: 'application/json' }, credentials: 'same-origin' })
      .then(function (r) {
        if (r.status === 401 || r.status === 403) { window.location.href = '/ui/login?next=/ui/admin/dashboard'; throw new Error('auth'); }
        if (!r.ok) throw new Error('http ' + r.status);
        return r.json();
      })
      .then(function (j) {
        data = j.data;
        renderAll();
        Object.keys(painters).forEach(function (k) { painters[k](); });
      })
      .catch(function (e) { if (e.message !== 'auth' && window.console) console.warn('dashboard refresh failed', e); })
      .then(function () { busy = false; body.classList.remove('dv-frame-busy'); });
  }

  // range filter
  var filter = $('range-filter');
  filter.addEventListener('click', function (ev) {
    var b = ev.target.closest('button[data-days]');
    if (!b) return;
    var days = +b.getAttribute('data-days');
    Array.prototype.forEach.call(filter.querySelectorAll('button'), function (x) {
      x.setAttribute('aria-pressed', x === b ? 'true' : 'false');
    });
    if (window.history && history.replaceState) history.replaceState(null, '', '?days=' + days);
    load(days, false);
  });

  // re-draw on width change (charts are measured in px)
  var lastW = body.clientWidth, rt = null;
  window.addEventListener('resize', function () {
    clearTimeout(rt);
    rt = setTimeout(function () {
      if (Math.abs(body.clientWidth - lastW) < 8) return;
      lastW = body.clientWidth;
      Object.keys(painters).forEach(function (k) { painters[k](); });
      renderHero();
    }, 150);
  });

  renderAll();
  mountAll();
  setInterval(function () { load(data.range.days, true); }, 60000);
})();

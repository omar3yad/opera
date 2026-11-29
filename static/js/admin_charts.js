/* Admin dashboard charts — plain SVG/HTML, no dependencies (works offline).
 * Palette = validated dark categorical steps (blue/orange/aqua/yellow). Colour follows the
 * entity everywhere: tickets=blue, subscriptions=orange, gym members=aqua, penalties=yellow.
 * All text is inserted with textContent (labels are untrusted data). */
(function () {
  'use strict';

  var NS = 'http://www.w3.org/2000/svg';
  var C = {
    blue: '#338ced', orange: '#e76624', aqua: '#00a888', yellow: '#d28e05',
    surface: '#1f2937', grid: 'rgba(148,163,184,0.16)', axis: 'rgba(148,163,184,0.35)',
    text: '#9ca3af', strong: '#f3f4f6', muted: '#475569',
    good: '#4ade80', bad: '#f87171', warn: '#fbb315', crit: '#dc3c3d'
  };
  var TYPE = {
    REGULAR: { name: 'انتظار', color: C.blue },
    SUBSCRIBER: { name: 'مشترك', color: C.orange },
    CLUB: { name: 'جيم', color: C.aqua }
  };

  var nf = new Intl.NumberFormat('ar-EG', { maximumFractionDigits: 0 });
  var nf1 = new Intl.NumberFormat('ar-EG', { maximumFractionDigits: 1 });
  var compact = new Intl.NumberFormat('ar-EG', { notation: 'compact', maximumFractionDigits: 1 });
  function num(n) { return nf.format(Math.round(n || 0)); }
  function egp(piastres) { return nf.format(Math.round((piastres || 0) / 100)); }
  function axisNum(n) { return Math.abs(n) >= 10000 ? compact.format(n) : nf.format(n); }
  function parseDay(s) { var p = s.split('-'); return new Date(+p[0], +p[1] - 1, +p[2]); }
  var dayFmt = new Intl.DateTimeFormat('ar-EG', { day: 'numeric', month: 'numeric' });
  var dayLong = new Intl.DateTimeFormat('ar-EG', { weekday: 'long', day: 'numeric', month: 'long' });
  function hourLabel(h) { var s = h < 12 ? 'ص' : 'م'; return nf.format(h % 12 || 12) + ' ' + s; }
  function duration(mins) {
    mins = Math.round(mins || 0);
    if (mins <= 0) return '—';
    var h = Math.floor(mins / 60), m = mins % 60;
    if (h === 0) return nf.format(m) + ' د';
    return nf.format(h) + ' س' + (m ? ' ' + nf.format(m) + ' د' : '');
  }

  // ------------------------------------------------------------------ DOM helpers
  function svg(tag, attrs, parent) {
    var e = document.createElementNS(NS, tag);
    for (var k in attrs) { if (Object.prototype.hasOwnProperty.call(attrs, k)) e.setAttribute(k, attrs[k]); }
    if (parent) parent.appendChild(e);
    return e;
  }
  function html(tag, cls, text, parent) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function niceMax(v) {
    // 4 ticks => max must be 4 * (1|2|5 x 10^k), so every gridline lands on a round number
    var raw = Math.max(v, 1) / 4;
    var pow = Math.pow(10, Math.floor(Math.log10(raw)));
    var f = raw / pow;
    var step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * pow;
    if (step < 1) step = 1;
    return step * 4;
  }
  function roundedTop(x, y, w, h, r) {
    r = Math.max(0, Math.min(r, w / 2, h));
    return 'M' + x + ',' + (y + h) + 'V' + (y + r) + 'Q' + x + ',' + y + ' ' + (x + r) + ',' + y +
      'H' + (x + w - r) + 'Q' + (x + w) + ',' + y + ' ' + (x + w) + ',' + (y + r) + 'V' + (y + h) + 'Z';
  }
  function luminance(hex) {
    var n = parseInt(hex.slice(1), 16), r = (n >> 16) & 255, g = (n >> 8) & 255, b = n & 255;
    function ch(v) { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b);
  }
  function inkOn(hex) { return luminance(hex) > 0.28 ? '#0b1220' : '#ffffff'; }

  // ------------------------------------------------------------------ tooltip (one, shared)
  var tip = null;
  function ensureTip() {
    if (tip) return tip;
    tip = html('div', 'viz-tip', null, document.body);
    tip.setAttribute('role', 'tooltip');
    tip.style.display = 'none';
    return tip;
  }
  function showTip(clientX, clientY, title, rows, foot) {
    var t = ensureTip();
    clear(t);
    html('div', 'viz-tip-title', title, t);
    rows.forEach(function (r) {
      var row = html('div', 'viz-tip-row', null, t);
      var key = html('span', 'viz-tip-key', null, row);
      key.style.background = r.color || C.text;
      html('span', 'viz-tip-name', r.name, row);
      html('span', 'viz-tip-val', r.value, row);
    });
    if (foot) html('div', 'viz-tip-foot', foot, t);
    t.style.display = 'block';
    var w = t.offsetWidth, h = t.offsetHeight;
    var x = clientX + 14, y = clientY - h - 12;
    if (x + w > window.innerWidth - 8) x = clientX - w - 14;
    if (x < 8) x = 8;
    if (y < 8) y = clientY + 16;
    t.style.left = x + 'px';
    t.style.top = y + 'px';
  }
  function hideTip() { if (tip) tip.style.display = 'none'; }

  // ------------------------------------------------------------------ table view (a11y + data access)
  function buildTable(headers, rows) {
    var wrap = html('div', 'viz-table-wrap');
    var t = html('table', 'viz-table', null, wrap);
    var thead = html('thead', null, null, t), tr = html('tr', null, null, thead);
    headers.forEach(function (h) { html('th', null, h, tr); });
    var tb = html('tbody', null, null, t);
    rows.forEach(function (r) {
      var rr = html('tr', null, null, tb);
      r.forEach(function (c) { html('td', null, c, rr); });
    });
    return wrap;
  }

  // ------------------------------------------------------------------ legend
  function legend(container, items) {
    var box = html('div', 'viz-legend');
    items.forEach(function (it) {
      var li = html('span', 'viz-legend-item', null, box);
      var sw = html('span', 'viz-swatch', null, li);
      sw.style.background = it.color;
      html('span', null, it.name, li);
    });
    container.appendChild(box);
  }

  // ------------------------------------------------------------------ chart frame
  function frame(container, height) {
    var w = Math.max(container.clientWidth, 280);
    var s = svg('svg', { width: w, height: height, viewBox: '0 0 ' + w + ' ' + height, role: 'img' });
    s.style.display = 'block';
    s.style.direction = 'ltr';
    container.appendChild(s);
    return { svg: s, w: w, h: height };
  }
  function yAxis(f, m, max, fmt, ticks) {
    var pw = f.w - m.l - m.r, ph = f.h - m.t - m.b;
    for (var i = 0; i <= ticks; i++) {
      var v = (max / ticks) * i, y = m.t + ph - (v / max) * ph;
      svg('line', { x1: m.l, x2: m.l + pw, y1: y, y2: y, stroke: i === 0 ? C.axis : C.grid, 'stroke-width': 1 }, f.svg);
      var t = svg('text', { x: m.l - 8, y: y + 4, 'text-anchor': 'end', fill: C.text, 'font-size': 11 }, f.svg);
      t.textContent = fmt(v);
    }
  }

  // ------------------------------------------------------------------ stacked columns (daily revenue)
  function stackedColumns(container, days, series, o) {
    clear(container);
    var legendItems = series.filter(function (s) { return days.some(function (d) { return d[s.key] > 0; }); });
    legend(container, legendItems.length ? legendItems : series);
    var f = frame(container, o.height || 250), m = { l: 46, r: 8, t: 12, b: 28 };
    var pw = f.w - m.l - m.r, ph = f.h - m.t - m.b;
    var totals = days.map(function (d) { return series.reduce(function (a, s) { return a + d[s.key]; }, 0); });
    var max = niceMax(Math.max.apply(null, totals.concat([1])) / 100);
    yAxis(f, m, max, axisNum, 4);

    var n = days.length, slot = pw / n, bw = Math.min(24, Math.max(4, slot * 0.62));
    var every = Math.max(1, Math.ceil(n / Math.floor(pw / 44)));
    var hover = svg('rect', { y: m.t, height: ph, fill: '#ffffff', opacity: 0, rx: 4 }, f.svg);

    days.forEach(function (d, i) {
      var cx = m.l + slot * i + slot / 2, x = cx - bw / 2, base = m.t + ph;
      var acc = 0, topIdx = -1;
      series.forEach(function (s, k) { if (d[s.key] > 0) topIdx = k; });
      series.forEach(function (s, k) {
        var v = d[s.key] / 100;
        if (v <= 0) return;
        var h = (v / max) * ph, y = base - ((acc + v) / max) * ph;
        acc += v;
        var hh = Math.max(h - (k === 0 ? 0 : 2), 1); // 2px surface gap between segments
        if (k === topIdx) svg('path', { d: roundedTop(x, y, bw, hh, 4), fill: s.color }, f.svg);
        else svg('rect', { x: x, y: y, width: bw, height: hh, fill: s.color }, f.svg);
      });
      if ((n - 1 - i) % every === 0) {
        var lt = svg('text', { x: cx, y: f.h - 8, 'text-anchor': 'middle', fill: C.text, 'font-size': 11 }, f.svg);
        lt.textContent = dayFmt.format(parseDay(d.date));
      }
      var hit = svg('rect', { x: m.l + slot * i, y: m.t, width: slot, height: ph, fill: 'transparent', tabindex: 0, 'data-i': i }, f.svg);
      hit.style.cursor = 'default';
      function show(ev) {
        hover.setAttribute('x', m.l + slot * i); hover.setAttribute('width', slot); hover.setAttribute('opacity', 0.06);
        var r = ev.clientX !== undefined && ev.type !== 'focus' ? ev : hit.getBoundingClientRect();
        var px = ev.type === 'focus' ? r.left + r.width / 2 : r.clientX, py = ev.type === 'focus' ? r.top : r.clientY;
        showTip(px, py, dayLong.format(parseDay(d.date)),
          series.map(function (s) { return { color: s.color, name: s.name, value: egp(d[s.key]) + ' ج.م' }; }),
          'الإجمالي: ' + egp(totals[i]) + ' ج.م');
      }
      function hide() { hover.setAttribute('opacity', 0); hideTip(); }
      hit.addEventListener('pointermove', show); hit.addEventListener('focus', show);
      hit.addEventListener('pointerleave', hide); hit.addEventListener('blur', hide);
    });
    return buildTable(['اليوم'].concat(series.map(function (s) { return s.name + ' (ج.م)'; }), ['الإجمالي (ج.م)']),
      days.map(function (d, i) {
        return [dayFmt.format(parseDay(d.date))].concat(series.map(function (s) { return egp(d[s.key]); }), [egp(totals[i])]);
      }));
  }

  // ------------------------------------------------------------------ lines (entries vs exits)
  function lines(container, days, series, o) {
    clear(container);
    legend(container, series);
    var f = frame(container, o.height || 250), m = { l: 38, r: 14, t: 12, b: 28 };
    var pw = f.w - m.l - m.r, ph = f.h - m.t - m.b, n = days.length;
    var all = [];
    series.forEach(function (s) { days.forEach(function (d) { all.push(d[s.key]); }); });
    var max = niceMax(Math.max.apply(null, all.concat([1])));
    yAxis(f, m, max, axisNum, 4);
    function X(i) { return n === 1 ? m.l + pw / 2 : m.l + (pw * i) / (n - 1); }
    function Y(v) { return m.t + ph - (v / max) * ph; }
    var every = Math.max(1, Math.ceil(n / Math.floor(pw / 46)));
    days.forEach(function (d, i) {
      if ((n - 1 - i) % every === 0) {
        var lt = svg('text', { x: X(i), y: f.h - 8, 'text-anchor': i === n - 1 ? 'end' : 'middle', fill: C.text, 'font-size': 11 }, f.svg);
        lt.textContent = dayFmt.format(parseDay(d.date));
      }
    });
    series.forEach(function (s, si) {
      var d = days.map(function (r, i) { return (i ? 'L' : 'M') + X(i) + ',' + Y(r[s.key]); }).join('');
      if (si === 0) {
        svg('path', { d: d + 'L' + X(n - 1) + ',' + (m.t + ph) + 'L' + X(0) + ',' + (m.t + ph) + 'Z', fill: s.color, opacity: 0.1 }, f.svg);
      }
      svg('path', { d: d, fill: 'none', stroke: s.color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, f.svg);
      var last = days[n - 1];
      svg('circle', { cx: X(n - 1), cy: Y(last[s.key]), r: 4, fill: s.color, stroke: C.surface, 'stroke-width': 2 }, f.svg);
    });
    var cross = svg('line', { y1: m.t, y2: m.t + ph, stroke: C.axis, 'stroke-width': 1, opacity: 0 }, f.svg);
    var dots = series.map(function (s) { return svg('circle', { r: 4, fill: s.color, stroke: C.surface, 'stroke-width': 2, opacity: 0 }, f.svg); });
    var hit = svg('rect', { x: m.l, y: m.t, width: pw, height: ph, fill: 'transparent', tabindex: 0 }, f.svg);
    var cur = n - 1;
    function at(i, px, py) {
      cur = i;
      cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('opacity', 1);
      dots.forEach(function (c, k) { c.setAttribute('cx', X(i)); c.setAttribute('cy', Y(days[i][series[k].key])); c.setAttribute('opacity', 1); });
      showTip(px, py, dayLong.format(parseDay(days[i].date)),
        series.map(function (s) { return { color: s.color, name: s.name, value: num(days[i][s.key]) }; }));
    }
    function pick(ev) {
      var rect = f.svg.getBoundingClientRect(), x = ev.clientX - rect.left - m.l;
      var i = n === 1 ? 0 : Math.round((x / pw) * (n - 1));
      at(Math.max(0, Math.min(n - 1, i)), ev.clientX, ev.clientY);
    }
    function hide() { cross.setAttribute('opacity', 0); dots.forEach(function (c) { c.setAttribute('opacity', 0); }); hideTip(); }
    hit.addEventListener('pointermove', pick); hit.addEventListener('pointerleave', hide);
    hit.addEventListener('focus', function () { var r = hit.getBoundingClientRect(); at(cur, r.left + r.width / 2, r.top); });
    hit.addEventListener('blur', hide);
    hit.addEventListener('keydown', function (e) {
      var r = hit.getBoundingClientRect();
      if (e.key === 'ArrowLeft') { at(Math.max(0, cur - 1), r.left + r.width / 2, r.top); e.preventDefault(); }
      if (e.key === 'ArrowRight') { at(Math.min(n - 1, cur + 1), r.left + r.width / 2, r.top); e.preventDefault(); }
    });
    return buildTable(['اليوم'].concat(series.map(function (s) { return s.name; })),
      days.map(function (d) { return [dayFmt.format(parseDay(d.date))].concat(series.map(function (s) { return num(d[s.key]); })); }));
  }

  // ------------------------------------------------------------------ hourly columns (emphasis on the peak hour)
  function hourly(container, counts, peak, o) {
    clear(container);
    var f = frame(container, o.height || 250), m = { l: 34, r: 8, t: 22, b: 28 };
    var pw = f.w - m.l - m.r, ph = f.h - m.t - m.b;
    var max = niceMax(Math.max.apply(null, counts.concat([1])));
    yAxis(f, m, max, axisNum, 4);
    var slot = pw / 24, bw = Math.min(24, Math.max(4, slot * 0.66));
    var hover = svg('rect', { y: m.t, height: ph, fill: '#ffffff', opacity: 0, rx: 4 }, f.svg);
    counts.forEach(function (v, h) {
      var cx = m.l + slot * h + slot / 2, bh = (v / max) * ph, isPeak = h === peak && v > 0;
      if (v > 0) svg('path', { d: roundedTop(cx - bw / 2, m.t + ph - bh, bw, bh, 4), fill: isPeak ? C.blue : C.muted }, f.svg);
      if (h % 3 === 0) {
        var lt = svg('text', { x: cx, y: f.h - 8, 'text-anchor': 'middle', fill: C.text, 'font-size': 10.5 }, f.svg);
        lt.textContent = hourLabel(h);
      }
      if (isPeak) {
        var pt = svg('text', { x: cx, y: m.t + ph - bh - 6, 'text-anchor': 'middle', fill: C.strong, 'font-size': 12, 'font-weight': 700 }, f.svg);
        pt.textContent = num(v);
      }
      var hit = svg('rect', { x: m.l + slot * h, y: m.t, width: slot, height: ph, fill: 'transparent', tabindex: 0 }, f.svg);
      function show(ev) {
        hover.setAttribute('x', m.l + slot * h); hover.setAttribute('width', slot); hover.setAttribute('opacity', 0.06);
        var r = hit.getBoundingClientRect();
        var px = ev.type === 'focus' ? r.left + r.width / 2 : ev.clientX, py = ev.type === 'focus' ? r.top : ev.clientY;
        showTip(px, py, hourLabel(h) + ' – ' + hourLabel((h + 1) % 24), [{ color: isPeak ? C.blue : C.muted, name: 'عدد الدخول', value: num(v) }]);
      }
      function hide() { hover.setAttribute('opacity', 0); hideTip(); }
      hit.addEventListener('pointermove', show); hit.addEventListener('focus', show);
      hit.addEventListener('pointerleave', hide); hit.addEventListener('blur', hide);
    });
    return buildTable(['الساعة', 'عدد الدخول'], counts.map(function (v, h) { return [hourLabel(h), num(v)]; }));
  }

  // ------------------------------------------------------------------ tall segmented bar (one whole, <= 6 parts)
  function segmented(container, parts) {
    clear(container);
    var total = parts.reduce(function (a, p) { return a + p.value; }, 0);
    if (!total) { html('p', 'viz-empty', 'لا توجد حركة دخول في الفترة المحددة', container); return null; }
    var bar = html('div', 'viz-seg', null, container);
    bar.setAttribute('role', 'img');
    bar.setAttribute('aria-label', parts.map(function (p) { return p.name + ' ' + num(p.value); }).join('، '));
    var width = bar.clientWidth || container.clientWidth || 300;
    parts.forEach(function (p) {
      if (p.value <= 0) return;
      var share = p.value / total, blk = html('div', 'viz-seg-block', null, bar);
      blk.style.flex = String(p.value) + ' 1 0';
      blk.style.background = p.color;
      blk.style.color = inkOn(p.color);
      blk.tabIndex = 0;
      if (share * width >= 54) blk.textContent = nf.format(Math.round(share * 100)) + '٪';
      function show(ev) {
        var r = blk.getBoundingClientRect();
        showTip(ev.type === 'focus' ? r.left + r.width / 2 : ev.clientX, ev.type === 'focus' ? r.top : ev.clientY,
          p.name, [{ color: p.color, name: 'عدد العربيات', value: num(p.value) }], nf.format(Math.round(share * 100)) + '٪ من الإجمالي');
      }
      blk.addEventListener('pointermove', show); blk.addEventListener('focus', show);
      blk.addEventListener('pointerleave', hideTip); blk.addEventListener('blur', hideTip);
    });
    var lg = html('div', 'viz-seg-legend', null, container);
    var tableNode = buildTable(['النوع', 'عدد العربيات', 'النسبة'], parts.map(function (p) {
      return [p.name, num(p.value), nf.format(Math.round((p.value / total) * 100)) + '٪'];
    }));
    parts.forEach(function (p) {
      var li = html('div', 'viz-seg-legend-row', null, lg);
      var sw = html('span', 'viz-swatch', null, li); sw.style.background = p.color;
      html('span', 'viz-seg-legend-name', p.name, li);
      html('span', 'viz-seg-legend-val', num(p.value), li);
    });
    return tableNode;
  }

  // ------------------------------------------------------------------ meter row
  function meter(container, o) {
    var pct = o.limit > 0 ? Math.min(100, Math.round((o.value / o.limit) * 100)) : 0;
    var status = pct >= 90 ? { c: C.crit, t: 'ممتلئ تقريباً' } : pct >= 70 ? { c: C.warn, t: 'قرب الامتلاء' } : { c: o.accent, t: 'متاح' };
    var row = html('div', 'viz-meter', null, container);
    var head = html('div', 'viz-meter-head', null, row);
    html('span', 'viz-meter-name', o.name, head);
    html('span', 'viz-meter-fig', num(o.value) + ' من ' + num(o.limit), head);
    var track = html('div', 'viz-meter-track', null, row);
    track.style.background = o.accent + '33'; // lighter step of the same hue
    track.setAttribute('role', 'progressbar');
    track.setAttribute('aria-valuenow', o.value); track.setAttribute('aria-valuemin', 0); track.setAttribute('aria-valuemax', o.limit);
    track.setAttribute('aria-label', o.name);
    var fill = html('div', 'viz-meter-fill', null, track);
    fill.style.width = pct + '%'; fill.style.background = status.c;
    var foot = html('div', 'viz-meter-foot', null, row);
    html('span', null, nf.format(pct) + '٪ مشغول', foot);
    var st = html('span', 'viz-meter-status', null, foot);
    var dot = html('span', 'viz-dot', null, st); dot.style.background = status.c;
    html('span', null, status.t, st);
  }

  // ------------------------------------------------------------------ sparkline + delta
  function sparkline(container, values, color) {
    clear(container);
    var w = Math.max(container.clientWidth, 90), h = 34, max = Math.max.apply(null, values.concat([1]));
    var s = svg('svg', { width: w, height: h, viewBox: '0 0 ' + w + ' ' + h, 'aria-hidden': 'true' }, container);
    s.style.display = 'block'; s.style.direction = 'ltr';
    var n = values.length, X = function (i) { return 4 + ((w - 8) * i) / Math.max(n - 1, 1); }, Y = function (v) { return h - 5 - (v / max) * (h - 10); };
    var d = values.map(function (v, i) { return (i ? 'L' : 'M') + X(i) + ',' + Y(v); }).join('');
    svg('path', { d: d, fill: 'none', stroke: C.muted, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, s);
    svg('circle', { cx: X(n - 1), cy: Y(values[n - 1]), r: 4, fill: color, stroke: C.surface, 'stroke-width': 2 }, s);
  }
  function delta(el, cur, prev, label) {
    clear(el);
    if (!prev) { html('span', 'viz-delta-flat', cur > 0 ? 'جديد مقارنة بـ' + label : 'بدون تغيير', el); return; }
    var pct = Math.round(((cur - prev) / prev) * 100), up = pct > 0, flat = pct === 0;
    var ic = html('span', 'viz-delta-ic', flat ? '■' : up ? '▲' : '▼', el);
    var txt = html('span', null, (flat ? '' : up ? '+' : '−') + nf.format(Math.abs(pct)) + '٪ عن ' + label, el);
    el.style.color = flat ? C.text : up ? C.good : C.bad;
    ic.style.fontSize = '10px';
  }

  // ------------------------------------------------------------------ view toggle (chart <-> table)
  function mountToggle(card, render) {
    var body = card.querySelector('[data-chart-body]');
    var btn = card.querySelector('[data-table-toggle]');
    var showTable = false, tableNode = null;
    function paint() {
      clear(body);
      var holder = html('div', 'viz-plot', null, body);
      tableNode = render(holder) || null;
      if (showTable) {
        holder.style.display = 'none';
        if (tableNode) body.appendChild(tableNode);
        else html('p', 'viz-empty', 'لا توجد بيانات', body);
      }
    }
    if (btn && !btn.__bound) {
      btn.__bound = true;
      btn.addEventListener('click', function () {
        showTable = !showTable;
        btn.textContent = showTable ? 'عرض الرسم' : 'عرض كجدول';
        btn.setAttribute('aria-pressed', showTable ? 'true' : 'false');
        paint();
      });
    }
    paint();
    return paint;
  }

  window.VizCharts = {
    C: C, TYPE: TYPE, num: num, egp: egp, duration: duration, nf: nf, nf1: nf1,
    stackedColumns: stackedColumns, lines: lines, hourly: hourly, segmented: segmented,
    meter: meter, sparkline: sparkline, delta: delta, mountToggle: mountToggle, hideTip: hideTip,
    clear: clear, html: html, hourLabel: hourLabel
  };
})();

/* Charts on TradingView Lightweight Charts (vendored, global LightweightCharts) in the theme's colours: price
   white/silver, 50-day muted gold, 200-day dashed grey, QQQ dashed grey. Full-size charts keep the library's
   attribution logo; the small sparklines in list rows leave it off (it would cover the line).

   Times: daily rows use ISO dates; intraday rows use the server's chart_time (the PT wall clock read as UTC),
   so every label is formatted in UTC here and reads as PT. Every chart is tracked so a re-render can remove the
   old ones (clearCharts) instead of leaking them. */

import { esc, money } from './util.js';

const LINE_DASHED = 2;
const live = new Set();  // {el, chart}

function css(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

const colors = () => ({
  ink: css('--ink'), ink2: css('--ink-2'), ink3: css('--ink-3'), ma50: css('--ma50'), ma200: css('--ma200'),
  up: css('--up'), down: css('--down'), acc: css('--acc'), upc: css('--upc'), dnc: css('--dnc'),
  chrome: css('--chrome'), xlabel: css('--xlabel'), font: css('--mono'),
});

/** "6:35 AM" for a chart time (PT wall clock as UTC seconds). */
function clock(t) {
  const d = new Date(t * 1000);
  const h = d.getUTCHours();
  return `${h % 12 || 12}:${String(d.getUTCMinutes()).padStart(2, '0')} ${h >= 12 ? 'PM' : 'AM'}`;
}

/** "Nov 19" for a daily chart time ("2026-11-19" or a {year, month, day} business day). */
function shortDate(t) {
  const iso = typeof t === 'string' ? t : `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`;
  return new Date(`${iso}T12:00:00Z`).toLocaleDateString('en-US', { timeZone: 'UTC', month: 'short', day: 'numeric' });
}

function track(el, chart) {
  live.add({ el, chart });
  return chart;
}

/** Removes every chart inside `root` (and any whose element has left the page). */
export function clearCharts(root = document) {
  for (const entry of [...live]) {
    if (!entry.el.isConnected || root.contains(entry.el)) {
      entry.chart.remove();
      live.delete(entry);
    }
  }
}

function baseChart(el, c, extra = {}) {
  return LightweightCharts.createChart(el, {
    autoSize: true,
    layout: { background: { color: 'transparent' }, textColor: c.ink3, fontFamily: c.font, fontSize: 11, attributionLogo: true },
    grid: { vertLines: { color: `rgba(${c.acc},.06)` }, horzLines: { color: `rgba(${c.acc},.09)` } },
    rightPriceScale: { borderVisible: false },
    timeScale: { borderVisible: false },
    crosshair: {
      mode: LightweightCharts.CrosshairMode.Normal,
      vertLine: { color: c.chrome, labelBackgroundColor: c.xlabel },
      horzLine: { color: c.chrome, labelBackgroundColor: c.xlabel },
    },
    handleScroll: false,
    handleScale: false,
    ...extra,
  });
}

/** Keeps `levels` inside the price scale, so a baseline such as the previous close stays in view. */
function including(levels) {
  return original => {
    const range = original();
    const wanted = levels.filter(v => v != null && Number.isFinite(v));
    if (!range || !wanted.length) return range;
    range.priceRange.minValue = Math.min(range.priceRange.minValue, ...wanted);
    range.priceRange.maxValue = Math.max(range.priceRange.maxValue, ...wanted);
    return range;
  };
}

function points(rows, timeOf, valueOf) {
  return rows.filter(r => valueOf(r) != null && Number.isFinite(valueOf(r))).map(r => ({ time: timeOf(r), value: valueOf(r) }));
}

/** A sparkline in a list row.
    rows: the payload's spark rows, [date, close, ma50, ma200] (daily) or [chart time, close] (intraday).
    options: {kind: 'daily' | 'intraday', averages: draw the 50- and 200-day, prevClose: dashed baseline,
    color: the price line's colour, tip: show a tooltip on hover}. Returns the chart, or null when there is too
    little to draw. */
export function spark(el, rows, options = {}) {
  const { kind = 'daily', averages = false, prevClose = null, tip = false } = options;
  if (!rows || rows.length < 2) {
    el.classList.add('flat');
    el.textContent = '—';
    return null;
  }
  const c = colors();
  const chart = track(el, LightweightCharts.createChart(el, {
    autoSize: true,
    layout: { background: { color: 'transparent' }, textColor: c.ink3, attributionLogo: false },
    grid: { vertLines: { visible: false }, horzLines: { visible: false } },
    rightPriceScale: { visible: false, scaleMargins: { top: 0.08, bottom: 0.08 } },
    leftPriceScale: { visible: false },
    timeScale: { visible: false, fixLeftEdge: true, fixRightEdge: true },
    crosshair: {
      mode: LightweightCharts.CrosshairMode.Magnet,
      vertLine: { visible: tip, color: c.chrome, labelVisible: false, style: 0, width: 1 },
      horzLine: { visible: false, labelVisible: false },
    },
    handleScroll: false,
    handleScale: false,
  }));
  const quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: tip, crosshairMarkerRadius: 2 };
  const series = [];
  const time = r => r[0];
  if (kind === 'daily' && averages) {
    series.push({ name: '200-day', color: c.ma200, s: chart.addLineSeries({ ...quiet, color: c.ma200, lineWidth: 1, lineStyle: LINE_DASHED }), data: points(rows, time, r => r[3]) });
    series.push({ name: '50-day', color: c.ma50, s: chart.addLineSeries({ ...quiet, color: c.ma50, lineWidth: 1 }), data: points(rows, time, r => r[2]) });
  }
  const color = options.color ?? (kind === 'daily' ? (averages ? c.ink : c.ink2) : c.ink2);
  const price = chart.addLineSeries({ ...quiet, color, lineWidth: averages || kind === 'intraday' ? 2 : 1,
    autoscaleInfoProvider: including([prevClose]) });
  series.push({ name: 'Price', color, s: price, data: points(rows, time, r => r[1]) });
  for (const { s, data } of series) s.setData(data);
  if (prevClose != null) {
    price.createPriceLine({ price: prevClose, color: c.ink2, lineWidth: 1, lineStyle: LINE_DASHED, axisLabelVisible: false });
  }
  chart.timeScale().fitContent();
  if (tip) sparkTip(chart, el, series, kind, prevClose);
  return chart;
}

function sparkTip(chart, el, series, kind, prevClose) {
  const box = document.getElementById('tip');
  if (!box) return;
  chart.subscribeCrosshairMove(param => {
    if (!param.time || !param.point) {
      box.style.display = 'none';
      return;
    }
    const label = kind === 'daily' ? shortDate(param.time) : clock(param.time);
    const lines = [...series].reverse()
      .map(({ name, color, s }) => [name, color, param.seriesData.get(s)?.value])
      .filter(([, , v]) => v != null)
      .map(([name, color, v]) => `<div><i style="background:${esc(color)}"></i>${esc(name)} <b class="mono">${money(v)}</b></div>`);
    box.innerHTML = `<div class="t">${esc(label)}</div>${lines.join('')}`
      + (prevClose != null ? `<div class="t">Previous close ${money(prevClose)}</div>` : '');
    box.style.display = 'block';
    const r = el.getBoundingClientRect();
    box.style.left = `${Math.min(r.left + param.point.x + 14, innerWidth - box.offsetWidth - 8)}px`;
    box.style.top = `${Math.max(4, r.top - box.offsetHeight - 6)}px`;
  });
  el.addEventListener('mouseleave', () => { box.style.display = 'none'; });
}

function legendItem(name, color, value, cls = '') {
  return `<span><i class="${cls}" style="background:${esc(color)}"></i>${esc(name)}<b>${money(value)}</b></span>`;
}

/** Six months of daily closes with the 50- and 200-day (ticker detail `daily` rows: {t, close, ma50, ma200}),
    a hover legend, and the plan's price lines ({price, title, color, style}). */
export function dailyChart(el, legendEl, rows, lines = []) {
  if (!rows || rows.length < 2) {
    el.hidden = true;
    legendEl.innerHTML = '<span class="muted">Only one day of history so far. The chart appears once there is more.</span>';
    return null;
  }
  const c = colors();
  const chart = track(el, baseChart(el, c));
  const defs = [['Price', 'close', c.ink, 0], ['50-day', 'ma50', c.ma50, 0], ['200-day', 'ma200', c.ma200, LINE_DASHED]];
  const series = defs.map(([, field, color, style]) => {
    const s = chart.addLineSeries({ color, lineWidth: 2, lineStyle: style, priceLineVisible: false, lastValueVisible: field === 'close', crosshairMarkerRadius: 3,
      ...(field === 'close' ? { autoscaleInfoProvider: including(lines.map(l => l.price)) } : {}) });
    s.setData(points(rows, r => r.t, r => r[field]));
    return s;
  });
  const last = rows[rows.length - 1];
  const paint = get => {
    legendEl.innerHTML = defs.map(([name, field, color], i) => legendItem(name, color, get(i, field), field === 'ma200' ? 'l200' : '')).join('');
  };
  paint((i, field) => last[field]);
  for (const line of lines) series[0].createPriceLine(priceLine(line, c));
  chart.subscribeCrosshairMove(p => (p.time ? paint(i => p.seriesData.get(series[i])?.value) : paint((i, field) => last[field])));
  chart.timeScale().fitContent();
  return chart;
}

function priceLine({ price, title, color, style = 0 }, c) {
  return { price, title: title ?? '', color: color ?? c.chrome, lineWidth: 1, lineStyle: style, axisLabelVisible: true };
}

/** One session's 5-minute closes against the previous close (green above, red below), with the running VWAP
    (ticker detail `intraday` rows: {t, open, high, low, close, vwap}) and the plan's price lines. */
export function intradayChart(el, legendEl, rows, prevClose, lines = []) {
  if (!rows || !rows.length) {
    el.hidden = true;
    legendEl.innerHTML = '<span class="muted">No intraday prices for this session.</span>';
    return null;
  }
  const c = colors();
  const chart = track(el, baseChart(el, c, {
    timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false, tickMarkFormatter: clock },
    localization: { timeFormatter: clock },
  }));
  let price;
  if (prevClose != null) {
    price = chart.addBaselineSeries({
      baseValue: { type: 'price', price: prevClose }, lineWidth: 2, priceLineVisible: false,
      topLineColor: c.up, topFillColor1: `rgba(${c.upc},.22)`, topFillColor2: `rgba(${c.upc},.02)`,
      bottomLineColor: c.down, bottomFillColor1: `rgba(${c.dnc},.02)`, bottomFillColor2: `rgba(${c.dnc},.22)`,
      autoscaleInfoProvider: including([prevClose, ...lines.map(l => l.price)]),
    });
    price.createPriceLine({ price: prevClose, color: c.ink2, lineWidth: 1, lineStyle: LINE_DASHED, axisLabelVisible: true, title: 'Prev close' });
  } else {
    price = chart.addLineSeries({ color: c.ink, lineWidth: 2, priceLineVisible: false, autoscaleInfoProvider: including(lines.map(l => l.price)) });
  }
  price.setData(points(rows, r => r.t, r => r.close));
  for (const line of lines) price.createPriceLine(priceLine(line, c));
  const vwap = chart.addLineSeries({ color: c.ma50, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  vwap.setData(points(rows, r => r.t, r => r.vwap));
  const last = rows[rows.length - 1];
  const lastVwap = [...rows].reverse().find(r => r.vwap != null)?.vwap ?? null;
  const paint = (t, v, w) => {
    legendEl.innerHTML = `<span>${esc(clock(t))}<b>${money(v)}</b></span>${legendItem('VWAP', c.ma50, w)}`
      + (prevClose != null ? `<span><i class="dash"></i>Previous close<b>${money(prevClose)}</b></span>` : '');
  };
  paint(last.t, last.close, lastVwap);
  chart.subscribeCrosshairMove(p => (p.time
    ? paint(p.time, p.seriesData.get(price)?.value, p.seriesData.get(vwap)?.value)
    : paint(last.t, last.close, lastVwap)));
  chart.timeScale().fitContent();
  return chart;
}

/** A moment (ISO, any offset) as a chart time: the PT wall clock read as UTC seconds, as the server's
    chart_time gives them. */
function ptChartTime(iso) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Los_Angeles', hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).formatToParts(new Date(iso)).map(p => [p.type, p.value]));
  return Date.UTC(+parts.year, +parts.month - 1, +parts.day, +parts.hour, +parts.minute, +parts.second) / 1000;
}

const WEEKDAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const SLOT_SECONDS = 300;                        // the loop's 5-minute cycle
const SESSION_MINUTES = [6 * 60 + 30, 13 * 60];  // the regular session, PT
const FULL_DAY_SLOTS = 78;

/** "Tue Nov 17, 11:25 AM" for a chart time. */
function stamp(t) {
  const d = new Date(t * 1000);
  return `${WEEKDAY[d.getUTCDay()]} ${shortDate(d.toISOString().slice(0, 10))}, ${clock(t)}`;
}

/** The equity rows split into runs at each gap_before, so no line ever bridges a gap. The regular-session
    5-minute slots inside a gap become whitespace, so the break takes room on the time axis; each gap comes
    back with its first and last slot, for the hatched band. */
function equityRuns(rows) {
  const runs = [];
  const gaps = [];
  let run = null;
  let previous = null;
  for (const row of rows) {
    const time = ptChartTime(row.t);
    if (previous != null && time <= previous) continue;  // the time axis needs strictly rising times
    if (!run || row.gap_before) {
      if (run) {
        const slots = [];
        for (let x = previous + SLOT_SECONDS; x < time; x += SLOT_SECONDS) {
          const d = new Date(x * 1000);
          const minutes = d.getUTCHours() * 60 + d.getUTCMinutes();
          const weekday = d.getUTCDay() > 0 && d.getUTCDay() < 6;
          if (weekday && minutes >= SESSION_MINUTES[0] && minutes < SESSION_MINUTES[1]) slots.push(x);
        }
        for (const x of slots) run.push({ time: x });
        if (slots.length) gaps.push({ from: slots[0], to: slots[slots.length - 1], slots: slots.length });
      }
      run = [];
      runs.push(run);
    }
    run.push({ time, row });
    previous = time;
  }
  return { runs, gaps };
}

/** Both accounts' value over time with QQQ rebased to the start (A11), from /api/accounts' `equity` rows
    ({t, rules, claude, qqq, gap_before}). lines: [{key, name, color, dashed}]. Where the PC was off or asleep
    each line breaks and a hatched band in `bandsEl` says so. Returns {mark(key, entryIso, exitIso)}, which puts
    Buy and Sell markers on one account's line, or null when there is too little to draw. */
const EVENT_VERBS = { buy: 'Bought', sell: 'Sold', short: 'Shorted', cover: 'Covered' };
const NEAR_MARKER_SECONDS = 360;  // a hover counts as on a marker within this many seconds of it

/** One line of the trade-marker note: time, what and how many at what price, the P&L of an exit, and why. */
function eventLine(e) {
  const when = stamp(ptChartTime(e.at));
  const money = v => `$${Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const pnl = e.pnl != null && (e.kind === 'sell' || e.kind === 'cover')
    ? ` <b class="${e.pnl >= 0 ? 'up' : 'down'}">${e.pnl >= 0 ? '+' : '−'}${money(Math.abs(e.pnl))}</b>` : '';
  const why = String(e.why ?? '').replace(/^[^:·]*·\s*/, '');
  return `<div class="tip-ev ${esc(e.kind)}"><span class="tip-when">${esc(when)}</span>`
    + `<span><b>${esc(EVENT_VERBS[e.kind] ?? e.kind)} ${esc(e.shares)} ${esc(e.symbol)}</b> @ ${esc(money(e.price))}${pnl}</span>`
    + (why ? `<span class="tip-why">${esc(why.length > 180 ? `${why.slice(0, 177)}…` : why)}</span>` : '') + '</div>';
}

export function equityChart(el, legendEl, bandsEl, rows, lines) {
  bandsEl.innerHTML = '';
  if (!rows || rows.length < 2) {
    el.hidden = true;
    legendEl.innerHTML = '<span class="muted">The chart appears after the accounts have traded for a while.</span>';
    return null;
  }
  el.hidden = false;
  const c = colors();
  const chart = track(el, baseChart(el, c, {
    timeScale: {
      borderVisible: false, timeVisible: true, secondsVisible: false, rightOffset: 2,
      tickMarkFormatter: (t, type) => (type < 3 ? `${WEEKDAY[new Date(t * 1000).getUTCDay()]} ${new Date(t * 1000).getUTCDate()}` : ''),
    },
    localization: { timeFormatter: stamp, priceFormatter: v => `$${(v / 1000).toFixed(1)}k` },
    rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.1, bottom: 0.08 } },
  }));
  const { runs, gaps } = equityRuns(rows);
  const value = (row, key) => (row && row[key] != null && Number.isFinite(row[key]) ? row[key] : null);
  const series = Object.fromEntries(lines.map(({ key, color, dashed }) => [key, runs.map((run, i) => {
    const s = chart.addLineSeries({ color, lineWidth: 2, lineStyle: dashed ? LINE_DASHED : 0, priceLineVisible: false,
      lastValueVisible: i === runs.length - 1, crosshairMarkerRadius: 3 });
    s.setData(run.map(p => (value(p.row, key) == null ? { time: p.time } : { time: p.time, value: value(p.row, key) })));
    return s;
  })]));
  series[lines[0].key][0].createPriceLine({ price: 100000, color: 'rgba(255,255,255,.28)', lineWidth: 1, lineStyle: 3, axisLabelVisible: false, title: 'Start $100k' });

  const last = rows[rows.length - 1];
  const paint = (when, get) => {
    legendEl.innerHTML = `<span class="muted">${esc(when)}</span>`
      + lines.map(({ key, name, color, dashed }) => legendItem(name, color, get(key), dashed ? 'dash' : '')).join('');
  };
  const latest = () => paint(stamp(ptChartTime(last.t)), key => value(last, key));
  latest();
  chart.subscribeCrosshairMove(p => (p.time
    ? paint(stamp(p.time), key => series[key].map(s => p.seriesData.get(s)?.value).find(v => v != null))
    : latest()));

  const placeBands = () => {
    if (!el.isConnected) return;
    const scale = chart.timeScale();
    const height = chart.paneSize().height;
    bandsEl.innerHTML = gaps.map(g => {
      const a = scale.timeToCoordinate(g.from);
      const b = scale.timeToCoordinate(g.to);
      if (a == null || b == null) return '';
      const step = g.slots > 1 ? (b - a) / (g.slots - 1) : 6;
      const width = b - a + step;
      const label = width >= 70 ? `<span>${g.slots >= FULL_DAY_SLOTS ? 'PC off all day' : 'PC asleep'}</span>` : '';
      return `<div class="gapband" style="left:${a - step / 2}px;width:${width}px;height:${height}px" title="${g.slots >= FULL_DAY_SLOTS ? 'PC off all day' : 'PC asleep'}">${label}</div>`;
    }).join('');
  };
  const fit = () => {
    chart.timeScale().fitContent();
    requestAnimationFrame(placeBands);
  };
  chart.timeScale().subscribeVisibleLogicalRangeChange(() => requestAnimationFrame(placeBands));
  chart.timeScale().subscribeSizeChange(fit);
  fit();

  const placeAt = iso => {  // the latest recorded point at or before the moment, with its run
    const x = ptChartTime(iso);
    let best = null;
    runs.forEach((run, i) => run.forEach(p => {
      if (p.row && p.time <= x && (!best || p.time > best.time)) best = { time: p.time, i };
    }));
    return best;
  };
  const allTimes = runs.flat().map(p => p.time);

  return {
    /** Shows only the last `days` of the curve (null: all of it). */
    range(days) {
      const scale = chart.timeScale();
      if (!days || !allTimes.length) {
        scale.fitContent();
      } else {
        const to = allTimes[allTimes.length - 1];
        const from = allTimes.find(t => t >= to - days * 86400) ?? allTimes[0];
        scale.setVisibleRange({ from, to });
      }
      requestAnimationFrame(placeBands);
    },
    /** Trade markers on `key`'s line: each event { at, kind: buy|sell|short|cover, symbol, shares, price, pnl,
        why, item }. Events at the same chart point share one marker. Hovering a marker shows what happened there;
        clicking it calls onPick(item) for the first event. */
    events(key, list, tipEl, onPick) {
      if (!series[key]) return;
      const groups = new Map();
      for (const e of list) {
        const spot = placeAt(e.at);
        if (!spot) continue;
        const id = `${spot.i}:${spot.time}`;
        if (!groups.has(id)) groups.set(id, { ...spot, events: [] });
        groups.get(id).events.push(e);
      }
      const marks = runs.map(() => []);
      const many = groups.size > 12;  // dense: markers only, the note on hover says what each is
      const up = c.up;
      const down = c.down;
      for (const g of groups.values()) {
        const exits = g.events.filter(e => e.kind === 'sell' || e.kind === 'cover');
        const entries = g.events.filter(e => e.kind === 'buy' || e.kind === 'short');
        const label = evs => (many ? '' : evs.length > 1 ? `${evs.length}` : evs[0].symbol);
        if (entries.length) {
          const short = entries.every(e => e.kind === 'short');
          marks[g.i].push({ time: g.time, position: short ? 'aboveBar' : 'belowBar', color: short ? css('--style-dip') : c.ink,
            shape: short ? 'arrowDown' : 'arrowUp', text: label(entries) });
        }
        if (exits.length) {
          const pnl = exits.reduce((s, e) => s + (e.pnl ?? 0), 0);
          marks[g.i].push({ time: g.time, position: 'aboveBar', color: pnl >= 0 ? up : down, shape: 'circle',
            text: many ? '' : `${pnl >= 0 ? '+' : '−'}$${Math.abs(Math.round(pnl)).toLocaleString('en-US')}` });
        }
      }
      marks.forEach((m, i) => series[key][i].setMarkers(m.sort((x, y) => x.time - y.time)));
      // The marker nearest the hovered point, within about one 5-minute point either side, so the note doesn't
      // need pixel-perfect aim.
      const at = time => {
        let best = null;
        for (const g of groups.values()) {
          const gap = Math.abs(g.time - time);
          if (gap <= NEAR_MARKER_SECONDS && (!best || gap < best.gap)) best = { g, gap };
        }
        return best?.g ?? null;
      };
      chart.subscribeCrosshairMove(p => {
        const g = p.time != null && p.point ? at(p.time) : null;
        if (!g || !tipEl) {
          if (tipEl) tipEl.hidden = true;
          return;
        }
        tipEl.innerHTML = g.events.map(e => eventLine(e)).join('') + '<div class="tip-foot">Click to open its decision log</div>';
        tipEl.hidden = false;
        const box = el.getBoundingClientRect();
        const w = tipEl.offsetWidth;
        tipEl.style.left = `${Math.min(Math.max(4, p.point.x + 14), box.width - w - 4)}px`;
        tipEl.style.top = `${Math.max(4, p.point.y - tipEl.offsetHeight - 12)}px`;
      });
      chart.subscribeClick(p => {
        const g = p.time != null ? at(p.time) : null;
        if (g && onPick) onPick(g.events[0].item);
      });
    },
    mark(key, entryIso, exitIso) {
      for (const list of Object.values(series)) for (const s of list) s.setMarkers([]);
      if (!series[key] || !entryIso) return;
      const color = lines.find(l => l.key === key)?.color;
      const place = iso => {  // the latest recorded point at or before the moment
        const x = ptChartTime(iso);
        let best = null;
        runs.forEach((run, i) => run.forEach(p => {
          if (p.row && p.time <= x && (!best || p.time > best.time)) best = { time: p.time, i };
        }));
        return best;
      };
      const marks = runs.map(() => []);
      const buy = place(entryIso);
      if (buy) marks[buy.i].push({ time: buy.time, position: 'belowBar', color, shape: 'arrowUp', text: 'Buy' });
      const sell = exitIso ? place(exitIso) : null;
      if (sell) marks[sell.i].push({ time: sell.time, position: 'aboveBar', color, shape: 'arrowDown', text: 'Sell' });
      marks.forEach((m, i) => series[key][i].setMarkers(m.sort((x, y) => x.time - y.time)));
    },
  };
}

/** A plan's levels as chart price lines: buy in the plan colour, stop and target dashed. A plan that isn't a go
    (skip, wait, no plan) is drawn grey; a "no buy" draws only the level it becomes a candidate above. */
export function planLines(plan, buyTitle = 'Buy') {
  if (!plan) return [];
  const short = plan.side === 'short';  // a short: sold at the entry, the stop above, covered at the target below
  if (short) buyTitle = 'Short';
  const tint = name => css(plan.status === 'ok' ? name : '--ink-3');
  const lines = [];
  const entry = plan.order === 'market' && plan.inputs?.cap != null ? plan.inputs.cap : plan.entry;
  if (entry != null) lines.push({ price: entry, title: buyTitle, color: tint('--plan-ok') });
  else if (plan.inputs?.trigger != null) lines.push({ price: plan.inputs.trigger, title: 'Candidate above', color: css('--ink-3'), style: LINE_DASHED });
  if (plan.stop != null) lines.push({ price: plan.stop, title: 'Stop', color: tint('--step-stops'), style: LINE_DASHED });
  if (plan.style === 'discount') {
    // a ladder: each tranche's level instead of one buy line; the part sale instead of a target
    lines.length = 0;
    for (const t of plan.ladder ?? []) lines.push({ price: t.level, title: `Tranche ${t.n}`, color: tint('--plan-ok') });
    if (plan.stop != null) lines.push({ price: plan.stop, title: 'Stop', color: tint('--step-stops'), style: LINE_DASHED });
    if (plan.target != null) lines.push({ price: plan.target, title: 'Sell half', color: tint('--plan-wait'), style: LINE_DASHED });
    return lines;
  }
  if (plan.target != null) lines.push({ price: plan.target, title: short ? 'Cover' : 'Target', color: tint('--plan-wait'), style: LINE_DASHED });
  return lines;
}

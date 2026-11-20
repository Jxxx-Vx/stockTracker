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
    const s = chart.addLineSeries({ color, lineWidth: 2, lineStyle: style, priceLineVisible: false, lastValueVisible: field === 'close', crosshairMarkerRadius: 3 });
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
      autoscaleInfoProvider: including([prevClose]),
    });
    price.createPriceLine({ price: prevClose, color: c.ink2, lineWidth: 1, lineStyle: LINE_DASHED, axisLabelVisible: true, title: 'Prev close' });
  } else {
    price = chart.addLineSeries({ color: c.ink, lineWidth: 2, priceLineVisible: false });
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

/** Account values over time. series: [{name, color, dashed, points: [{t, value, gap_before}]}], each point's
    `t` an ISO time as /api/accounts gives it. A line breaks before a point marked gap_before, where the PC was
    off or asleep. */
export function equityChart(el, legendEl, series) {
  if (!series?.length || series.every(s => (s.points ?? []).length < 2)) {
    el.hidden = true;
    legendEl.innerHTML = '<span class="muted">The chart appears after the accounts have traded for a while.</span>';
    return null;
  }
  const c = colors();
  const chart = track(el, baseChart(el, c, {
    timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false },
    localization: { timeFormatter: clock },
  }));
  const lines = series.map(({ color, dashed, points: rows = [] }) => {
    const s = chart.addLineSeries({ color, lineWidth: 2, lineStyle: dashed ? LINE_DASHED : 0, priceLineVisible: false, lastValueVisible: true });
    const data = [];
    rows.forEach((r, i) => {
      const time = ptChartTime(r.t);
      if (r.gap_before && i > 0) data.push({ time: time - 1 });  // whitespace: the line breaks here
      if (r.value != null && Number.isFinite(r.value)) data.push({ time, value: r.value });
    });
    s.setData(data);
    return s;
  });
  const latest = series.map(s => [...(s.points ?? [])].reverse().find(r => r.value != null)?.value ?? null);
  const paint = get => {
    legendEl.innerHTML = series.map(({ name, color, dashed }, i) => legendItem(name, color, get(i), dashed ? 'dash' : '')).join('');
  };
  paint(i => latest[i]);
  chart.subscribeCrosshairMove(p => (p.time ? paint(i => p.seriesData.get(lines[i])?.value) : paint(i => latest[i])));
  chart.timeScale().fitContent();
  return chart;
}

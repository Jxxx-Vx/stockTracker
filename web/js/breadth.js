/* Market breadth in the header: the compact part after the mood line and the popover the mood line opens.
   Everything comes from the payload's mood.breadth (tracker/breadth.py); a missing number shows "n/a". Every
   piece of text goes through esc. */

import { esc, pct } from './util.js';

const MINUS = '−';
const NA = 'n/a';
const LABEL_CLASS = { Healthy: 'b-good', Mixed: 'b-mixed', Weak: 'b-weak' };

function num(v, digits = 1) {
  return v == null || !Number.isFinite(v) ? NA : v.toFixed(digits);
}

/** A relative return in percentage points: −0.04 → "−4.0 pp". */
function pp(v) {
  if (v == null || !Number.isFinite(v)) return NA;
  const text = Math.abs(v * 100).toFixed(1);
  return `${Number(text) === 0 ? '' : v > 0 ? '+' : MINUS}${text} pp`;
}

function label(text) {
  const word = !text || text === 'Unknown' ? NA : text;
  return `<b class="b-label ${LABEL_CLASS[text] ?? 'b-na'}">${esc(word)}</b>`;
}

/** The header part: "Breadth: Weak · Narrow · 3/11 sectors > 50-day · VIX rising · term inverted". Compact keeps
    only "Breadth: Weak" (the .mood-bd details are hidden there). */
export function breadthPart(breadth) {
  if (!breadth) return '';
  const [, ...details] = (breadth.line ?? '').split(' · ');
  return `<span class="mood-b"><span class="dot">·</span><span class="mood-bk">Breadth:</span>${label(breadth.label)}`
    + (details.length ? `<span class="mood-bd">${details.map(d => `<span class="dot">·</span>${esc(d)}`).join('')}</span>` : '')
    + '</span>';
}

function sectorNames(rows, symbols, key) {
  const bySymbol = new Map((rows ?? []).map(r => [r.symbol, r]));
  const found = (symbols ?? []).map(s => {
    const row = bySymbol.get(s) ?? {};
    const value = key === 'rel_20d' ? pp(row[key]) : pct(row[key]);
    return `<span class="bp-sec"><b>${esc(s)}</b> ${esc(row.name)} <span class="mono">${esc(value)}</span></span>`;
  });
  return found.length ? found.join('') : `<span class="muted">${NA}</span>`;
}

function sectorTable(rows) {
  const known = (rows ?? []).filter(r => r.rel_20d != null);
  const missing = (rows ?? []).filter(r => r.rel_20d == null);
  const sorted = [...known.sort((a, b) => b.rel_20d - a.rel_20d), ...missing];
  if (!sorted.length) return '';
  const cell = (v, fmt) => {
    const text = fmt(v);
    const cls = v == null || !Number.isFinite(v) || text.startsWith('0.0') ? 'muted' : v > 0 ? 'up' : 'down';
    return `<span class="mono ${cls}">${esc(text)}</span>`;
  };
  const mark = r => (r.above_50 == null ? `<span class="muted">${NA}</span>` : r.above_50 ? '<span class="up">▲</span>' : '<span class="down">▼</span>');
  return `<div class="bp-table" role="table" aria-label="Sectors by 20-day strength vs the S&amp;P">
    <div class="bp-row bp-th" role="row"><span>Sector</span><span>Today</span><span>20d vs S&amp;P</span><span>50-day</span></div>
    ${sorted.map(r => `<div class="bp-row" role="row"><span><b>${esc(r.symbol)}</b> ${esc(r.name)}</span>${cell(r.change, pct)}${cell(r.rel_20d, pp)}${mark(r)}</div>`).join('')}
  </div>`;
}

/** The popover: the label and its points, the mood adjustment, every metric, the sectors and the reason lines. */
export function breadthPop(mood) {
  const b = mood?.breadth;
  if (!b) return `<div class="bp-head">Market breadth: ${NA}</div><p class="muted">No breadth data in this snapshot.</p>`;
  const part = b.participation ?? {}, small = b.small_caps ?? {}, sec = b.sectors ?? {};
  const vix = b.vix_trend ?? {}, term = b.term ?? {};
  const points = Number.isFinite(b.points) ? `${b.points > 0 ? '+' : b.points < 0 ? MINUS : ''}${Math.abs(b.points)} points` : '';
  const adjusted = mood.adjusted_by
    ? `<div class="bp-adj">Mood ${esc(mood.base_mood)} → ${esc(mood.mood)}: ${esc(mood.adjusted_by)}</div>` : '';
  const kv = (k, v) => `<div class="bp-kv"><span>${esc(k)}</span><span>${v}</span></div>`;
  const rows = [
    kv('Participation (RSP vs SPY, 20d)', `<span class="mono">${esc(pp(part.rel))}</span> ${esc(part.label ?? '')}`),
    kv('Small caps (IWM vs SPY, 20d)', `<span class="mono">${esc(pp(small.rel))}</span>`),
    kv('Sectors above 50-day', `<span class="mono">${esc(sec.above == null ? NA : `${sec.above}/${sec.total}`)}</span>`),
    kv('VIX vs 10-day average', `<span class="mono">${esc(num(vix.vix))} vs ${esc(num(vix.avg))}</span> ${esc(vix.direction ?? '')}`),
    kv('Term (VIX9D / VIX3M)', `<span class="mono">${esc(num(term.ratio, 2))}</span> ${esc(term.label ?? '')}`),
  ];
  return `<div class="bp-head">Market breadth: ${label(b.label)}<span class="muted">${esc(points)}</span></div>
    ${adjusted}
    <div class="bp-grid">${rows.join('')}</div>
    <div class="bp-ends">
      <div><span class="bp-k">Leaders today</span>${sectorNames(sec.rows, sec.leaders_today, 'change')}</div>
      <div><span class="bp-k">Laggards today</span>${sectorNames(sec.rows, sec.laggards_today, 'change')}</div>
      <div><span class="bp-k">Leaders 20d</span>${sectorNames(sec.rows, sec.leaders_20d, 'rel_20d')}</div>
      <div><span class="bp-k">Laggards 20d</span>${sectorNames(sec.rows, sec.laggards_20d, 'rel_20d')}</div>
    </div>
    ${sectorTable(sec.rows)}
    <ul class="bp-reasons">${(b.reasons ?? []).map(r => `<li>${esc(r)}</li>`).join('')}</ul>`;
}

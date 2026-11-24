/* The Day trade tab (addendum A5): every day-eligible ticker by in-play score with its badge, and the selected
   row's detail: why it is in play, the trade plan, the in-play points and gate, key levels, today's chart,
   catalyst headlines and Claude's day-trade note.

   The list comes from /api/dashboard; the detail from /api/ticker/<symbol>, fetched when a row is selected and
   again on every refresh. Every number and sentence is the server's. A clicked header sorts the list (the
   "Not enough data" rows apart), and the header's search narrows it by ticker or name (A22); the pane can remove
   its ticker.

   Compact view: each row also carries its plan line (.cplan, compact only) while styles.css hides the move, RVOL,
   range and news columns; the pane keeps the plan card, Claude's note and three catalyst headlines. */

import { searchFor, setFiltered, state } from '../app.js';
import { clearCharts, intradayChart, planLines } from './charts.js';
import { removeHtml, removeState, wireRemove } from './remove.js';
import { hasText, paintSort, sorter } from './tables.js';
import { api, changeTag, esc, headlineList, md, money, planCard, planLine, scoreBar } from './util.js';

/** A day short pick's tag: in play with a valid day short within reach (the server's day_short_picks). */
const shortPick = (data, symbol) => ((data.day_short_picks ?? []).includes(symbol)
  ? ' <span class="tag side-short" title="In play with a valid day short within reach">Short pick</span>' : '');

const $ = id => document.getElementById(id);
const BADGES = {
  'Pick': '<span class="tag tpick">Pick</span>',
  'In play': '<span class="tag inplay">In play</span>',
  'Skip': '<span class="tag pl-skip">Skip</span>',
  'Quiet': '<span class="muted">quiet</span>',
  'No plan (error)': '<span class="tag pl-error">No plan (error)</span>',
};
const POINTS = [['move', 'Move'], ['volume', 'Volume'], ['range', 'Range'], ['catalyst', 'Catalyst']];

// The latest detail payload (or the error fetching it) and the fetch in flight.
const local = { detail: null, error: null, pending: null, seq: 0 };
const removal = removeState();
// Text columns start A to Z, number columns biggest first (News: with news first).
const sort = sorter('day', { ticker: 'asc', move: 'desc', rvol: 'desc', range: 'desc', news: 'desc', score: 'desc' }, () => redrawList());
const SORT_FIELDS = { ticker: 'symbol', move: 'move', rvol: 'rvol', range: 'atr_pct', news: 'catalyst', score: 'score' };

const rowOf = (rows, symbol) => (rows ?? []).find(r => r.symbol === symbol) ?? null;
const badge = (data, symbol) => {
  const word = data.day_badges?.[symbol];
  return word ? (BADGES[word] ?? `<span class="tag s-weak">${esc(word)}</span>`) : '';
};
const ranked = data => (data.day ?? []).filter(r => r.status === 'ranked').sort((a, b) => (b.score ?? 0) - (a.score ?? 0));
const rvolText = row => (row.rvol == null ? '—' : `${row.rvol.toFixed(1)}×${row.rvol_from_yesterday ? ' (yday)' : ''}`);
const rangeText = row => (row.atr_pct == null ? '—' : `${(row.atr_pct * 100).toFixed(1)}%`);

// --- the list ---------------------------------------------------------------------------

function listRow(data, row, rank) {
  const symbol = row.symbol;
  const ticker = data.tickers?.[symbol] ?? {};
  const selected = state.selected.day === symbol;
  const open = `<div class="lrow d-cols${selected ? ' sel' : ''}" data-row="${esc(symbol)}" role="button" tabindex="0" aria-pressed="${selected}">`;
  if (rank == null) {
    return `${open}<span></span><span class="tk">${esc(symbol)}</span>`
      + `<span class="nmcell wide">${esc(ticker.tracks || ticker.name || symbol)}: ${esc(row.reason || 'not enough data')}</span></div>`;
  }
  return `${open}<span class="rank">${rank}</span><span class="tk">${esc(symbol)}</span>`
    + `<span class="nmcell">${esc(ticker.tracks || ticker.name || symbol)}</span>`
    + `<span class="num">${changeTag(row.move)}</span><span class="num">${esc(rvolText(row))}</span><span class="num">${esc(rangeText(row))}</span>`
    + `<span>${row.catalyst ? '<span class="badge">News</span>' : ''}</span><span>${scoreBar(row.score, !row.passes_gate)}</span>`
    + `<span>${badge(data, symbol)}${shortPick(data, symbol)}</span><span class="cplan c-only">${planLine(data.day_plans?.[symbol])}</span></div>`;
}

function renderList(data) {
  const all = ranked(data);
  const other = (data.day ?? []).filter(r => r.status !== 'ranked');
  const query = searchFor('day');
  const keep = rows => sort.apply(rows.filter(r => hasText(query, r.symbol, data.tickers?.[r.symbol]?.name)), (r, col) => r[SORT_FIELDS[col]]);
  const rows = keep(all);
  const others = keep(other);
  const empty = query && all.length ? 'No match.' : 'No ticker has day-trade numbers yet.';
  // The rank stays the in-play rank whatever the order shown.
  $('d-list').innerHTML = (rows.map(r => listRow(data, r, all.indexOf(r) + 1)).join('') || `<div class="aempty">${empty}</div>`)
    + (other.length ? `<div class="group">Not enough data<span>${other.length}</span></div>`
      + (others.map(r => listRow(data, r, null)).join('') || '<div class="aempty">No match.</div>') : '');
  paintSort($('d-list').closest('section'), sort.sort);
  setFiltered('day', rows.length + others.length, all.length + other.length);
}

/** Draws the list again for a new sort or search, from the top. */
function redrawList() {
  if (!state.data) return;
  renderList(state.data);
  $('d-list').scrollTop = 0;
}

function markSelected(reveal) {
  for (const row of $('d-list').querySelectorAll('[data-row]')) {
    const on = row.dataset.row === state.selected.day;
    row.classList.toggle('sel', on);
    row.setAttribute('aria-pressed', String(on));
    if (on && reveal) row.scrollIntoView({ block: 'nearest' });
  }
}

/** The first actionable pick, else the name most in play, else the top of the list. */
function defaultSymbol(data) {
  return (data.day_picks ?? [])[0] ?? (data.most_in_play ?? [])[0] ?? ranked(data)[0]?.symbol ?? (data.day ?? [])[0]?.symbol ?? null;
}

// --- the detail pane ----------------------------------------------------------------------

function paneHead(data, symbol, detail) {
  const row = rowOf(data.day, symbol) ?? {};
  const ticker = data.tickers?.[symbol] ?? {};
  const name = detail?.name ?? ticker.name ?? symbol;
  const tracks = detail?.tracks ?? ticker.tracks;
  const remove = removeHtml(data, symbol, removal);
  return `<div class="phead"><span class="tk">${esc(symbol)}</span>
    <div><div class="nm">${esc(tracks ? `${name} (${tracks})` : name)}</div><div class="nums"><span class="px">${money(row.price)}</span>${changeTag(row.move, 'chg big-chg')}</div></div>
    <div class="ptags"><div class="tagrow">${badge(data, symbol)}${shortPick(data, symbol)}</div></div><div class="spacer"></div>
    ${row.score != null ? `<div class="total"><b>${Math.round(row.score)}</b><span>in-play score</span></div>` : ''}${remove.button}</div>${remove.strip}`;
}

/** The day short beside the day plan, when it has levels (a "No short" says nothing new). */
function shortCard(d) {
  const s = d.day_short_plan;
  if (!s || s.status === 'no_buy' || s.status === 'no_plan') return '';
  return planCard(s, 'Day short', '', d.volatility);
}

function plan(data, symbol, d) {
  if (d.day_plan) return planCard(d.day_plan, 'Trade plan', '', d.volatility) + shortCard(d);
  if (data.day_badges?.[symbol] === 'No plan (error)') {
    return '<div class="plan none"><div class="sechead"><h3>Trade plan</h3></div><div class="plan-call">No plan (error)</div>'
      + '<p class="plan-rule">The plan could not be worked out from the latest prices; the next refresh tries again.</p></div>';
  }
  return '';
}

function pointsAndGate(b) {
  const rows = POINTS.map(([key, label]) => {
    const p = b.points?.[key] ?? {};
    const width = p.of ? Math.max(0, Math.min(100, (p.got ?? 0) / p.of * 100)) : 0;
    return `<div class="pts-row"><span>${esc(label)}</span><div class="meter"><span style="width:${width.toFixed(1)}%"></span></div>`
      + `<span class="num">${p.got == null ? '—' : Math.round(p.got)} / ${esc(p.of ?? '—')}</span></div>`;
  }).join('');
  const g = b.gate ?? {};
  const test = (ok, text) => `<div><span class="${ok ? 'up' : 'muted'}">${ok ? '✓' : '✗'}</span> ${esc(text)}</div>`;
  return `<div><div class="sechead"><h3>In-play score</h3><span class="formula">points out of 100</span></div>${rows}
    <div class="gate">${test(g.move_ok, g.move_text)}${test(g.volume_ok, g.volume_text)}<div class="gate-sum">${esc(g.text)}</div></div></div>`;
}

function keyLevels(levels) {
  const l = levels ?? {};
  const cell = (label, v) => `<div><span>${esc(label)}</span><b>${money(v)}</b></div>`;
  return `<div><div class="sechead"><h3>Key levels</h3><span class="formula">from the session's 5-minute prices</span></div>
    <div class="levels">${cell('Previous close', l.prev_close)}${cell('Open', l.open)}${cell('Last', l.last)}`
    + `${cell('High', l.high)}${cell('Low', l.low)}${cell('VWAP', l.vwap)}</div></div>`;
}

function paneBody(data, symbol, d) {
  const b = d.day_breakdown;
  let body = `<p class="why c-hide">${esc(b ? b.why : (rowOf(data.day, symbol)?.reason || 'No day-trade numbers yet.'))}</p>`;
  body += plan(data, symbol, d);
  if (b) body += `<div class="split even c-hide">${pointsAndGate(b)}${keyLevels(d.levels)}</div>`;
  body += '<div class="c-hide"><div class="sechead"><h3>Today</h3><span class="sub">5-minute prices, PT</span><div class="legend" id="d-leg"></div></div><div class="chart" id="d-chart"></div></div>';
  body += `<div class="split even cs"><div><div class="sechead"><h3>Catalyst headlines</h3><div class="spacer"></div>`
    + `<button class="symlink" type="button" data-go="news" data-sym="${esc(symbol)}">All ${esc(symbol)} news</button></div>${headlineList(d.catalysts, data.now)}</div>`
    + `<div><div class="sechead"><h3>Claude's day-trade note</h3></div><div class="case">`
    + `${d.notes?.day ? `<div class="prose">${md(d.notes.day)}</div>` : '<p class="muted">Not researched yet.</p>'}</div></div></div>`;
  return body;
}

/** Draws the pane for the selected row from the latest detail. The pane's scroll position holds while the same
    row is redrawn; a new row starts at the top. */
function drawPane() {
  const data = state.data;
  const pane = $('d-pane');
  const symbol = state.selected.day;
  if (!data || !pane) return;
  const top = pane.dataset.key === symbol ? ($('d-body')?.scrollTop ?? 0) : 0;
  if (removal.symbol && removal.symbol !== symbol) Object.assign(removal, removeState());
  clearCharts(pane);
  pane.dataset.key = symbol ?? '';
  if (!symbol) {
    pane.innerHTML = '<div class="pbody"><p class="muted">Nothing to show yet.</p></div>';
    return;
  }
  const detail = local.detail?.symbol === symbol ? local.detail : null;
  const failed = local.error?.symbol === symbol;
  let body;
  if (failed) body = `<p class="why warn">Couldn't load ${esc(symbol)}: ${esc(local.error.message)}</p>`;
  else if (!detail) body = '<p class="muted">Loading…</p>';
  else body = paneBody(data, symbol, detail);
  pane.innerHTML = `${paneHead(data, symbol, detail)}<div class="pbody scroll" id="d-body">${body}</div>`;
  if (detail && !failed) {
    intradayChart($('d-chart'), $('d-leg'), detail.intraday, detail.levels?.prev_close ?? null, planLines(detail.day_plan));
  }
  $('d-body').scrollTop = top;
}

async function loadDetail(symbol) {
  if (!symbol || local.pending === symbol) return;
  local.pending = symbol;
  const seq = ++local.seq;
  let detail = null;
  let error = null;
  try {
    detail = await api(`/api/ticker/${encodeURIComponent(symbol)}`);
  } catch (e) {
    error = { symbol, message: e.message };
  }
  if (seq !== local.seq) return;  // a later selection owns the pane
  local.pending = null;
  local.detail = detail;
  local.error = error;
  if (state.tab === 'day' && state.selected.day === symbol) drawPane();
}

// --- the tab ------------------------------------------------------------------------------

function render(data) {
  if (!(data.day ?? []).some(r => r.symbol === state.selected.day)) state.selected.day = defaultSymbol(data);
  renderList(data);
  drawPane();
  local.pending = null;  // a refresh always asks again
  loadDetail(state.selected.day);
}

function select(symbol) {
  if (!state.data || !symbol) return;
  const changed = state.selected.day !== symbol;
  state.selected.day = symbol;
  markSelected(true);
  if (changed || local.detail?.symbol !== symbol) drawPane();
  loadDetail(symbol);
}

$('d-list').closest('section').addEventListener('click', event => sort.click(event));
wireRemove($('d-pane'), removal, drawPane);
$('d-list').addEventListener('click', event => {
  const row = event.target.closest('[data-row]');
  if (row) select(row.dataset.row);
});
$('d-list').addEventListener('keydown', event => {
  const row = event.target.closest('[data-row]');
  if (row && (event.key === 'Enter' || event.key === ' ')) {
    event.preventDefault();
    select(row.dataset.row);
  }
});

/** Draws the list again for the header's search. */
function filter() {
  if (state.data) renderList(state.data);
}

export default { render, select, filter };

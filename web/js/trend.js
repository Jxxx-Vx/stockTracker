/* The Trend tab (addendum A5, A21): every ticker grouped as picks, on deck, dip buys, downtrend and not ranked,
   with the selected row's detail on the right: its plan card, score breakdown, 6-month chart, Claude's case and
   headlines. A dip-buy row shows the dip plan and the dip score instead.

   The list comes from /api/dashboard; the detail from /api/ticker/<symbol>, fetched when a row is selected and
   again on every refresh. Every number and sentence is the server's. A clicked header sorts the rows within each
   group, and the header's search narrows them by ticker or name (A22); the pane can remove its ticker.

   Compact view: each row also carries its plan line (.cplan, compact only) while styles.css hides the name, price
   and move; the pane keeps the plan card, Claude's case and three headlines (the breakdown and chart are hidden). */

import { searchFor, setFiltered, state } from '../app.js';
import { clearCharts, dailyChart, planLines } from './charts.js';
import { removeHtml, removeState, wireRemove } from './remove.js';
import { hasText, paintSort, sorter } from './tables.js';
import {
  api, changeTag, esc, headlineList, md, money, pct, planCard, planLine, scoreBar, setupTag,
} from './util.js';

const $ = id => document.getElementById(id);
const MAIN = 'main';
const DIP = 'dip';
const NONE_TODAY = '<div class="aempty">None today.</div>';
const NO_MATCH = '<div class="aempty">No match.</div>';

// The selected row's group, the latest detail payload (or the error fetching it) and the fetch in flight.
const local = { group: MAIN, detail: null, error: null, pending: null, seq: 0 };
const removal = removeState();
// Text columns start A to Z, number columns biggest first.
const sort = sorter('trend', { ticker: 'asc', score: 'desc', price: 'desc', move: 'desc', setup: 'asc' }, () => redrawList());

const rowOf = (rows, symbol) => (rows ?? []).find(r => r.symbol === symbol) ?? null;
const nameOf = (data, symbol) => data.tickers?.[symbol]?.name ?? symbol;
const ticks = n => (n == null || !Number.isFinite(n) ? '—' : String(Math.round(n)));

/** The latest price and today's move: the day row's (it includes pre-market and after hours), else the trend
    row's last close. */
function quote(data, symbol) {
  const day = rowOf(data.day, symbol);
  return { price: day?.price ?? rowOf(data.trend, symbol)?.price ?? null, move: day?.move ?? null };
}

function groups(data) {
  const trend = data.trend ?? [];
  const ranked = trend.filter(r => r.status === 'ranked');
  const deck = new Set(data.on_deck ?? []);
  return {
    ranked,
    picks: ranked.filter(r => r.passes_gate),
    deck: (data.on_deck ?? []).map(s => rowOf(trend, s)).filter(Boolean),
    dips: (data.dip_picks ?? []).map(s => rowOf(data.dip, s)).filter(Boolean),
    rest: ranked.filter(r => !r.passes_gate && !deck.has(r.symbol)),
    unranked: trend.filter(r => r.status !== 'ranked'),
  };
}

const isMainPick = (data, symbol) => Boolean(rowOf(data.trend, symbol)?.passes_gate) || (data.on_deck ?? []).includes(symbol);
const isDip = (data, symbol) => (data.dip_picks ?? []).includes(symbol);

/** "needs +3.5% to clear its 200-day ($326.79)", from the row's `need` (on-deck rows only). */
function needLine(need) {
  if (!need || need.pct == null) return '';
  if (need.pct <= 0) return `${pct(-need.pct)} above its 200-day (${money(need.ma200)})`;
  return `needs ${pct(need.pct)} to clear its 200-day (${money(need.ma200)})`;
}

// --- the list ---------------------------------------------------------------------------

function listRow(data, row, group, rank, note = '') {
  const symbol = row.symbol;
  const ticker = data.tickers?.[symbol] ?? {};
  const { price, move } = quote(data, symbol);
  const selected = state.selected.trend === symbol && local.group === group;
  let score;
  let tag;
  if (group === DIP) {
    score = scoreBar(row.score);
    tag = `<span class="tag dip">${esc(row.tag || 'against the trend')}</span>`;
  } else {
    score = row.total != null ? scoreBar(row.total, !row.passes_gate) : '';
    tag = setupTag(symbol, data) || `<span class="muted">${esc(row.reason)}</span>`;
  }
  const plan = group === DIP ? data.dip_plans?.[symbol] : data.trend_plans?.[symbol];
  return `<div class="lrow t-cols${selected ? ' sel' : ''}" data-row="${esc(symbol)}" data-group="${group}" role="button" tabindex="0" aria-pressed="${selected}">`
    + `<span class="rank">${rank ?? ''}</span><span class="tk">${esc(symbol)}</span>`
    + `<span class="nmcell">${esc(ticker.name ?? symbol)}${ticker.tracks ? `, ${esc(ticker.tracks)}` : ''}</span>`
    + `<span>${score}</span><span class="num">${money(price)}</span><span class="num">${changeTag(move)}</span><span class="setup">${tag}</span><span class="cplan c-only">${planLine(plan)}</span></div>`
    + (note ? `<div class="lnote">${esc(note)}</div>` : '');
}

/** A row's value in a sort column, as the payload gives it: a dip row's score is its dip score. */
function sortValue(data, row, group, col) {
  if (col === 'ticker') return row.symbol;
  if (col === 'score') return group === DIP ? row.score : row.total;
  if (col === 'price') return quote(data, row.symbol).price;
  if (col === 'move') return quote(data, row.symbol).move;
  return group === DIP ? (row.tag || 'against the trend') : row.setup;  // setup
}

function renderList(data) {
  const g = groups(data);
  const query = searchFor('trend');
  const counts = { shown: 0, total: 0 };
  const rank = row => g.ranked.indexOf(row) + 1 || null;
  // Each group keeps its place; the search and the sort apply to the rows inside it.
  const rowsOf = (rows, group, draw) => {
    counts.total += rows.length;
    const kept = rows.filter(r => hasText(query, r.symbol, nameOf(data, r.symbol)));
    counts.shown += kept.length;
    return sort.apply(kept, (r, col) => sortValue(data, r, group, col)).map(draw).join('') || (query && rows.length ? NO_MATCH : NONE_TODAY);
  };
  const section = (title, count, rows) => `<div class="group">${esc(title)}<span>${esc(count)}</span></div>${rows}`;
  $('t-list').innerHTML = [
    section('Picks: passing the 200-day filter', `${g.picks.length} of ${g.ranked.length}`,
      rowsOf(g.picks, MAIN, r => listRow(data, r, MAIN, rank(r)))),
    section('On deck: close to passing', g.deck.length,
      rowsOf(g.deck, MAIN, r => listRow(data, r, MAIN, rank(r), needLine(r.need)))),
    section('Dip buys: against the trend', g.dips.length,
      rowsOf(g.dips, DIP, r => listRow(data, r, DIP, null, r.reason))),
    section('Downtrend or breaking down', g.rest.length, rowsOf(g.rest, MAIN, r => listRow(data, r, MAIN, rank(r)))),
    section('Not ranked for trend', g.unranked.length, rowsOf(g.unranked, MAIN, r => listRow(data, r, MAIN, null))),
  ].join('');
  paintSort($('t-list').closest('section'), sort.sort);
  setFiltered('trend', counts.shown, counts.total);
}

/** Draws the list again for a new sort or search, from the top. */
function redrawList() {
  if (!state.data) return;
  renderList(state.data);
  $('t-list').scrollTop = 0;
}

function markSelected(reveal) {
  for (const row of $('t-list').querySelectorAll('[data-row]')) {
    const on = row.dataset.row === state.selected.trend && row.dataset.group === local.group;
    row.classList.toggle('sel', on);
    row.setAttribute('aria-pressed', String(on));
    if (on && reveal) row.scrollIntoView({ block: 'nearest' });
  }
}

/** The first pick, else the first ranked name, else the first row. */
function defaultSymbol(data) {
  const g = groups(data);
  return (g.picks[0] ?? g.deck[0] ?? g.ranked[0] ?? g.dips[0] ?? (data.trend ?? [])[0])?.symbol ?? null;
}

// --- the detail pane ----------------------------------------------------------------------

function paneHead(data, symbol, detail) {
  const row = rowOf(data.trend, symbol) ?? {};
  const dip = rowOf(data.dip, symbol);
  const { price, move } = quote(data, symbol);
  const onDeck = (data.on_deck ?? []).includes(symbol);
  const tags = [
    row.passes_gate ? '<span class="tag tpick">Pick</span>' : '',
    setupTag(symbol, data),
    isDip(data, symbol) ? `<span class="tag dip">${esc(dip?.tag || 'against the trend')}</span>` : '',
  ].filter(Boolean).join(' ');
  const notes = [
    onDeck && row.need ? `<div class="kv">${esc(needLine(row.need))}</div>` : '',
    ...(row.flags ?? []).map(f => `<div class="flag">⚠ ${esc(f)}</div>`),
  ].join('');
  const total = local.group === DIP
    ? (dip?.score != null ? `<div class="total"><b>${ticks(dip.score)}</b><span>dip score</span></div>` : '')
    : (row.total != null ? `<div class="total"><b>${ticks(row.total)}</b><span>trend score</span></div>` : '');
  const name = detail?.name ?? nameOf(data, symbol);
  const remove = removeHtml(data, symbol, removal);
  return `<div class="phead"><span class="tk">${esc(symbol)}</span>
    <div><div class="nm">${esc(name)}</div><div class="nums"><span class="px">${money(price)}</span>${changeTag(move, 'chg big-chg')}</div></div>
    <div class="ptags"><div class="tagrow">${tags}</div>${notes}</div><div class="spacer"></div>${total}${remove.button}</div>${remove.strip}`;
}

function trendCards(data, symbol, b) {
  const row = rowOf(data.trend, symbol) ?? {};
  const top = (title, v) => `<div class="ctop"><h3>${esc(title)}</h3><b>${ticks(v)}</b><span class="muted">/ 100</span></div>`
    + `<div class="meter"><span style="width:${Math.max(0, Math.min(100, v ?? 0)).toFixed(1)}%"></span></div>`;
  const checks = (b.checks ?? []).map(c => `<li><span class="${c.ok ? 'y' : 'n'}">${c.ok ? '✓' : '✗'}</span>`
    + `<span>${esc(c.label)}</span><span class="pts">${ticks(c.points)}/${ticks(c.of)}</span></li>`).join('');
  const m = b.momentum ?? {};
  const s = b.strength ?? {};
  const n = b.sentiment ?? {};
  return `<div class="c-hide"><div class="sechead"><h3>Score breakdown</h3><span class="formula">Score = ${esc(b.formula)}</span></div>
    <div class="cards four">
      <div class="card">${top('Trend', row.trend)}<ul>${checks}</ul></div>
      <div class="card">${top('Momentum', row.momentum)}<p>3-month return <b class="mono">${pct(m.ret_3m)}</b><br>6-month return <b class="mono">${pct(m.ret_6m)}</b><br>`
    + `Rank <b class="mono">${esc(m.rank ?? '—')}</b> of ${esc(m.of ?? '—')} (1 is best)</p></div>
      <div class="card">${top('Strength vs Nasdaq', row.strength ?? s.points)}<p>Its average return <b class="mono">${pct(s.stock)}</b><br>`
    + `Nasdaq's <b class="mono">${pct(s.nasdaq)}</b><br>Gap <b class="mono">${pct(s.gap)}</b> · <b class="mono">${ticks(s.points)}</b> points</p></div>
      <div class="card">${top('Sentiment', row.sentiment ?? n.points)}<p><b class="mono">${esc(n.count ?? 0)}</b> headlines in the last 72 hours read as <b>${esc(n.word ?? '—')}</b>.</p></div>
    </div></div>`;
}

function dipBreakdown(b) {
  if (!b) return '';
  const points = (b.points ?? []).map(p => `<div class="pts-row"><span>${esc(p.label)}</span>`
    + `<div class="meter"><span style="width:${p.of ? Math.max(0, Math.min(100, (p.got ?? 0) / p.of * 100)).toFixed(1) : 0}%"></span></div>`
    + `<span class="num">${esc(p.got == null ? '—' : Number(p.got.toFixed(1)))} / ${esc(p.of)}</span></div>`).join('');
  const checks = (b.checks ?? []).map(c => `<div><span class="${c.ok ? 'up' : 'muted'}">${c.ok ? '✓' : '✗'}</span> `
    + `<b>${esc(c.label)}</b>: ${esc(c.text)}</div>`).join('');
  return `<div class="c-hide"><div class="sechead"><h3>Dip score breakdown</h3>${b.formula ? `<span class="formula">Score = ${esc(b.formula)}</span>` : ''}</div>
    <div class="split even"><div class="dippts">${points}</div><div class="gate dipchecks">${checks}</div></div></div>`;
}

function claudesCase(note) {
  return `<div><div class="sechead"><h3>Claude's case</h3></div>`
    + `<div class="case">${note ? `<div class="prose">${md(note)}</div>` : '<p class="muted">Not researched yet.</p>'}</div></div>`;
}

function headlines(data, symbol, rows) {
  return `<div><div class="sechead"><h3>Headlines</h3><span class="sub">key ones first; each opens in a new tab</span><div class="spacer"></div>`
    + `<button class="symlink" type="button" data-go="news" data-sym="${esc(symbol)}">All ${esc(symbol)} news</button></div>`
    + `${headlineList(rows, data.now)}</div>`;
}

function notRanked(data, symbol) {
  const row = rowOf(data.trend, symbol) ?? {};
  const ticker = data.tickers?.[symbol] ?? {};
  if (row.status === 'leveraged' || ticker.kind === 'leveraged') {
    return `<p class="why">Not ranked for trend: a leveraged fund${ticker.tracks ? ` (${esc(ticker.tracks)})` : ''} is for day trades only. `
      + `<button class="symlink" type="button" data-go="day" data-sym="${esc(symbol)}">Open it on the Day trade tab</button></p>`;
  }
  return `<p class="why">Not ranked for trend: ${esc(row.reason || 'no data')}.</p>`;
}

function paneBody(data, symbol, d) {
  const chart = `<div class="c-hide"><div class="sechead"><h3>6 months</h3><div class="legend" id="t-leg"></div></div><div class="chart" id="t-chart"></div></div>`;
  let body = '';
  if (local.group === DIP) {
    const days = d.dip_plan?.inputs?.time_stop_days;
    const timeStop = days != null ? `<p class="plan-rule">Sold after ${esc(days)} trading days if neither hits.</p>` : '';
    body += planCard(d.dip_plan, 'Dip plan', timeStop);
    if (isMainPick(data, symbol)) body += planCard(d.trend_plan, 'Trend plan');
    body += dipBreakdown(d.dip_breakdown);
  } else {
    body += d.trend_plan ? planCard(d.trend_plan) : notRanked(data, symbol);
    if (d.trend_breakdown) body += trendCards(data, symbol, d.trend_breakdown);
  }
  body += `<div class="split cs">${chart}${claudesCase(d.notes?.trend)}</div>`;
  body += headlines(data, symbol, d.headlines);
  return body;
}

/** Draws the pane for the selected row from the latest detail. The pane's scroll position holds while the same
    row is redrawn; a new row starts at the top. */
function drawPane() {
  const data = state.data;
  const pane = $('t-pane');
  const symbol = state.selected.trend;
  if (!data || !pane) return;
  const key = `${local.group}:${symbol}`;
  const top = pane.dataset.key === key ? ($('t-body')?.scrollTop ?? 0) : 0;
  if (removal.symbol && removal.symbol !== symbol) Object.assign(removal, removeState());
  clearCharts(pane);
  pane.dataset.key = key;
  if (!symbol) {
    pane.innerHTML = '<div class="pbody"><p class="muted">Nothing to show yet.</p></div>';
    return;
  }
  const detail = local.detail?.symbol === symbol ? local.detail : null;
  let body;
  if (local.error?.symbol === symbol) body = `<p class="why warn">Couldn't load ${esc(symbol)}: ${esc(local.error.message)}</p>`;
  else if (!detail) body = '<p class="muted">Loading…</p>';
  else body = paneBody(data, symbol, detail);
  pane.innerHTML = `${paneHead(data, symbol, detail)}<div class="pbody scroll" id="t-body">${body}</div>`;
  if (detail && !(local.error?.symbol === symbol)) {
    const plan = local.group === DIP ? detail.dip_plan : detail.trend_plan;
    dailyChart($('t-chart'), $('t-leg'), detail.daily, planLines(plan));
  }
  $('t-body').scrollTop = top;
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
  if (state.tab === 'trend' && state.selected.trend === symbol) drawPane();
}

// --- the tab ------------------------------------------------------------------------------

function render(data) {
  const symbol = state.selected.trend;
  const listed = (data.trend ?? []).some(r => r.symbol === symbol) || isDip(data, symbol);
  if (!symbol || !listed) {
    state.selected.trend = defaultSymbol(data);
    local.group = MAIN;
  }
  if (local.group === DIP && !isDip(data, state.selected.trend)) local.group = MAIN;
  renderList(data);
  drawPane();
  local.pending = null;  // a refresh always asks again
  loadDetail(state.selected.trend);
}

/** Selects `symbol`; `view` "dip" picks its dip-buy row. Without a view a ticker that is only a dip buy opens as
    one, and any other as its main row. */
function select(symbol, view) {
  const data = state.data;
  if (!data || !symbol) return;
  const group = view === DIP || (view == null && isDip(data, symbol) && !isMainPick(data, symbol)) ? DIP : MAIN;
  const changed = state.selected.trend !== symbol || local.group !== group;
  state.selected.trend = symbol;
  local.group = group;
  markSelected(true);
  if (changed || local.detail?.symbol !== symbol) drawPane();
  loadDetail(symbol);
}

function choose(row) {
  select(row.dataset.row, row.dataset.group);
}

$('t-list').closest('section').addEventListener('click', event => sort.click(event));
wireRemove($('t-pane'), removal, drawPane);
$('t-list').addEventListener('click', event => {
  const row = event.target.closest('[data-row]');
  if (row) choose(row);
});
$('t-list').addEventListener('keydown', event => {
  const row = event.target.closest('[data-row]');
  if (row && (event.key === 'Enter' || event.key === ' ')) {
    event.preventDefault();
    choose(row);
  }
});

/** Draws the list again for the header's search. */
function filter() {
  if (state.data) renderList(state.data);
}

export default { render, select, filter };

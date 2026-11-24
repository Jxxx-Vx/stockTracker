/* The Trend tab (addendum A5, A21): every ranked name in one list by its Best buys score (the combined ranking:
   trend, value, quality, analysts, resilience, news), its setup tag the grouping cue; then dip buys and the names
   not ranked. The selected row's detail is on the right: "Why it's ranked here" (each component's score, weight,
   points and reasons, the trend checks inside the Trend card), its plan card, 6-month chart, Claude's case and
   headlines. A dip-buy row shows the dip plan and the dip score instead.

   The list comes from /api/dashboard; the detail from /api/ticker/<symbol>, fetched when a row is selected and
   again on every refresh. Every number and sentence is the server's. A clicked header sorts the rows within each
   group (the default order is Best buys, best first), and the header's search narrows them by ticker or name
   (A22); the pane can remove its ticker.

   Compact view: each row also carries its plan line (.cplan, compact only) while styles.css hides the name, price
   and move; the pane keeps the Best buys total with its top two reasons, the plan card, Claude's case and three
   headlines (the breakdown and chart are hidden). */

import { searchFor, setFiltered, state } from '../app.js';
import { clearCharts, dailyChart, planLines } from './charts.js';
import { removeHtml, removeState, wireRemove } from './remove.js';
import { hasText, paintSort, sorter, sortRows } from './tables.js';
import {
  api, bestPlan, changeTag, esc, headlineList, md, money, pct, planCard, planLine, PLAN_TITLES, scoreBar, setupTag,
} from './util.js';

const $ = id => document.getElementById(id);
const MAIN = 'main';
const DIP = 'dip';
const NONE_TODAY = '<div class="aempty">None today.</div>';
const NO_MATCH = '<div class="aempty">No match.</div>';

// The selected row's group, the latest detail payload (or the error fetching it) and the fetch in flight.
const local = { group: MAIN, detail: null, error: null, pending: null, seq: 0 };
const removal = removeState();
// Text columns start A to Z, number columns biggest first. No sort chosen is the Best buys order.
const sort = sorter('trend', { ticker: 'asc', best: 'desc', trend: 'desc', price: 'desc', move: 'desc', setup: 'asc' }, () => redrawList());

const rowOf = (rows, symbol) => (rows ?? []).find(r => r.symbol === symbol) ?? null;
const nameOf = (data, symbol) => data.tickers?.[symbol]?.name ?? symbol;
const ticks = n => (n == null || !Number.isFinite(n) ? '—' : String(Math.round(n)));

/** The latest price and today's move: the day row's (it includes pre-market and after hours), else the trend
    row's last close. */
function quote(data, symbol) {
  const day = rowOf(data.day, symbol);
  return { price: day?.price ?? rowOf(data.trend, symbol)?.price ?? null, move: day?.move ?? null };
}

const bestTotal = row => row?.best?.total ?? null;

/** The ranked rows by Best buys total, best first (rows without one last, in the server's order); the dip buys;
    and the rest. Display order only: every total is the server's. */
function groups(data) {
  const trend = data.trend ?? [];
  const ranked = trend.filter(r => r.status === 'ranked');
  return {
    best: sortRows(ranked, { col: 'best', dir: 'desc' }, bestTotal),
    dips: (data.dip_picks ?? []).map(s => rowOf(data.dip, s)).filter(Boolean),
    unranked: trend.filter(r => r.status !== 'ranked'),
  };
}

const isMainPick = (data, symbol) => Boolean(rowOf(data.trend, symbol)?.passes_gate)
  || (data.on_deck ?? []).includes(symbol) || (data.best_picks ?? []).includes(symbol);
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
    const best = bestTotal(row);
    score = best != null ? scoreBar(best) : (row.status === 'ranked' ? '<span class="muted">n/a</span>' : '');
    tag = setupTag(symbol, data) || `<span class="muted">${esc(row.reason)}</span>`;
  }
  const plan = group === DIP ? data.dip_plans?.[symbol] : bestPlan(data, symbol).plan;
  const trendRow = group === DIP ? rowOf(data.trend, symbol) : row;
  return `<div class="lrow t-cols${selected ? ' sel' : ''}" data-row="${esc(symbol)}" data-group="${group}" role="button" tabindex="0" aria-pressed="${selected}">`
    + `<span class="rank">${rank ?? ''}</span><span class="tk">${esc(symbol)}</span>`
    + `<span class="nmcell">${esc(ticker.name ?? symbol)}${ticker.tracks ? `, ${esc(ticker.tracks)}` : ''}</span>`
    + `<span>${score}</span><span class="num tscore">${ticks(trendRow?.total)}</span><span class="num">${money(price)}</span><span class="num">${changeTag(move)}</span><span class="setup">${tag}</span><span class="cplan c-only">${planLine(plan)}</span></div>`
    + (note ? `<div class="lnote">${esc(note)}</div>` : '');
}

/** A row's value in a sort column, as the payload gives it: a dip row's score is its dip score. */
function sortValue(data, row, group, col) {
  if (col === 'ticker') return row.symbol;
  if (col === 'best') return group === DIP ? row.score : bestTotal(row);
  if (col === 'trend') return (group === DIP ? rowOf(data.trend, row.symbol) : row)?.total ?? null;
  if (col === 'price') return quote(data, row.symbol).price;
  if (col === 'move') return quote(data, row.symbol).move;
  return group === DIP ? (row.tag || 'against the trend') : row.setup;  // setup
}

function renderList(data) {
  const g = groups(data);
  const query = searchFor('trend');
  const counts = { shown: 0, total: 0 };
  const rank = row => (bestTotal(row) != null ? g.best.indexOf(row) + 1 || null : null);
  const deck = new Set(data.on_deck ?? []);
  // Each group keeps its place; the search and the sort apply to the rows inside it.
  const rowsOf = (rows, group, draw) => {
    counts.total += rows.length;
    const kept = rows.filter(r => hasText(query, r.symbol, nameOf(data, r.symbol)));
    counts.shown += kept.length;
    return sort.apply(kept, (r, col) => sortValue(data, r, group, col)).map(draw).join('') || (query && rows.length ? NO_MATCH : NONE_TODAY);
  };
  const section = (title, count, rows) => `<div class="group">${esc(title)}<span>${esc(count)}</span></div>${rows}`;
  $('t-list').innerHTML = [
    section('Best buys: trend, value, quality, analysts, resilience, news', `${g.best.length} ranked`,
      rowsOf(g.best, MAIN, r => listRow(data, r, MAIN, rank(r), deck.has(r.symbol) ? needLine(r.need) : ''))),
    section('Dip buys: against the trend', g.dips.length,
      rowsOf(g.dips, DIP, r => listRow(data, r, DIP, null, r.reason))),
    section('Not ranked', g.unranked.length, rowsOf(g.unranked, MAIN, r => listRow(data, r, MAIN, null))),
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

/** The top Best buys name, else the first dip buy, else the first row. */
function defaultSymbol(data) {
  const g = groups(data);
  return (g.best[0] ?? g.dips[0] ?? (data.trend ?? [])[0])?.symbol ?? null;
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
  let total = '';
  if (local.group === DIP) {
    if (dip?.score != null) total = `<div class="total"><b>${ticks(dip.score)}</b><span>dip score</span></div>`;
  } else if (row.status === 'ranked') {
    const best = bestTotal(row);
    total = `<div class="total minor"><b>${ticks(row.total)}</b><span>trend score</span></div>`
      + `<div class="total"><b>${best == null ? 'n/a' : ticks(best)}</b><span>best buys</span></div>`;
  }
  const name = detail?.name ?? nameOf(data, symbol);
  const remove = removeHtml(data, symbol, removal);
  return `<div class="phead"><span class="tk">${esc(symbol)}</span>
    <div><div class="nm">${esc(name)}</div><div class="nums"><span class="px">${money(price)}</span>${changeTag(move, 'chg big-chg')}</div></div>
    <div class="ptags"><div class="tagrow">${tags}</div>${notes}</div><div class="spacer"></div>${total}${remove.button}</div>${remove.strip}`;
}

const pts = v => (v == null || !Number.isFinite(v) ? '—' : v.toFixed(1));
const pctOf = v => `${Math.round((v ?? 0) * 100)}%`;
const meter = v => `<div class="meter"><span style="width:${Math.max(0, Math.min(100, v ?? 0)).toFixed(1)}%"></span></div>`;

/** The trend score's own breakdown, inside the Trend card: its formula, the four checks, and momentum, strength
    and sentiment a line each. */
function trendDetail(row, b) {
  if (!b) return '';
  const checks = (b.checks ?? []).map(c => `<li><span class="${c.ok ? 'y' : 'n'}">${c.ok ? '✓' : '✗'}</span>`
    + `<span>${esc(c.label)}</span><span class="pts">${ticks(c.points)}/${ticks(c.of)}</span></li>`).join('');
  const m = b.momentum ?? {};
  const s = b.strength ?? {};
  const n = b.sentiment ?? {};
  return `<div class="tdetail"><p class="formula">Trend score = ${esc(b.formula)}</p>`
    + `<div class="tsub">Trend checks <b class="mono">${ticks(row.trend)}</b> / 100</div><ul>${checks}</ul>`
    + `<p>Momentum <b class="mono">${ticks(row.momentum)}</b>: 3-mo <b class="mono">${pct(m.ret_3m)}</b>, 6-mo <b class="mono">${pct(m.ret_6m)}</b>, `
    + `rank ${esc(m.rank ?? '—')} of ${esc(m.of ?? '—')}<br>`
    + `Strength vs Nasdaq <b class="mono">${ticks(row.strength ?? s.points)}</b>: its ${pct(s.stock)} vs ${pct(s.nasdaq)}<br>`
    + `Sentiment <b class="mono">${ticks(row.sentiment ?? n.points)}</b>: ${esc(n.count ?? 0)} headlines, ${esc(n.word ?? '—')}</p></div>`;
}

/** One Best buys component: its score bar, its weight (and its share here when others are missing), the points
    it adds and its reasons; n/a says why. */
function componentCard(c, extra = '') {
  const na = c.score == null;
  const share = c.share != null && Math.abs(c.share - c.weight) > 0.005 ? ` → ${pctOf(c.share)} here` : '';
  const adds = c.points != null ? ` · <b>+${pts(c.points)}</b> pts` : '';
  const top = `<div class="ctop"><h3>${esc(c.label)}</h3><b>${na ? 'n/a' : ticks(c.score)}</b>${na ? '' : '<span class="muted">/ 100</span>'}`
    + `<span class="w">${pctOf(c.weight)} weight${share}${adds}</span></div>`;
  const reasons = na
    ? `<p class="muted">n/a — ${esc(c.na || 'no data')}</p>`
    : `<ul class="reasons">${(c.reasons ?? []).map(r => `<li>${esc(r)}</li>`).join('')}</ul>`;
  return `<div class="card bcard${na ? ' na' : ''}">${top}${na ? '' : meter(c.score)}${reasons}${extra}</div>`;
}

/** "Why it's ranked here": the Best buys total as a formula, a note on missing parts and a card per component,
    the trend checks inside the Trend card. Compact keeps only the total and its top two reasons. */
function bestBreakdown(data, symbol, d) {
  const b = d.best_breakdown;
  if (!b) return '';
  const row = rowOf(data.trend, symbol) ?? d.trend ?? {};
  const cards = (b.components ?? [])
    .map(c => componentCard(c, c.key === 'trend' ? trendDetail(row, d.trend_breakdown) : '')).join('');
  const total = b.total == null ? 'n/a' : ticks(b.total);
  const why = b.total == null ? [b.note].filter(Boolean) : (b.top ?? []);
  const summary = `<div class="bestsum c-only"><b>Best buys ${esc(total)}</b>${why.map(r => ` · ${esc(r)}`).join('')}</div>`;
  const formula = b.formula ? `<span class="formula">Best buys = ${esc(b.formula)}</span>` : '';
  const note = b.note ? `<p class="bnote">${esc(b.note)}</p>` : '';
  return `${summary}<div class="c-hide"><div class="sechead"><h3>Why it's ranked here</h3>${formula}</div>${note}`
    + `<div class="bcards">${cards}</div></div>`;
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

/** The plan that fits the name best, from its detail's plans and the server's choice. */
function detailPlan(data, symbol, d) {
  return bestPlan({
    trend_plans: { [symbol]: d.trend_plan }, dip_plans: { [symbol]: d.dip_plan },
    discount_plans: { [symbol]: d.discount_plan }, short_plans: { [symbol]: d.short_plan }, dip_picks: data.dip_picks,
    plan_choice: d.plan_choice ? { [symbol]: d.plan_choice } : data.plan_choice,
  }, symbol);
}

/** The other plans that would also work, each on its own line. */
function alternatesList(alternates) {
  if (!alternates?.length) return '';
  return `<div class="alts"><span class="muted">Also possible:</span>${alternates.map(a => planLine(a.plan)).join('')}</div>`;
}

function paneBody(data, symbol, d) {
  const chart = `<div class="c-hide"><div class="sechead"><h3>6 months</h3><div class="legend" id="t-leg"></div></div><div class="chart" id="t-chart"></div></div>`;
  let body = '';
  if (local.group === DIP) {
    const days = d.dip_plan?.inputs?.time_stop_days;
    const timeStop = days != null ? `<p class="plan-rule">Sold after ${esc(days)} trading days if neither hits.</p>` : '';
    body += planCard(d.dip_plan, 'Dip plan', timeStop, d.volatility);
    if (isMainPick(data, symbol)) body += planCard(d.trend_plan, 'Trend plan', '', d.volatility);
    body += dipBreakdown(d.dip_breakdown);
  } else {
    body += bestBreakdown(data, symbol, d);
    const applies = detailPlan(data, symbol, d);
    if (!applies.plan) body += notRanked(data, symbol);
    else {
      const note = applies.note ? `<p class="plan-rule plan-note">${esc(applies.note)}</p>` : '';
      body += planCard(applies.plan, PLAN_TITLES[applies.kind] ?? 'Trade plan', note + alternatesList(applies.alternates), d.volatility);
    }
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
    const plan = local.group === DIP ? detail.dip_plan : detailPlan(data, symbol, detail).plan;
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

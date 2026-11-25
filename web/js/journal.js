/* The Journal tab: every research run kept for good (tracker/journal.py), so Claude's earlier takes stay readable
   after analysis.md is rewritten.

   Left: the timeline of runs, newest first, grouped by day. Each run shows its time, mood, model, cost and
   duration, the orders it handed over, its headline (the Big picture's first sentence) and how many ticker leans
   moved since the run before. A failed run shows its message.
   Right: the chosen run. "Analysis" renders the markdown as Claude wrote it (util.md: marked + DOMPurify), "What
   changed" lists each ticker's lean against the previous finished run (changes only, or every ticker), and
   "Orders" lists what the run handed over and what was dropped.
   The Ticker picker narrows the timeline to the runs that wrote about one ticker and shows Claude's takes on it as
   a stacked list, newest first, each with its lean and how it moved.

   Data from /api/journal (the timeline), /api/journal/<id> (one run, fetched once: entries never change) and
   /api/journal/ticker/<symbol>. Every lean, headline, count and change comes from the server; this file only
   places it. Claude's words go through md or esc, like every other string.

   Compact view: one line per run (time, mood, headline), and for the chosen run what changed and the Big picture
   only. */

import { searchFor, setFiltered, state } from '../app.js';
import { hasWords } from './tables.js';
import { api, dayLabel, duration, esc, keepScroll, md, money, ptClock } from './util.js';

const $ = id => document.getElementById(id);
const VIEWS = [['analysis', 'Analysis'], ['changes', 'What changed'], ['orders', 'Orders']];
const LEAN_CLASSES = { 'Buy': 'j-l-buy', 'Hold': 'j-l-hold', 'Wait': 'j-l-wait', 'No buy': 'j-l-nobuy', 'Sell': 'j-l-sell' };
const MOOD_CLASSES = { 'Risk-on': 'j-m-on', 'Mixed': 'j-m-mixed', 'Risk-off': 'j-m-off' };
const KIND_WORDS = { changed: 'changed', new: 'new', dropped: 'dropped', same: 'unchanged', first: 'first take' };
const SESSION_WORDS = { 'morning': 'Morning run', 'catch-up': 'Catch-up at logon', 'manual': 'Manual run' };

// The timeline payload, the runs and ticker histories fetched (by id / symbol), the fetch counters, and what the
// user has chosen on this tab.
const local = { list: null, error: null, entries: new Map(), tickers: new Map(), failed: new Map(), seq: 0 };
const ui = { run: null, ticker: null, view: 'analysis', changesOnly: true, showRun: false };

// --- small parts -----------------------------------------------------------------------------------------------

function leanChip(lean) {
  return `<span class="j-lean ${LEAN_CLASSES[lean] ?? 'j-l-none'}">${esc(lean ?? 'Note')}</span>`;
}

function moodChip(mood) {
  if (!mood?.mood) return '<span class="j-mood j-m-none">Mood n/a</span>';
  const breadth = mood.breadth ? ` · ${mood.breadth}` : '';
  return `<span class="j-mood ${MOOD_CLASSES[mood.mood] ?? 'j-m-none'}" title="${esc(mood.line ?? '')}">${esc(mood.mood + breadth)}</span>`;
}

function orderWords(orders) {
  if (!orders || orders.state == null) return '';
  const accepted = orders.accepted ?? 0;
  // a run's full entry lists the dropped orders and counts them in dropped_count; the timeline sends the count
  const dropped = Number.isFinite(orders.dropped_count) ? orders.dropped_count : (orders.dropped ?? 0);
  return `${accepted} order${accepted === 1 ? '' : 's'} · ${dropped} dropped`;
}

function changeWords(counts) {
  if (!counts) return '';
  const parts = [['changed', 'changed'], ['new', 'new'], ['dropped', 'dropped']]
    .filter(([key]) => counts[key]).map(([key, word]) => `${counts[key]} ${word}`);
  return parts.length ? parts.join(' · ') : 'no lean changed';
}

function stamp(iso) {
  return `${dayLabel(new Date(iso).toLocaleDateString('en-CA', { timeZone: 'America/Los_Angeles' }))} · ${ptClock(iso)} PT`;
}

// --- the timeline ----------------------------------------------------------------------------------------------

function runText(e) {
  return [e.headline, e.message, e.model_label, e.mood?.mood, e.session, ...(e.tickers ?? []).map(t => t.symbol)].join(' ');
}

function visibleRuns() {
  const all = local.list?.entries ?? [];
  const forTicker = ui.ticker ? all.filter(e => (e.tickers ?? []).some(t => t.symbol === ui.ticker)) : all;
  const query = searchFor('journal');
  return { all: forTicker, shown: forTicker.filter(e => hasWords(query, runText(e))) };
}

function runRow(e) {
  const selected = e.id === ui.run && (ui.showRun || !ui.ticker);
  const failed = e.state === 'failed';
  const lean = ui.ticker ? (e.tickers ?? []).find(t => t.symbol === ui.ticker) : null;
  const cost = e.cost_usd == null ? '' : money(e.cost_usd);
  const took = duration(e.duration_seconds);
  const line = failed ? `<div class="j-hl j-fail">Failed: ${esc(e.message ?? 'no reason given')}</div>`
    : `<div class="j-hl">${esc(e.headline || 'No headline.')}</div>`;
  const third = [
    lean ? `${esc(ui.ticker)} ${leanChip(lean.lean)}` : '',
    orderWords(e.orders) ? `<span>${esc(orderWords(e.orders))}</span>` : '',
    e.session ? `<span class="j-sess">${esc(e.session)}</span>` : '',
    !ui.ticker && e.changes ? `<span class="j-chg">${esc(changeWords(e.changes))}</span>` : '',
  ].filter(Boolean).join('');
  return `<div class="j-run${selected ? ' sel' : ''}${failed ? ' failed' : ''}" role="button" tabindex="0" data-jrun="${esc(e.id)}">`
    + `<div class="j-r1"><span class="j-time">${esc(ptClock(e.started_at))}</span>${moodChip(e.mood)}`
    + `<span class="j-model">${esc(e.model_label ?? '')}</span><span class="spacer"></span>`
    + `<span class="j-cost">${esc([cost, took].filter(Boolean).join(' · '))}</span></div>`
    + `${line}${third ? `<div class="j-r3 c-hide">${third}</div>` : ''}</div>`;
}

function drawList() {
  const list = $('j-list');
  if (local.error) {
    list.innerHTML = `<p class="why warn">Couldn't load the journal: ${esc(local.error)}</p>`;
    return;
  }
  if (!local.list) {
    list.innerHTML = '<p class="empty">Loading…</p>';
    return;
  }
  const { all, shown } = visibleRuns();
  setFiltered('journal', shown.length, all.length, Boolean(ui.ticker));
  const count = local.list.count ?? 0;
  const total = local.list.total_cost_usd;
  $('j-sub').textContent = count
    ? `${count} run${count === 1 ? '' : 's'}${total == null ? '' : ` · ${money(total)} at API prices`}`
    : '';
  if (!count) {
    list.innerHTML = '<div class="empty">No research runs in the journal yet. Each run is added when it finishes.</div>';
    return;
  }
  if (!shown.length) {
    list.innerHTML = `<div class="empty">${esc(ui.ticker && !all.length ? `No run wrote about ${ui.ticker}.` : 'No run matches the search.')}</div>`;
    return;
  }
  const days = [];
  for (const e of shown) {
    if (days.at(-1)?.day !== e.day) days.push({ day: e.day, runs: [] });
    days.at(-1).runs.push(e);
  }
  list.innerHTML = days.map(d => `<section class="j-day"><h3>${esc(dayLabel(d.day))}`
    + `<small>${esc(`${d.runs.length} run${d.runs.length === 1 ? '' : 's'}`)}</small></h3>`
    + `${d.runs.map(runRow).join('')}</section>`).join('');
}

function drawControls() {
  const tickers = local.list?.tickers ?? [];
  const options = '<option value="">All tickers</option>'
    + tickers.map(t => `<option value="${esc(t.symbol)}">${esc(`${t.symbol} (${t.runs})`)}</option>`).join('');
  const select = $('j-ticker');
  if (select.dataset.options !== options) {
    select.innerHTML = options;
    select.dataset.options = options;
  }
  select.value = ui.ticker ?? '';
  $('j-clear').hidden = !ui.ticker;
}

// --- the reading pane: one run ---------------------------------------------------------------------------------

function metaChips(e) {
  const parts = [
    e.provider_label ? `<span class="j-chip">${esc(e.provider_label.split(' (')[0])}</span>` : '',
    `<span class="j-chip">${esc(e.model_label ?? e.model ?? 'model unknown')}</span>`,
    moodChip(e.mood),
    e.session ? `<span class="j-chip">${esc(SESSION_WORDS[e.session] ?? e.session)}</span>` : '',
    e.cost_usd == null ? (e.provider && e.provider !== 'claude-cli' ? '<span class="j-chip j-dim" title="No price for this model in tracker/providers/prices.toml">cost unknown</span>' : '') : `<span class="j-chip" title="What the run's tokens would cost at API prices">${esc(money(e.cost_usd))}</span>`,
    e.duration_seconds == null ? '' : `<span class="j-chip">${esc(duration(e.duration_seconds))}</span>`,
    e.orders?.state == null ? '' : `<span class="j-chip">${esc(orderWords(e.orders))}</span>`,
    e.source === 'backfill' ? '<span class="j-chip j-dim" title="Rebuilt from the research logs after the run">from the logs</span>' : '',
  ];
  return parts.filter(Boolean).join('');
}

function changeRows(e) {
  const rows = (e.changes ?? []).filter(c => !ui.changesOnly || c.kind !== 'same');
  if (!e.previous) return '<p class="empty">The first finished run in the journal: nothing to compare with.</p>';
  if (!rows.length) return '<p class="empty">No ticker\'s lean moved since the previous run.</p>';
  return `<div class="j-changes">${rows.map(c => `<div class="j-crow k-${esc(c.kind)}">`
    + `<button class="symlink" type="button" data-jticker="${esc(c.symbol)}" title="The AI's takes on ${esc(c.symbol)} across runs">${esc(c.symbol)}</button>`
    + `<span class="j-before">${c.kind === 'new' ? '<span class="muted">not covered</span>' : leanChip(c.before)}</span>`
    + '<span class="j-arrow" aria-hidden="true">→</span>'
    + `<span class="j-after">${c.kind === 'dropped' ? '<span class="muted">not covered</span>' : leanChip(c.after)}</span>`
    + `<span class="j-kind">${esc(KIND_WORDS[c.kind] ?? c.kind)}</span></div>`).join('')}</div>`;
}

function changesView(e) {
  const since = e.previous ? `Each ticker's lean against the run of ${stamp(e.previous.started_at)}.` : '';
  const toggle = e.previous ? `<label class="j-toggle"><input type="checkbox" id="j-only"${ui.changesOnly ? ' checked' : ''}> Changes only</label>` : '';
  return `<div class="j-pad"><div class="j-bar"><span class="muted">${esc(since)}</span>${toggle}</div>${changeRows(e)}`
    + '<p class="foot">The lean is read from each note\'s "My entry" line (else its verdict); "Note" means it doesn\'t say.</p></div>';
}

function orderLine(o) {
  const levels = [
    o.price == null ? o.order : `${o.order} ${money(o.price)}`,
    o.stop == null ? '' : `stop ${money(o.stop)}`,
    o.target == null ? '' : `target ${money(o.target)}`,
    o.expires ? `expires ${o.expires}` : '',
  ].filter(Boolean).join(' · ');
  const head = [o.action, o.style].filter(Boolean).join(' ');
  return `<div class="j-order"><div class="j-otop"><b class="tk">${esc(o.symbol)}</b><span class="j-chip">${esc(head)}</span>`
    + `<span class="j-lv">${esc(levels)}</span></div>${o.reason ? `<p class="j-why">${esc(o.reason)}</p>` : ''}</div>`;
}

function ordersView(e) {
  const o = e.orders ?? {};
  const handed = o.handed ?? [];
  const dropped = o.dropped ?? [];
  const note = e.source === 'backfill' && handed.length ? '<p class="foot">Rebuilt from the orders the loop placed for this run.</p>' : '';
  return `<div class="j-pad"><p class="j-omsg">${esc(o.message || 'No orders were handed over.')}</p>`
    + (handed.length ? `<h3 class="j-h">Handed over</h3>${handed.map(orderLine).join('')}${note}` : '')
    + (dropped.length ? `<h3 class="j-h">Dropped</h3>${dropped.map(d => `<div class="j-order"><p class="j-why">`
      + `${esc(d.entry?.symbol ?? '')}${d.entry?.symbol ? ': ' : ''}${esc(d.reason)}</p></div>`).join('')}` : '')
    + '</div>';
}

function analysisView(e) {
  const full = `<div class="prose j-prose c-hide">${md(e.analysis ?? '')}</div>`;
  const short = `<div class="c-only j-pad"><p class="j-csum">${esc(e.previous ? `Since the last run: ${changeWords(e.change_counts)}` : '')}</p>`
    + `<div class="prose">${md(e.big_picture ?? '')}</div></div>`;
  return full + short;
}

function runPane(e) {
  const nav = `<div class="j-nav c-hide">`
    + `<button class="btn mini" type="button" data-jrun="${esc(e.older_id ?? '')}"${e.older_id ? '' : ' disabled'}>‹ Older</button>`
    + `<button class="btn mini" type="button" data-jrun="${esc(e.newer_id ?? '')}"${e.newer_id ? '' : ' disabled'}>Newer ›</button></div>`;
  const back = ui.ticker ? `<button class="btn mini" type="button" id="j-back">${esc(`${ui.ticker} across runs`)}</button>` : '';
  const head = `<div class="j-phead"><div class="j-ptop"><h2 class="sec sec-journal">${esc(stamp(e.started_at))}</h2>`
    + `<span class="spacer"></span>${back}${nav}</div><div class="j-chips">${metaChips(e)}</div>`
    + (e.headline ? `<p class="j-lede">${esc(e.headline)}</p>` : '') + '</div>';
  if (e.state === 'failed') {
    return `${head}<div class="scroll" id="j-read"><div class="j-pad"><p class="why warn">This run failed: `
      + `${esc(e.message ?? 'no reason given')}</p><p class="muted">A failed run leaves the previous analysis in place, so there is nothing new to read here.</p></div></div>`;
  }
  const counts = { changes: e.change_counts?.total ?? 0, orders: (e.orders?.handed ?? []).length };
  const tabs = `<div class="j-views c-hide" role="group" aria-label="What to read"><div class="segs">${VIEWS.map(([key, label]) => {
    const n = key === 'analysis' ? '' : ` <small>${esc(counts[key])}</small>`;
    return `<button class="seg" type="button" data-jview="${key}" aria-pressed="${ui.view === key}">${esc(label)}${n}</button>`;
  }).join('')}</div></div>`;
  const body = { analysis: analysisView, changes: changesView, orders: ordersView }[ui.view](e);
  return `${head}${tabs}<div class="scroll" id="j-read">${body}</div>`;
}

// --- the reading pane: one ticker across runs ------------------------------------------------------------------

function takeCard(r) {
  const moved = r.kind === 'changed' ? `<span class="j-move">${leanChip(r.before)}<span aria-hidden="true">→</span>${leanChip(r.lean)}</span>`
    : `<span class="j-kind">${esc(KIND_WORDS[r.kind] ?? '')}</span>`;
  const verdict = r.verdict ? `<div class="j-lab">Verdict</div><div class="prose">${md(r.verdict)}</div>` : '';
  const entry = r.entry ? `<div class="j-lab">My entry</div><div class="prose">${md(r.entry)}</div>` : '';
  const day = r.day ? `<details class="j-more c-hide"><summary>Day-trade note</summary><div class="prose">${md(r.day)}</div></details>` : '';
  const whole = r.trend && (r.verdict || r.entry) ? `<details class="j-more c-hide"><summary>Whole note</summary><div class="prose">${md(r.trend)}</div></details>` : '';
  const only = !verdict && !entry && !r.day && r.trend ? `<div class="prose">${md(r.trend)}</div>` : '';
  return `<article class="j-take ${LEAN_CLASSES[r.lean] ?? 'j-l-none'}${r.kind === 'changed' ? ' moved' : ''}">`
    + `<div class="j-ttop"><button class="linkbtn" type="button" data-jrun="${esc(r.id)}" title="Read this run">${esc(stamp(r.started_at))}</button>`
    + `${leanChip(r.lean)}${moved}<span class="spacer"></span>${moodChip(r.mood)}</div>`
    + `<div class="j-tbody">${verdict}${entry}${only}${day}${whole}</div></article>`;
}

function tickerPane(symbol) {
  const data = local.tickers.get(symbol);
  const head = `<div class="j-phead"><div class="j-ptop"><h2 class="sec sec-journal">${esc(symbol)}</h2>`
    + `<span class="sub">${esc(data ? `The AI's takes across ${data.rows.length} run${data.rows.length === 1 ? '' : 's'}, newest first` : '')}</span>`
    + '<span class="spacer"></span><button class="btn mini" type="button" data-go="trend" data-sym="' + esc(symbol) + '">Open in Trend</button></div></div>';
  if (local.failed.has(`t:${symbol}`)) return `${head}<p class="why warn j-pad">Couldn't load: ${esc(local.failed.get(`t:${symbol}`))}</p>`;
  if (!data) return `${head}<p class="empty">Loading…</p>`;
  if (!data.rows.length) return `${head}<p class="empty">No run wrote about ${esc(symbol)}.</p>`;
  return `${head}<div class="scroll" id="j-read"><div class="j-takes">${data.rows.map(takeCard).join('')}</div></div>`;
}

function drawPane() {
  const pane = $('j-pane');
  keepScroll(pane, () => {
    if (ui.ticker && !ui.showRun) {
      pane.innerHTML = tickerPane(ui.ticker);
      return;
    }
    const id = ui.run;
    const entry = id ? local.entries.get(id) : null;
    if (!local.list?.count) pane.innerHTML = '<div class="empty j-pad">Claude\'s take on each research run will be kept here.</div>';
    else if (local.failed.has(id)) pane.innerHTML = `<p class="why warn j-pad">Couldn't load this run: ${esc(local.failed.get(id))}</p>`;
    else pane.innerHTML = entry ? runPane(entry) : '<p class="empty">Loading…</p>';
  });
}

function draw() {
  if (!state.data) return;
  drawControls();
  drawList();
  drawPane();
}

// --- loading ---------------------------------------------------------------------------------------------------

async function loadEntry(id) {
  if (!id || local.entries.has(id)) return;
  try {
    local.entries.set(id, await api(`/api/journal/${encodeURIComponent(id)}`));
    local.failed.delete(id);
  } catch (error) {
    local.failed.set(id, error.message);
  }
  if (state.tab === 'journal') drawPane();
}

async function loadTicker(symbol) {
  try {
    local.tickers.set(symbol, await api(`/api/journal/ticker/${encodeURIComponent(symbol)}`));
    local.failed.delete(`t:${symbol}`);
  } catch (error) {
    local.failed.set(`t:${symbol}`, error.message);
  }
  if (state.tab === 'journal' && ui.ticker === symbol) drawPane();
}

async function load() {
  const seq = ++local.seq;
  try {
    const list = await api('/api/journal');
    if (seq !== local.seq) return;
    local.list = list;
    local.error = null;
  } catch (error) {
    if (seq !== local.seq) return;
    local.error = error.message;
  }
  const ids = (local.list?.entries ?? []).map(e => e.id);
  if (!ids.includes(ui.run)) ui.run = ids[0] ?? null;
  if (state.tab === 'journal') draw();
  loadEntry(ui.run);
  if (ui.ticker) loadTicker(ui.ticker);
}

function render() {
  draw();
  load();
}

function openRun(id) {
  if (!id) return;
  ui.run = id;
  ui.showRun = true;
  draw();
  $('j-read')?.scrollTo?.(0, 0);
  loadEntry(id);
}

function chooseTicker(symbol) {
  ui.ticker = symbol || null;
  ui.showRun = false;
  draw();
  if (ui.ticker) loadTicker(ui.ticker);
}

/** Opens a ticker's takes across runs (a ticker opened from another tab). */
function select(symbol) {
  chooseTicker(symbol);
}

/** Draws the timeline again for the header's search. */
function filter() {
  if (state.data) drawList();
}

// --- wiring ----------------------------------------------------------------------------------------------------

$('j-list').addEventListener('click', event => {
  const run = event.target.closest('[data-jrun]');
  if (run) openRun(run.dataset.jrun);
});
$('j-list').addEventListener('keydown', event => {
  const run = event.target.closest?.('[data-jrun]');
  if (run && (event.key === 'Enter' || event.key === ' ')) {
    event.preventDefault();
    openRun(run.dataset.jrun);
  }
});
$('j-ticker').addEventListener('change', event => chooseTicker(event.currentTarget.value));
$('j-clear').addEventListener('click', () => chooseTicker(null));
$('j-pane').addEventListener('click', event => {
  const view = event.target.closest('[data-jview]');
  if (view) {
    ui.view = view.dataset.jview;
    drawPane();
    return;
  }
  const ticker = event.target.closest('[data-jticker]');
  if (ticker) {
    chooseTicker(ticker.dataset.jticker);
    return;
  }
  if (event.target.closest('#j-back')) {
    ui.showRun = false;
    draw();
    return;
  }
  const run = event.target.closest('[data-jrun]');
  if (run && !run.disabled) openRun(run.dataset.jrun);
});
$('j-pane').addEventListener('change', event => {
  if (event.target.id === 'j-only') {
    ui.changesOnly = event.target.checked;
    drawPane();
  }
});

export default { render, select, filter };

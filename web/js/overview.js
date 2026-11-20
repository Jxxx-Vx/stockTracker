/* The Overview tab (addendum A5, A12, A21): trend picks with On deck, day-trade picks, Coming up, dip buys,
   Claude's take and the watchlist with Add ticker and remove (×). Everything shown is the /api/dashboard
   payload's own numbers and wording. The watchlist sorts by a clicked header and the header's search narrows it
   by ticker or name (A22).

   Compact view: each pick also draws a one-line twin (.cline, shown only under body.compact) holding the ticker,
   the plan's own line and the first phrase of its reason; Coming up, Claude's take and Accounts today have
   compact-only blocks of their own (the next high-impact events, the Big picture paragraph, today's change). */

import { refresh, searchFor, setFiltered, state } from '../app.js';
import { dayChange } from './accounts.js';
import { clearCharts, spark } from './charts.js';
import { hasText, paintSort, sorter } from './tables.js';
import {
  ago, api, changeTag, dayLabel, duration, esc, md, money, planLine, ptClock, safeLink, scoreBar, setupTag,
} from './util.js';

const ON_DECK_SHOWN = 3;
const STALE_TAKE = 'This analysis is from yesterday. The numbers have moved since.';
const NO_TREND_PICKS = 'Nothing passes the 200-day filter today.';
const NO_DAY_PICKS = 'No clean setups right now';
const QUIET_DAY = 'Nothing on your list is moving much today.';
const NO_DIPS = 'No dip buys: nothing on your list is oversold with a first bounce.';
const TRACKS_HELP = 'Say what the fund tracks, such as 2× silver';
const SYMBOL_HELP = 'Enter a ticker symbol, such as MU';
const START_WAIT_MS = 20_000;  // how long a launched research run has to show up before it counts as failed
const START_POLL_MS = 2_000;
const HIGH_EVENTS_SHOWN = 2;  // compact: the next high-impact events only
const NO_HIGH_EVENTS = 'No high-impact events in the next two weeks.';
const $ = id => document.getElementById(id);

const take = { starting: false, error: null };
// The watchlist row awaiting "Remove XYZ?", and the error from its last removal.
const removal = { symbol: null, busy: false, error: null };
// The watchlist's sort: ticker A to Z first, the numbers biggest first.
const sort = sorter('watchlist', { ticker: 'asc', score: 'desc', price: 'desc', move: 'desc' }, () => redrawWatchlist(true));

const rowOf = (rows, symbol) => (rows ?? []).find(r => r.symbol === symbol) ?? null;
const isLeveraged = (data, symbol) => data.tickers?.[symbol]?.kind === 'leveraged'
  || rowOf(data.trend, symbol)?.status === 'leveraged';
const tabFor = (data, symbol) => (isLeveraged(data, symbol) ? 'day' : 'trend');
const go = (tab, symbol) => `data-go="${esc(tab)}" data-sym="${esc(symbol)}" role="button" tabindex="0"`;

/** The latest price and today's move: the day row's (it includes pre-market and after hours), else the trend
    row's last close. */
function quote(data, symbol) {
  const day = rowOf(data.day, symbol);
  return { price: day?.price ?? rowOf(data.trend, symbol)?.price ?? null, move: day?.move ?? null };
}

function name(data, symbol) {
  return data.tickers?.[symbol]?.name ?? symbol;
}

// --- compact one-liners ---------------------------------------------------------------

/** A reason's phrases, as the server joins them with " · ". */
const phrases = text => String(text ?? '').split(' · ').filter(Boolean);

/** A pick on one line for the compact view: ticker, the plan's line (buy, stop, target or risk) and a short
    reason. `attrs` makes it open the ticker like the full row. */
function compactLine(attrs, symbol, plan, reason) {
  return `<div class="cline c-only" ${attrs}><span class="tk">${esc(symbol)}</span>`
    + `${planLine(plan) || '<span class="planline pl-none">No plan</span>'}<span class="cwhy" title="${esc(reason)}">${esc(reason)}</span></div>`;
}

// --- trend picks and On deck -----------------------------------------------------------

function trendPick(data, symbol, i) {
  const row = rowOf(data.trend, symbol) ?? {};
  const { price, move } = quote(data, symbol);
  const flags = (row.flags ?? []).map(f => `<span class="flag">⚠ ${esc(f)}</span>`).join(' ');
  return compactLine(go('trend', symbol), symbol, data.trend_plans?.[symbol], phrases(row.reason)[0] ?? '')
    + `<div class="pick c-hide" ${go('trend', symbol)}>
    <div class="rank">${i + 1}</div>
    <div>
      <div><span class="tk">${esc(symbol)}</span><span class="nm">${esc(name(data, symbol))}</span> ${setupTag(symbol, data)}</div>
      <div class="nums"><span class="px">${money(price)}</span>${changeTag(move)}<span class="kv">Score ${scoreBar(row.total)}</span></div>
      <div class="reason">${esc(row.reason)}</div>
      ${flags ? `<div>${flags}</div>` : ''}
      ${planLine(data.trend_plans?.[symbol])}
    </div>
    <div class="spark" data-spark="trend" data-sym="${esc(symbol)}"></div>
  </div>`;
}

function deckRow(data, symbol) {
  const row = rowOf(data.trend, symbol) ?? {};
  return `<div class="deck" ${go('trend', symbol)}><span class="tk">${esc(symbol)}</span>${setupTag(symbol, data)}`
    + `${planLine(data.trend_plans?.[symbol]) || '<span></span>'}${scoreBar(row.total, true)}</div>`;
}

function renderTrend(data) {
  const picks = data.trend_picks ?? [];
  const deck = (data.on_deck ?? []).slice(0, ON_DECK_SHOWN);
  let html = picks.length ? picks.map((s, i) => trendPick(data, s, i)).join('') : `<div class="empty">${esc(NO_TREND_PICKS)}</div>`;
  if (deck.length) {
    html += '<div class="deckhead">On deck: closest to becoming a pick</div>' + deck.map(s => deckRow(data, s)).join('');
  }
  $('o-trend').innerHTML = html;
}

// --- day-trade picks ------------------------------------------------------------------

function dayPick(data, symbol, i) {
  const row = rowOf(data.day, symbol) ?? {};
  const ticker = data.tickers?.[symbol] ?? {};
  const rvol = row.rvol == null ? '—' : `${row.rvol.toFixed(1)}×${row.rvol_from_yesterday ? ' (yesterday)' : ''}`;
  const range = row.atr_pct == null ? '—' : `${(row.atr_pct * 100).toFixed(1)}%`;
  const why = phrases(row.reason).filter(p => /^RVOL\b|^news$/.test(p)).join(' · ') || phrases(row.reason)[0] || '';
  return compactLine(go('day', symbol), symbol, data.day_plans?.[symbol], why)
    + `<div class="pick c-hide" ${go('day', symbol)}>
    <div class="rank">${i + 1}</div>
    <div>
      <div><span class="tk">${esc(symbol)}</span><span class="nm">${esc(ticker.tracks || ticker.name || '')}</span></div>
      <div class="nums">${changeTag(row.move, 'chg big-chg')}<span class="px">${money(row.price)}</span></div>
      <div class="nums"><span class="kv">RVOL <b>${esc(rvol)}</b></span><span class="kv">Typical range <b>${range}</b>/day</span>${row.catalyst ? '<span class="badge">News</span>' : ''}</div>
      ${planLine(data.day_plans?.[symbol])}
    </div>
    <div class="spark" data-spark="day" data-sym="${esc(symbol)}"></div>
  </div>`;
}

/** Why a name most in play isn't a pick: its badge, never a plan's buy call. A skip gives the server's reason
    ("skip: poor reward vs risk"); any other badge says it is not a pick. A stale plan says so. */
function notPickedBecause(data, symbol) {
  const badge = data.day_badges?.[symbol];
  const plan = data.day_plans?.[symbol];
  const stale = plan?.stale ? ', stale' : '';
  if (badge === 'Skip') return `${(plan?.headline || 'Skip').replace(/^Skip\b/, 'skip')}${stale}`;
  return `${(badge || 'no plan').toLowerCase()}, not a pick${stale}`;
}

/** "Most in play: AGQ, SLV, NVDA (all skips: poor reward vs risk)", or each name with its own reason. */
function mostInPlay(data) {
  const symbols = data.most_in_play ?? [];
  const reasons = symbols.map(s => notPickedBecause(data, s));
  if (symbols.length > 1 && reasons.every(r => r === reasons[0])) {
    const shared = reasons[0].startsWith('skip: ') ? `all skips: ${reasons[0].slice(6)}` : `each ${reasons[0]}`;
    return `Most in play: ${symbols.join(', ')} (${shared})`;
  }
  return `Most in play: ${symbols.map((s, i) => `${s} (${reasons[i]})`).join(', ')}`;
}

/** The session the day plans come from, when it isn't the one trading now: "From Thu Nov 19 session". */
function planSession(data) {
  if (data.session === 'regular') return '';
  const shown = [...(data.day_picks ?? []), ...(data.most_in_play ?? [])];
  const session = shown.map(s => data.day_plans?.[s]?.inputs?.session).find(Boolean) ?? data.session_date;
  return session ? `From ${dayLabel(session)} session` : '';
}

function renderDay(data) {
  const picks = data.day_picks ?? [];
  let html;
  if (picks.length) {
    html = picks.map((s, i) => dayPick(data, s, i)).join('');
  } else if ((data.most_in_play ?? []).length) {
    html = `<div class="empty"><b>${esc(NO_DAY_PICKS)}</b><span class="c-hide"><br>${esc(mostInPlay(data))}</span></div>`;
  } else {
    html = `<div class="empty">${esc(QUIET_DAY)}</div>`;
  }
  $('o-day').innerHTML = html;
  const from = planSession(data);
  $('o-day-sub').textContent = from ? `most in play · ${from}` : 'most in play with a valid plan';
}

// --- dip buys -------------------------------------------------------------------------

function dipRow(row) {
  const summary = row.line ? {
    line: row.line, status: row.status, for_next_session: row.for_next_session,
    headline: row.status === 'ok' ? row.line.split(' · ')[0] : '',
  } : null;
  const plan = planLine(summary);
  return compactLine(`${go('trend', row.symbol)} data-view="dip"`, row.symbol, summary, phrases(row.reason).slice(0, 2).join(' · '))
    + `<div class="pick dip c-hide" ${go('trend', row.symbol)} data-view="dip">
    <div>
      <div><span class="tk">${esc(row.symbol)}</span><span class="nm">${esc(row.name)}</span> <span class="tag dip">${esc(row.tag || 'against the trend')}</span></div>
      <div class="nums"><span class="px">${money(row.price)}</span>${changeTag(row.move)}<span class="kv">Dip score ${scoreBar(row.score)}</span></div>
      <div class="reason">${esc(row.reason)}</div>
      ${plan}
    </div>
  </div>`;
}

function renderDips(data) {
  const rows = data.dip_panel ?? [];
  $('o-dip').innerHTML = rows.length ? rows.map(dipRow).join('') : `<div class="empty">${esc(NO_DIPS)}</div>`;
}

// --- coming up ------------------------------------------------------------------------

const capital = text => (text ? text[0].toUpperCase() + text.slice(1) : '');

function eventRow(data, event, withDay = false) {
  const tickers = event.tickers ?? [];
  const tag = tickers.length
    ? tickers.map(t => (data.tickers?.[t]
      ? `<button class="symlink" type="button" data-go="${tabFor(data, t)}" data-sym="${esc(t)}">${esc(t)}</button>`
      : `<b>${esc(t)}</b>`)).join(' ')
    : esc(capital(event.kind));
  const notes = [event.estimated && !/estimated/i.test(event.title) ? 'date estimated' : '', event.confirmed === false ? 'unconfirmed' : '']
    .filter(Boolean);
  const when = withDay ? [dayLabel(event.day), event.time_label].filter(Boolean).join(', ') : capital(event.time_label);
  return `<div class="ev${withDay ? ' cev' : ''}"><span class="time">${esc(when)}</span>`
    + `<span class="title" title="${esc(event.title)}">${safeLink(event.source, event.title)}`
    + `${notes.length ? ` <span class="muted">(${notes.join(', ')})</span>` : ''}</span>`
    + `<span class="kv">${tag}</span><span class="imp ${esc(event.impact)}">${esc(capital(event.impact))}</span></div>`;
}

function renderEvents(data) {
  const days = new Map();
  for (const event of data.events ?? []) {
    if (!days.has(event.day)) days.set(event.day, []);
    days.get(event.day).push(event);
  }
  $('o-events').innerHTML = days.size
    ? [...days].map(([day, events]) => `<div class="evday"><div class="evdate">${esc(dayLabel(day))}</div>`
      + `<div>${events.map(e => eventRow(data, e)).join('')}</div></div>`).join('')
    : '<div class="empty">Nothing in the next two weeks.</div>';
  const errors = data.event_errors ?? [];
  const caption = $('o-event-errors');
  caption.hidden = !errors.length;
  caption.textContent = errors.length ? `Skipped: ${errors.join('; ')}` : '';
  const high = (data.events ?? []).filter(e => e.impact === 'high').slice(0, HIGH_EVENTS_SHOWN);
  $('o-events-c').innerHTML = high.length
    ? high.map(e => eventRow(data, e, true)).join('')
    : `<div class="empty">${esc(NO_HIGH_EVENTS)}</div>`;
}

// --- accounts today (compact only) ---------------------------------------------------------

function renderAccounts(data) {
  const rows = data.accounts ?? [];
  let html;
  if (data.accounts_error) html = `<div class="empty">${esc(data.accounts_error)}</div>`;
  else if (!rows.length) html = '<div class="empty">The accounts start on the first trading day the app runs.</div>';
  else {
    html = rows.map(a => `<div class="cacct ${a.name === 'claude' ? 'claude' : 'rules'}" data-go="accounts" role="button" tabindex="0">`
      + `<span class="aname"><i class="sw"></i>${esc(a.label)}</span><span class="num">${money(a.equity)}</span>`
      + `<span class="num"><span class="muted">Today</span> ${dayChange(a.today)}</span></div>`).join('');
  }
  $('o-accts').innerHTML = html;
}

// --- Claude's take --------------------------------------------------------------------

function renderTake(data) {
  const research = data.research ?? {};
  const analysis = data.analysis ?? {};
  const running = Boolean(research.is_running);
  const button = $('refresh-analysis');
  button.disabled = running || take.starting;
  let sub = '';
  if (running) sub = `Research running since ${ptClock(research.started_at)}`;
  else if (take.starting) sub = 'Starting research…';
  else if (analysis.updated_at) {
    sub = `Updated ${ago(analysis.updated_at, data.now)}`;
    if (research.state === 'done' && research.duration_seconds != null) sub += ` · took ${duration(research.duration_seconds)}`;
  }
  $('o-take-sub').textContent = sub;
  const notes = [];
  if (take.error) notes.push(take.error);
  if (!running && research.state === 'failed') {
    const why = String(research.message || 'no reason given').replace(/[.\s]+$/, '');
    notes.push(`The last research run failed: ${why}.${analysis.exists ? ' This is the analysis from before it.' : ''}`);
  }
  if (analysis.exists && analysis.stale) notes.push(STALE_TAKE);
  const body = analysis.exists && analysis.markdown ? `<div class="prose">${md(analysis.markdown)}</div>` : '<p class="muted">No analysis yet.</p>';
  const warnings = notes.map(n => `<p class="take-note warn">${esc(n)}</p>`).join('');
  $('o-take').innerHTML = warnings + body;
  const first = analysis.exists ? bigPicture(analysis.markdown) : '';
  $('o-take-c').innerHTML = warnings + (first ? `<div class="prose">${md(first)}</div>` : '<p class="muted">No analysis yet.</p>');
}

/** The analysis's first paragraph under "Big picture" (else its first paragraph), for the compact view. */
function bigPicture(markdown) {
  const blocks = String(markdown ?? '').split(/\n\s*\n/).map(b => b.trim()).filter(Boolean);
  const heading = blocks.findIndex(b => /^#+\s*big picture\b/i.test(b));
  const isText = b => !/^#/.test(b);
  return blocks.slice(heading + 1).find(isText) ?? blocks.find(isText) ?? '';
}

/** Starts a research run. The server answers at once; the run then has a few seconds to take the lock
    (or finish) before the page says it didn't start. */
async function startResearch() {
  const before = state.data?.research?.started_at ?? null;
  take.starting = true;
  take.error = null;
  renderTake(state.data);
  try {
    await api('/api/research', { method: 'POST' });
    take.error = await waitForStart(before);
  } catch (error) {
    take.error = `Could not start research: ${error.message}`;
  }
  take.starting = false;
  await refresh();
  if (state.data) renderTake(state.data);
}

async function waitForStart(before) {
  const deadline = Date.now() + START_WAIT_MS;
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, START_POLL_MS));
    try {
      const status = await api('/api/research/status');
      if (status.is_running || (status.started_at && status.started_at !== before)) return null;
    } catch {
      // the next try may reach it
    }
  }
  return 'Research was launched but did not start. The research log may say why.';
}

// --- watchlist ------------------------------------------------------------------------

function watchRow(data, symbol) {
  if (removal.symbol === symbol) {
    const off = removal.busy ? ' disabled' : '';
    return `<div class="wrow confirm" data-confirm="${esc(symbol)}">
      <span class="ask">Remove ${esc(symbol)}? Open simulated positions stay until they close.</span>
      <span class="acts"><button class="linkbtn" type="button" data-remove="yes"${off}>${removal.busy ? 'Removing…' : 'Remove'}</button>`
      + `<span class="muted">·</span><button class="linkbtn" type="button" data-remove="no"${off}>Cancel</button></span>
      ${removal.error ? `<span class="rmerr">${esc(removal.error)}</span>` : ''}
    </div>`;
  }
  const row = rowOf(data.trend, symbol);
  const { price, move } = quote(data, symbol);
  const score = row?.total != null ? scoreBar(row.total, !row.passes_gate) : '';
  return `<div class="wrow" ${go(tabFor(data, symbol), symbol)} title="${esc(name(data, symbol))}">
    <span class="tk">${esc(symbol)}</span>
    <span class="st">${score}${setupTag(symbol, data)}</span>
    <span class="num">${money(price)}</span><span class="num">${changeTag(move)}</span>
    <span class="spark" data-spark="watch" data-sym="${esc(symbol)}"></span>
    <button class="rm" type="button" data-rm="${esc(symbol)}" aria-label="Remove ${esc(symbol)}" title="Remove ${esc(symbol)}">×</button>
  </div>`;
}

/** The watchlist's tickers in trend-score order. A ticker just removed may linger in the snapshot's rows until
    the next fetch, so the watchlist itself (`tickers`) decides who is listed, when it loaded. */
function watchSymbols(data) {
  const listed = Object.keys(data.tickers ?? {});
  const ranked = (data.trend ?? []).map(r => r.symbol);
  if (!listed.length) return ranked;
  return [...ranked.filter(s => listed.includes(s)), ...listed.filter(s => !ranked.includes(s))];
}

/** A watchlist row's value in a sort column, as the payload gives it. */
function sortValue(data, symbol, col) {
  if (col === 'ticker') return symbol;
  if (col === 'score') return rowOf(data.trend, symbol)?.total;
  return quote(data, symbol)[col];  // price, move
}

function renderWatchlist(data) {
  const symbols = watchSymbols(data);
  const query = searchFor('overview');
  const shown = sort.apply(symbols.filter(s => hasText(query, s, name(data, s))), (s, col) => sortValue(data, s, col));
  $('o-watch-sub').textContent = `${symbols.length} tickers`;
  const empty = symbols.length ? 'No match.' : 'No tickers yet.';
  $('o-watch').innerHTML = shown.map(s => watchRow(data, s)).join('') || `<div class="empty">${empty}</div>`;
  paintSort($('o-watch').closest('section'), sort.sort);
  setFiltered('overview', shown.length, symbols.length);
  const lines = [];
  if (data.config_error) lines.push(`watchlist.toml: ${data.config_error}`);
  if (data.accounts_error) lines.push(data.accounts_error);
  if ((data.errors ?? []).length) lines.push(`Could not update: ${data.errors.join('; ')}`);
  const caption = $('o-watch-errors');
  caption.hidden = !lines.length;
  caption.textContent = lines.join(' · ');
}

// --- sparklines -----------------------------------------------------------------------

function drawSparks(data) {
  for (const el of document.querySelectorAll('#v-overview [data-spark]')) {
    const sparks = data.sparks?.[el.dataset.sym];
    const kind = el.dataset.spark;
    if (kind === 'day') {
      const move = rowOf(data.day, el.dataset.sym)?.move ?? 0;
      const color = getComputedStyle(document.documentElement).getPropertyValue(move > 0 ? '--up' : move < 0 ? '--down' : '--ink-2').trim();
      spark(el, sparks?.intraday, { kind: 'intraday', prevClose: sparks?.prev_close ?? null, color, tip: true });
    } else {
      spark(el, sparks?.daily, { kind: 'daily', averages: kind === 'trend', tip: kind === 'trend' });
    }
  }
}

// --- the tab --------------------------------------------------------------------------

function render(data) {
  if (removal.symbol && !watchSymbols(data).includes(removal.symbol)) Object.assign(removal, { symbol: null, error: null });
  renderTrend(data);
  renderDay(data);
  renderDips(data);
  renderEvents(data);
  renderAccounts(data);
  renderTake(data);
  renderWatchlist(data);
  drawSparks(data);
}

$('refresh-analysis').addEventListener('click', () => {
  if (!take.starting) startResearch();
});


// --- watchlist editing (A12) -------------------------------------------------------------

/** Redraws only the watchlist (a removal asked, cancelled or failed; a new sort or search), keeping its scroll
    position, or from the top when `toTop`. */
function redrawWatchlist(toTop = false) {
  if (!state.data) return;
  const list = $('o-watch');
  const top = toTop ? 0 : list.scrollTop;
  clearCharts(list);
  renderWatchlist(state.data);
  for (const el of list.querySelectorAll('[data-spark]')) spark(el, state.data.sparks?.[el.dataset.sym]?.daily, { kind: 'daily' });
  list.scrollTop = top;
}

async function removeTicker(symbol) {
  Object.assign(removal, { busy: true, error: null });
  redrawWatchlist();
  try {
    await api(`/api/watchlist/${encodeURIComponent(symbol)}`, { method: 'DELETE' });
    Object.assign(removal, { symbol: null, busy: false });
    await refresh();
  } catch (error) {
    Object.assign(removal, { busy: false, error: `Could not remove ${symbol}: ${error.message}` });
    redrawWatchlist();
  }
}

// The × and the confirmation act here, before the row's own click (which opens the ticker) reaches app.js.
$('o-watch').addEventListener('click', event => {
  const rm = event.target.closest('[data-rm]');
  const answer = event.target.closest('[data-remove]');
  if (!rm && !answer && !event.target.closest('[data-confirm]')) return;
  event.stopPropagation();
  if (rm) {
    Object.assign(removal, { symbol: rm.dataset.rm, busy: false, error: null });
    redrawWatchlist();
    $('o-watch').querySelector('[data-remove="no"]')?.focus();
  } else if (answer && !removal.busy) {
    if (answer.dataset.remove === 'yes') {
      removeTicker(removal.symbol);
    } else {
      Object.assign(removal, { symbol: null, error: null });
      redrawWatchlist();
    }
  }
});
$('o-watch').closest('section').addEventListener('click', event => sort.click(event));
$('o-watch').addEventListener('keydown', event => {
  if (event.target.closest('[data-rm], [data-remove]')) event.stopPropagation();  // a button, not the row
});

const form = $('add-form');

function addMessage(text, warn = true) {
  $('add-msg').textContent = text;
  $('add-msg').classList.toggle('warn', warn);
}

function openForm(open) {
  form.hidden = !open;
  $('add-ticker').setAttribute('aria-expanded', String(open));
  if (open) {
    addMessage('', false);
    $('add-symbol').focus();
  } else {
    form.reset();
    $('add-tracks-label').hidden = true;
  }
}

$('add-ticker').addEventListener('click', () => openForm(form.hidden));
$('add-cancel').addEventListener('click', () => openForm(false));
$('add-kind').addEventListener('change', () => {
  $('add-tracks-label').hidden = $('add-kind').value !== 'leveraged';
});
form.addEventListener('submit', async event => {
  event.preventDefault();
  const symbol = $('add-symbol').value.trim();
  const kind = $('add-kind').value;
  const tracks = kind === 'leveraged' ? $('add-tracks').value.trim() : '';
  if (!symbol) {
    addMessage(SYMBOL_HELP);
    $('add-symbol').focus();
    return;
  }
  if (kind === 'leveraged' && !tracks) {
    addMessage(TRACKS_HELP);
    $('add-tracks').focus();
    return;
  }
  $('add-submit').disabled = true;
  addMessage('Checking Yahoo…', false);
  try {
    await api('/api/watchlist', { method: 'POST', body: { symbol, kind, tracks } });
    openForm(false);
    await refresh();
  } catch (error) {
    addMessage(error.message);
  } finally {
    $('add-submit').disabled = false;
  }
});

// The Overview has no selected row: a ticker opens in the Trend or Day trade tab (app.js handles data-go).
export default { render, filter: () => redrawWatchlist(true), select() {} };

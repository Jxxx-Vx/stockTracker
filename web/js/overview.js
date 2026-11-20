/* The Overview tab (addendum A5): trend picks with On deck, day-trade picks, Coming up, Claude's take and the
   watchlist. Everything shown is the /api/dashboard payload's own numbers and wording. */

import { refresh, state } from '../app.js';
import { spark } from './charts.js';
import {
  ago, api, changeTag, dayLabel, duration, esc, md, money, planLine, ptClock, safeLink, scoreBar, setupTag,
} from './util.js';

const ON_DECK_SHOWN = 3;
const STALE_TAKE = 'This analysis is from yesterday. The numbers have moved since.';
const NO_TREND_PICKS = 'Nothing passes the 200-day filter today.';
const NO_DAY_PICKS = 'No clean setups right now';
const QUIET_DAY = 'Nothing on your list is moving much today.';
const START_WAIT_MS = 20_000;  // how long a launched research run has to show up before it counts as failed
const START_POLL_MS = 2_000;
const $ = id => document.getElementById(id);

const take = { starting: false, error: null };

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

// --- trend picks and On deck -----------------------------------------------------------

function trendPick(data, symbol, i) {
  const row = rowOf(data.trend, symbol) ?? {};
  const { price, move } = quote(data, symbol);
  const flags = (row.flags ?? []).map(f => `<span class="flag">⚠ ${esc(f)}</span>`).join(' ');
  return `<div class="pick" ${go('trend', symbol)}>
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
  return `<div class="pick" ${go('day', symbol)}>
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

/** Why a name most in play isn't a pick, in the server's words: its badge, or its plan's call. */
function notPickedBecause(data, symbol) {
  const badge = data.day_badges?.[symbol];
  const plan = data.day_plans?.[symbol];
  if (badge === 'Skip' && plan?.headline) {
    return plan.headline.replace(/^Skip: /, 'skip: ') + (plan.stale ? ', stale' : '');
  }
  if (badge === 'In play' && plan?.headline) return plan.headline + (plan.stale ? ' (stale)' : '');
  return badge ?? 'no plan';
}

/** "Most in play: AGQ, SLV, NVDA (all skips: poor reward vs risk)", or each name with its own reason. */
function mostInPlay(data) {
  const symbols = data.most_in_play ?? [];
  const reasons = symbols.map(s => notPickedBecause(data, s));
  if (symbols.length > 1 && reasons.every(r => r === reasons[0])) {
    const shared = reasons[0].startsWith('skip: ') ? `all skips: ${reasons[0].slice(6)}` : `all: ${reasons[0]}`;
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
    html = `<div class="empty"><b>${esc(NO_DAY_PICKS)}</b><br>${esc(mostInPlay(data))}</div>`;
  } else {
    html = `<div class="empty">${esc(QUIET_DAY)}</div>`;
  }
  $('o-day').innerHTML = html;
  const from = planSession(data);
  $('o-day-sub').textContent = from ? `most in play · ${from}` : 'most in play with a valid plan';
}

// --- coming up ------------------------------------------------------------------------

const capital = text => (text ? text[0].toUpperCase() + text.slice(1) : '');

function eventRow(data, event) {
  const tickers = event.tickers ?? [];
  const tag = tickers.length
    ? tickers.map(t => (data.tickers?.[t]
      ? `<button class="symlink" type="button" data-go="${tabFor(data, t)}" data-sym="${esc(t)}">${esc(t)}</button>`
      : `<b>${esc(t)}</b>`)).join(' ')
    : esc(capital(event.kind));
  const notes = [event.estimated && !/estimated/i.test(event.title) ? 'date estimated' : '', event.confirmed === false ? 'unconfirmed' : '']
    .filter(Boolean);
  return `<div class="ev"><span class="time">${esc(capital(event.time_label))}</span>`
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
    notes.push(`The last research run failed: ${research.message || 'no reason given'}.${analysis.exists ? ' This is the analysis from before it.' : ''}`);
  }
  if (analysis.exists && analysis.stale) notes.push(STALE_TAKE);
  const body = analysis.exists && analysis.markdown ? `<div class="prose">${md(analysis.markdown)}</div>` : '<p class="muted">No analysis yet.</p>';
  $('o-take').innerHTML = notes.map(n => `<p class="take-note warn">${esc(n)}</p>`).join('') + body;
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
  const row = rowOf(data.trend, symbol);
  const { price, move } = quote(data, symbol);
  const score = row?.total != null ? scoreBar(row.total, !row.passes_gate) : '';
  return `<div class="wrow" ${go(tabFor(data, symbol), symbol)} title="${esc(name(data, symbol))}">
    <span class="tk">${esc(symbol)}</span>
    <span class="st">${score}${setupTag(symbol, data)}</span>
    <span class="num">${money(price)}</span><span class="num">${changeTag(move)}</span>
    <span class="spark" data-spark="watch" data-sym="${esc(symbol)}"></span>
  </div>`;
}

function renderWatchlist(data) {
  const symbols = (data.trend ?? []).map(r => r.symbol);
  for (const symbol of Object.keys(data.tickers ?? {})) if (!symbols.includes(symbol)) symbols.push(symbol);
  $('o-watch-sub').textContent = `${symbols.length} tickers`;
  $('o-watch').innerHTML = symbols.map(s => watchRow(data, s)).join('') || '<div class="empty">No tickers yet.</div>';
  const lines = [];
  if (data.config_error) lines.push(`watchlist.toml: ${data.config_error}`);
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
  renderTrend(data);
  renderDay(data);
  renderEvents(data);
  renderTake(data);
  renderWatchlist(data);
  drawSparks(data);
}

$('refresh-analysis').addEventListener('click', () => {
  if (!take.starting) startResearch();
});

// The Overview has no selected row: a ticker opens in the Trend or Day trade tab (app.js handles data-go).
export default { render, select() {} };

/* The page shell: the header (status line, search box, market mood, banner, Refresh now), the five tabs, polling
   and the tab registry. Each tab is a module under js/ that exports {render(data), select(symbol), filter()} and
   is registered below; only the tab on screen is re-rendered when new data arrives, and every panel keeps its
   scroll position. filter() redraws the tab's lists for a new search (A22); each tab keeps its own query.

   Compact (the header's toggle) is presentation only: body.compact and styles.css hide the secondary detail,
   and each tab's compact-only blocks show a one-line summary from the same payload. It is saved in the browser
   (through tables.js) and outlives every refresh.

   Every number and sentence shown comes from the server's payload; this file only places it. */

import { api, esc } from './js/util.js';
import { clearCharts } from './js/charts.js';
import { readFlag, writeFlag } from './js/tables.js';
import accounts from './js/accounts.js';
import day from './js/day.js';
import news from './js/news.js';
import overview from './js/overview.js';
import trend from './js/trend.js';

const TABS = ['overview', 'trend', 'day', 'news', 'accounts'];
const DEFAULT_POLL_SECONDS = 60;
const RESEARCH_POLL_MS = 15_000;
const $ = id => document.getElementById(id);
const PLACEHOLDERS = {
  overview: 'Search the watchlist', trend: 'Search ticker or name', day: 'Search ticker or name',
  news: 'Search headlines', accounts: 'Search tickers in accounts',
};

/** What the page shows: the latest /api/dashboard payload, the tab on screen and each tab's selection (a symbol;
    on News the filter chip, null for All; on Accounts the selected row's id) and each tab's search text. Keys are
    the tab names. */
export const state = {
  data: null, tab: 'overview', selected: { trend: null, day: null, news: null, accounts: null },
  search: { overview: '', trend: '', day: '', news: '', accounts: '' },
};

const tabs = new Map();
const rendered = new Set();  // tabs drawn from the current state.data
const filtered = {};          // each tab's last "Filtered: N of M", while it has a query
// Banner text from a failed Refresh now (kept through the refresh that follows it, cleared by the next
// successful poll), or from a failed poll.
const notes = { action: null, actionKeep: false, fetch: null };
let pollTimer = null;
let researchTimer = null;
let inFlight = null;   // the running refresh
let followUp = null;   // the one refresh queued behind it

/** Adds a tab: `render(data)` draws its view from the dashboard payload, `select(symbol)` selects a row. */
export function registerTab(name, tab) {
  tabs.set(name, tab);
}

/** Shows a tab, selecting `symbol` in it when given (a ticker opened from another tab). `view` narrows the
    selection where a tab lists a symbol twice (the Trend tab's dip buys). */
export function show(tab, symbol, view) {
  if (!TABS.includes(tab)) return;
  state.tab = tab;
  for (const button of document.querySelectorAll('nav [data-tab]')) {
    button.setAttribute('aria-selected', String(button.dataset.tab === tab));
  }
  for (const view of document.querySelectorAll('main.view')) view.classList.toggle('on', view.id === `v-${tab}`);
  if (symbol && tab in state.selected) state.selected[tab] = symbol;
  const box = $('search');
  box.value = state.search[tab];
  box.placeholder = PLACEHOLDERS[tab];
  box.setAttribute('aria-label', PLACEHOLDERS[tab]);
  paintFiltered();
  if (state.data && !rendered.has(tab)) renderTab(tab);
  if (symbol) tabs.get(tab)?.select?.(symbol, view);
}

/** Fetches /api/dashboard again and re-renders the header and the tab on screen. A call made while one is
    running queues a single follow-up (so a Refresh now is never swallowed) and resolves when that is done. */
export function refresh() {
  if (inFlight) {
    followUp ??= inFlight.then(() => {
      followUp = null;
      return refresh();
    });
    return followUp;
  }
  inFlight = load().finally(() => {
    inFlight = null;
  });
  return inFlight;
}

async function load() {
  try {
    state.data = await api('/api/dashboard');
    notes.fetch = null;
    if (notes.actionKeep) notes.actionKeep = false;
    else notes.action = null;
    rendered.clear();
    renderHeader();
    renderTab(state.tab);
    watchResearch();
  } catch (error) {
    notes.fetch = `Could not load the dashboard: ${error.message}`;
    renderBanner();
  } finally {
    schedulePoll();
  }
}

function schedulePoll() {
  clearTimeout(pollTimer);
  const seconds = state.data?.poll_seconds || DEFAULT_POLL_SECONDS;
  pollTimer = setTimeout(refresh, seconds * 1000);
}

/** While research runs, asks /api/research/status every 15 s (each check scheduled when the last one has
    answered) and refreshes once it stops. */
function watchResearch() {
  if (!state.data?.research?.is_running || researchTimer) return;
  const check = async () => {
    let running = true;
    try {
      running = (await api('/api/research/status')).is_running;
    } catch {
      // try again at the next check; the dashboard poll reports a dead server
    }
    if (running) {
      researchTimer = setTimeout(check, RESEARCH_POLL_MS);
      return;
    }
    researchTimer = null;
    refresh();
  };
  researchTimer = setTimeout(check, RESEARCH_POLL_MS);
}

/** Re-renders a tab, keeping the scroll position of every scrolling panel in its view. */
function renderTab(name) {
  const view = $(`v-${name}`);
  const tab = tabs.get(name);
  if (!view || !tab || !state.data) return;
  const scrolled = [...view.querySelectorAll('[id]')].filter(el => el.scrollTop > 0).map(el => [el.id, el.scrollTop]);
  clearCharts(view);
  tab.render(state.data);
  for (const [id, top] of scrolled) {
    const el = $(id);
    if (el) el.scrollTop = top;
  }
  rendered.add(name);
}

// --- search (A22) -------------------------------------------------------------------------

/** A tab's search text as compared: trimmed and lower case ('' for none). */
export function searchFor(tab) {
  return state.search[tab].trim().toLowerCase();
}

/** Records how many of a tab's rows its search shows; the header says "Filtered: N of M" while it has one. */
export function setFiltered(tab, shown, total) {
  filtered[tab] = searchFor(tab) ? { shown, total } : null;
  if (tab === state.tab) paintFiltered();
}

function paintFiltered() {
  const f = filtered[state.tab];
  const count = $('search-count');
  count.hidden = !f;
  count.textContent = f ? `Filtered: ${f.shown} of ${f.total}` : '';
}

/** The tab on screen takes the box's text and redraws its lists. */
function applySearch(text) {
  const tab = state.tab;
  state.search[tab] = text;
  if (!searchFor(tab)) filtered[tab] = null;
  if (state.data && rendered.has(tab)) tabs.get(tab)?.filter?.();
  paintFiltered();
}

function clearSearch() {
  const box = $('search');
  if (!box.value && !state.search[state.tab]) return false;
  box.value = '';
  applySearch('');
  return true;
}

// --- header ---------------------------------------------------------------------------

function renderHeader() {
  const data = state.data;
  const [first, ...rest] = (data.status_line ?? '').split(' · ');
  const asOf = first.match(/^(Data as of )(.+)$/);
  const lead = asOf ? `${esc(asOf[1])}<b>${esc(asOf[2])}</b>` : esc(first);
  $('status').innerHTML = [lead, ...rest.map(esc)].join('<span class="sep"> · </span>');
  renderMood(data.mood);
  renderBanner();
}

/** The mood line, "Market: Risk-off · S&P below 50-day … · VIX 24.1 ▲", coloured by the mood. */
function renderMood(mood) {
  const bar = $('moodbar');
  bar.dataset.mood = mood?.mood ?? 'Unknown';
  const line = mood?.line ?? 'Market: no data';
  const [head, ...details] = line.split(' · ');
  const word = head.match(/^Market: (.+)$/);
  $('mood').innerHTML = word
    ? `<span class="mood-k">Market:</span><span class="mood-v">${esc(word[1])}</span>`
      + (details.length ? `<span class="mood-d">${details.map(d => `<span class="dot">·</span>${esc(d)}`).join('')}</span>` : '')
    : `<span class="mood-d">${esc(line)}</span>`;
}

/** The warning at the right of the mood strip: a failed Refresh now, a failed poll, or the server's
    stale-data / fetch-error banner. */
function renderBanner() {
  const text = notes.action ?? notes.fetch ?? state.data?.banner ?? null;
  const banner = $('banner');
  banner.hidden = !text;
  banner.textContent = text ?? '';
  banner.title = text ?? '';
}

async function refreshNow(button) {
  button.disabled = true;
  button.textContent = 'Refreshing…';
  notes.action = null;
  renderBanner();
  try {
    await api('/api/refresh', { method: 'POST' });
  } catch (error) {
    notes.action = `Refresh failed: ${error.message}`;
    notes.actionKeep = true;  // shown through the refresh below; the next successful poll clears it
  }
  button.disabled = false;
  button.textContent = 'Refresh now';
  await refresh();
  renderBanner();
}

// --- compact view ---------------------------------------------------------------------

/** Turns the compact view on or off: the body class, the button's label and pressed state, the saved setting,
    and the tab on screen drawn again (its charts take the new layout's size). */
function setCompact(on, save = true) {
  document.body.classList.toggle('compact', on);
  const button = $('compact');
  button.textContent = on ? 'Full view' : 'Compact';
  button.setAttribute('aria-pressed', String(on));
  if (save) writeFlag('compact', on);
  rendered.clear();
  if (state.data) renderTab(state.tab);
}

// --- wiring ---------------------------------------------------------------------------

function wire() {
  document.querySelector('nav').addEventListener('click', event => {
    const button = event.target.closest('[data-tab]');
    if (button) show(button.dataset.tab);
  });
  $('refresh-now').addEventListener('click', event => refreshNow(event.currentTarget));
  $('compact').addEventListener('click', () => setCompact(!document.body.classList.contains('compact')));
  $('search').addEventListener('input', event => applySearch(event.currentTarget.value));
  // Esc clears the search: in the box, or anywhere but another form field (the add-ticker form keeps its own).
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    const inBox = event.target === $('search');
    if (!inBox && event.target.closest?.('input, select, textarea')) return;
    if (clearSearch() || inBox) event.preventDefault();
  });
  // A ticker anywhere: data-go names the tab that opens it, data-sym the symbol.
  document.addEventListener('click', event => {
    const target = event.target.closest('[data-go]');
    if (target) show(target.dataset.go, target.dataset.sym, target.dataset.view);
  });
  // Rows drawn as role="button" act like buttons for the keyboard too.
  document.addEventListener('keydown', event => {
    if ((event.key === 'Enter' || event.key === ' ') && event.target.matches('[role="button"][data-go]')) {
      event.preventDefault();
      event.target.click();
    }
  });
}

registerTab('overview', overview);
registerTab('trend', trend);
registerTab('day', day);
registerTab('news', news);
registerTab('accounts', accounts);
setCompact(readFlag('compact'), false);
wire();
refresh();

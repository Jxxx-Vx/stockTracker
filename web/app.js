/* The page shell: the header (status line, market mood, banner, Refresh now), the five tabs, polling and the
   tab registry. Each tab is a module under js/ that exports {render(data), select(symbol)} and is registered
   below; only the tab on screen is re-rendered when new data arrives, and every panel keeps its scroll position.

   Every number and sentence shown comes from the server's payload; this file only places it. */

import { api, esc } from './js/util.js';
import { clearCharts } from './js/charts.js';
import overview from './js/overview.js';

const TABS = ['overview', 'trend', 'day', 'news', 'accounts'];
const DEFAULT_POLL_SECONDS = 60;
const RESEARCH_POLL_MS = 15_000;
const $ = id => document.getElementById(id);

/** What the page shows: the latest /api/dashboard payload, the tab on screen and each list's selected row. */
export const state = { data: null, tab: 'overview', selected: { trend: null, day: null, account: null } };

const tabs = new Map();
const rendered = new Set();  // tabs drawn from the current state.data
const notes = { action: null, fetch: null };  // banner text from a failed Refresh now, or a failed poll
let pollTimer = null;
let researchTimer = null;
let refreshing = false;

/** Adds a tab: `render(data)` draws its view from the dashboard payload, `select(symbol)` selects a row. */
export function registerTab(name, tab) {
  tabs.set(name, tab);
}

/** Shows a tab, selecting `symbol` in it when given (a ticker opened from another tab). */
export function show(tab, symbol) {
  if (!TABS.includes(tab)) return;
  state.tab = tab;
  for (const button of document.querySelectorAll('nav [data-tab]')) {
    button.setAttribute('aria-selected', String(button.dataset.tab === tab));
  }
  for (const view of document.querySelectorAll('main.view')) view.classList.toggle('on', view.id === `v-${tab}`);
  if (symbol && tab in state.selected) state.selected[tab] = symbol;
  if (state.data && !rendered.has(tab)) renderTab(tab);
  if (symbol) tabs.get(tab)?.select?.(symbol);
}

/** Fetches /api/dashboard again and re-renders the header and the tab on screen. */
export async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    state.data = await api('/api/dashboard');
    notes.fetch = null;
    rendered.clear();
    renderHeader();
    renderTab(state.tab);
    watchResearch();
  } catch (error) {
    notes.fetch = `Could not load the dashboard: ${error.message}`;
    renderBanner();
  } finally {
    refreshing = false;
    schedulePoll();
  }
}

function schedulePoll() {
  clearTimeout(pollTimer);
  const seconds = state.data?.poll_seconds || DEFAULT_POLL_SECONDS;
  pollTimer = setTimeout(refresh, seconds * 1000);
}

/** While research runs, asks /api/research/status every 15 s and refreshes once it stops. */
function watchResearch() {
  if (!state.data?.research?.is_running || researchTimer) return;
  researchTimer = setInterval(async () => {
    try {
      const status = await api('/api/research/status');
      if (status.is_running) return;
    } catch {
      return;  // try again at the next tick; the dashboard poll reports a dead server
    }
    clearInterval(researchTimer);
    researchTimer = null;
    refresh();
  }, RESEARCH_POLL_MS);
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
  }
  button.disabled = false;
  button.textContent = 'Refresh now';
  await refresh();
  renderBanner();
}

// --- wiring ---------------------------------------------------------------------------

function wire() {
  document.querySelector('nav').addEventListener('click', event => {
    const button = event.target.closest('[data-tab]');
    if (button) show(button.dataset.tab);
  });
  $('refresh-now').addEventListener('click', event => refreshNow(event.currentTarget));
  // A ticker anywhere: data-go names the tab that opens it, data-sym the symbol.
  document.addEventListener('click', event => {
    const target = event.target.closest('[data-go]');
    if (target) show(target.dataset.go, target.dataset.sym);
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
wire();
refresh();

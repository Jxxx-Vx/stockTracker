/* The page shell: the header (status line, search box, market mood, banner, Refresh now), the seven tabs, polling
   and the tab registry. Each tab is a module under js/ that exports {render(data), select(symbol), filter()} and
   is registered below; only the tab on screen is re-rendered when new data arrives, and every panel keeps its
   scroll position. filter() redraws the tab's lists for a new search (A22); each tab keeps its own query.

   Compact (the header's toggle) is presentation only: body.compact and styles.css hide the secondary detail,
   and each tab's compact-only blocks show a one-line summary from the same payload. It is saved in the browser
   (through tables.js) and outlives every refresh.

   Auto (the header button) opens a popover with the server's switches, saved in data/settings.json through
   /api/settings: auto research (6:10 AM and the catch-up at login), auto price updates (the 5-minute loop, and
   so the simulated trading) and who writes the research: the provider (Claude Code, OpenAI, Gemini, the Anthropic
   API or an OpenAI-compatible endpoint), whether each is set up (never a key: the server sends only "key found" or
   what to set), and the model, a suggestion or "Other…" for any name. Esc or a click outside closes it. It also holds "My
   position sizing" (the user's account size, max per stock, risk per trade and market scaling) for the plan
   cards' "Your position"; a change there reloads the data so the open pane shows the new shares.

   The mood line under the header ends with a breadth part (js/breadth.js); clicking the line opens a popover
   with every breadth metric, the sector leaders and laggards and the reason lines. Esc or a click outside
   closes it too.

   Every number and sentence shown comes from the server's payload; this file only places it. */

import { api, duration, esc, money } from './js/util.js';
import { breadthPart, breadthPop } from './js/breadth.js';
import { clearCharts } from './js/charts.js';
import { readFlag, writeFlag } from './js/tables.js';
import accounts from './js/accounts.js';
import day from './js/day.js';
import news from './js/news.js';
import overview from './js/overview.js';
import trend from './js/trend.js';
import traders from './js/traders.js';
import journal from './js/journal.js';
import { singleTab } from './js/singletab.js';
import './js/hovercard.js';

const TABS = ['overview', 'trend', 'day', 'news', 'accounts', 'traders', 'journal'];
const DEFAULT_POLL_SECONDS = 60;
const RESEARCH_POLL_MS = 15_000;
const $ = id => document.getElementById(id);
const PLACEHOLDERS = {
  overview: 'Search the watchlist', trend: 'Search ticker or name', day: 'Search ticker or name',
  news: 'Search headlines', accounts: 'Search tickers in accounts', traders: 'Search traders or strategies',
  journal: 'Search runs, headlines or tickers',
};

/** What the page shows: the latest /api/dashboard payload, the tab on screen and each tab's selection (a symbol;
    on News the filter chip, null for All; on Accounts the selected row's id) and each tab's search text. Keys are
    the tab names. */
export const state = {
  data: null, tab: 'overview', selected: { trend: null, day: null, news: null, accounts: null, traders: null },
  search: { overview: '', trend: '', day: '', news: '', accounts: '', traders: '', journal: '' },
  typingModel: false, // the Auto menu's "Other…" model field is open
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

/** Records how many of a tab's rows its search shows; the header says "Filtered: N of M" while it has one, or
    while the tab's own filters are `active` (the Traders tab's chips and toggles). */
export function setFiltered(tab, shown, total, active = false) {
  filtered[tab] = searchFor(tab) || active ? { shown, total } : null;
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
  const autoOff = data.settings?.auto_refresh === false ? ['<span class="autooff">Auto updates off</span>'] : [];
  $('status').innerHTML = [lead, ...autoOff, ...rest.map(esc)].join('<span class="sep"> · </span>');
  renderMood(data.mood);
  renderAuto();
  renderBanner();
}

/** The mood line, "Market: Risk-off · S&P below 50-day … · VIX 24.1 ▲", coloured by the mood, then the breadth
    part, "Breadth: Weak · Narrow · 3/11 sectors > 50-day · VIX rising · term inverted". A click opens the breadth
    popover (drawn again on every poll while open). */
function renderMood(mood) {
  const bar = $('moodbar');
  bar.dataset.mood = mood?.mood ?? 'Unknown';
  const line = mood?.line ?? 'Market: no data';
  const [head, ...details] = line.split(' · ');
  const word = head.match(/^Market: (.+)$/);
  $('mood').innerHTML = (word
    ? `<span class="mood-k">Market:</span><span class="mood-v">${esc(word[1])}</span>`
      + (details.length ? `<span class="mood-d">${details.map(d => `<span class="dot">·</span>${esc(d)}`).join('')}</span>` : '')
    : `<span class="mood-d">${esc(line)}</span>`) + breadthPart(mood?.breadth);
  if (!$('breadth-pop').hidden) $('breadth-pop').innerHTML = breadthPop(mood);
}

function openBreadthPop() {
  $('breadth-pop').innerHTML = breadthPop(state.data?.mood);
  $('breadth-pop').hidden = false;
  $('mood').setAttribute('aria-expanded', 'true');
}

function closeBreadthPop() {
  if ($('breadth-pop').hidden) return false;
  $('breadth-pop').hidden = true;
  $('mood').setAttribute('aria-expanded', 'false');
  return true;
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

// --- Auto: the server's automatic research and price updates, and the research model ---------------------------

/** The button's label, the popover's switches and model choice, and the last run's model, time and cost, from
    the payload's `settings` and `research`. */
function renderAuto() {
  const settings = state.data?.settings;
  if (!settings) return;
  const ready = settings.research_ready ?? settings.claude !== false;
  const research = ready && settings.auto_research;
  const on = [research, settings.auto_refresh].filter(Boolean).length;
  const button = $('auto');
  button.textContent = 'Settings';
  button.title = `Settings · automatic updates ${on === 2 ? 'on' : on === 0 ? 'off' : 'partly on'}`;
  button.classList.toggle('off', on < 2);
  $('auto-research').checked = research;
  $('auto-research').disabled = !ready;
  $('auto-noclaude').hidden = ready;
  $('auto-noclaude').textContent = ready ? '' : `${settings.research_note ?? 'Research is not set up'}. Research is off; everything else works without it.`;
  $('auto-refresh').checked = settings.auto_refresh;
  $('auto-wake').checked = Boolean(settings.wake_for_market);
  $('auto-wake').disabled = settings.wake?.supported === false;
  $('auto-wake-note').textContent = settings.wake?.note ?? '';
  renderProviders(settings);
  const select = $('auto-model');
  const models = settings.models ?? [];
  // a model off the list (typed in, or watchlist.toml's) shows as itself until another is chosen
  const listed = models.some(m => m.id === settings.research_model);
  const options = (listed ? '' : `<option value="${esc(settings.research_model)}">${esc(settings.research_model)}</option>`)
    + models.map(m => `<option value="${esc(m.id)}">${esc(m.label)}</option>`).join('')
    + `<option value="${OTHER}">Other…</option>`;
  if (select.dataset.options !== options) {
    select.innerHTML = options;
    select.dataset.options = options;
  }
  if (!state.typingModel) select.value = settings.research_model;
  $('auto-lastrun').innerHTML = lastRun(state.data.research, settings.providers ?? []);
  renderSizing(settings);
}

const OTHER = '__other__';
const NO_WEB = ' · no web search';
const providerState = p => (p.usable ? `Ready${p.web_search ? '' : NO_WEB}` : 'Not set up');

/** The Provider select and the one-line status of each provider ("key found", or what to set in .env). */
function renderProviders(settings) {
  const rows = settings.providers ?? [];
  const select = $('auto-provider');
  const options = rows.map(p => `<option value="${esc(p.id)}">${esc(p.label)}${p.usable ? '' : ' (not set up)'}</option>`).join('');
  if (select.dataset.options !== options) {
    select.innerHTML = options;
    select.dataset.options = options;
  }
  select.value = settings.research_provider ?? 'claude-cli';
  // One short line each (a dot, the name, Ready / Not set up); the full note, e.g. what to set in .env, is the tooltip.
  $('auto-providers').innerHTML = rows.map(p => `<li class="${p.usable ? 'ok' : 'no'}${p.chosen ? ' chosen' : ''}" title="${esc(p.note)}">`
    + `<i class="pdot"></i><span>${esc(p.label.split(' (')[0])}</span><em>${providerState(p)}</em></li>`).join('');
}

/** The Model select: a suggestion saves at once; "Other…" shows a text field that saves on Enter or leaving it. */
function chooseModel(value) {
  const other = $('auto-model-other');
  if (value !== OTHER) {
    other.hidden = true;
    state.typingModel = false;
    saveSetting({ research_model: value });
    return;
  }
  state.typingModel = true;
  other.hidden = false;
  other.value = '';
  other.focus();
}

async function saveOtherModel() {
  const other = $('auto-model-other');
  const name = other.value.trim();
  state.typingModel = false;
  other.hidden = true;
  if (name) await saveSetting({ research_model: name });
  else renderHeader();
}

// My position sizing: each number field and its setting. A field being typed in is left alone.
const SIZING_FIELDS = [['ms-account', 'account_size'], ['ms-max', 'max_per_stock_pct'], ['ms-risk', 'risk_per_trade_pct']];

function renderSizing(settings) {
  for (const [id, key] of SIZING_FIELDS) {
    const input = $(id);
    if (document.activeElement !== input) input.value = settings[key] ?? '';
  }
  $('ms-scale').checked = settings.scale_for_market !== false;
}

/** A sizing field's value to save: a number, or null for an empty account size (which hides "Your position");
    undefined when the text isn't a number (the field goes back to the saved value). */
function sizingValue(id, text) {
  const trimmed = text.trim();
  if (trimmed === '') return id === 'ms-account' ? null : undefined;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : undefined;
}

async function saveSizing(id, key) {
  // A number field reads '' for text that isn't a number: that is a typo, not a request to clear the field.
  const value = $(id).validity.badInput ? undefined : sizingValue(id, $(id).value);
  if (value === undefined) {
    renderSizing(state.data?.settings ?? {});
    return;
  }
  if (await saveSetting({ [key]: value })) refresh();
}

/** "Last run: OpenAI · GPT-6.2 Sol · 11 min · $3.03" from the research status, or '' before any run has finished.
    A cost the provider's prices don't cover shows as "cost unknown". */
function lastRun(research, providers) {
  if (!research?.finished_at) return '';
  const provider = providers.find(p => p.id === (research.provider ?? 'claude-cli'));
  const known = provider?.models.find(m => m.id === research.model);
  const name = known ? known.label.split(' (')[0] : research.model;
  const cost = research.cost_usd == null ? (research.provider && research.provider !== 'claude-cli' ? 'cost unknown' : '') : money(research.cost_usd);
  const parts = [provider ? provider.label.split(' (')[0] : '', name, duration(research.duration_seconds), cost];
  return `Last run: ${parts.filter(Boolean).map(esc).join(' · ')}`;
}

function openAutoPop() {
  $('auto-pop').hidden = false;
  $('auto').setAttribute('aria-expanded', 'true');
}

function closeAutoPop() {
  if ($('auto-pop').hidden) return false;
  $('auto-pop').hidden = true;
  $('auto').setAttribute('aria-expanded', 'false');
  return true;
}

/** Saves one change; the answer (every setting) redraws the header. A refusal shows in the popover and the
    switches go back to the saved state. True when it was saved. */
async function saveSetting(change) {
  const error = $('auto-error');
  error.hidden = true;
  let ok = false;
  try {
    const saved = await api('/api/settings', { method: 'POST', body: change });
    if (state.data) state.data.settings = saved;
    ok = true;
  } catch (failure) {
    error.textContent = `Could not save: ${failure.message}`;
    error.hidden = false;
  }
  if (state.data) renderHeader();
  return ok;
}

// --- wiring ---------------------------------------------------------------------------

function wire() {
  document.querySelector('nav').addEventListener('click', event => {
    const button = event.target.closest('[data-tab]');
    if (button) show(button.dataset.tab);
  });
  $('refresh-now').addEventListener('click', event => refreshNow(event.currentTarget));
  $('compact').addEventListener('click', () => setCompact(!document.body.classList.contains('compact')));
  $('auto').addEventListener('click', () => {
    if (!closeAutoPop()) openAutoPop();
  });
  $('auto-research').addEventListener('change', event => saveSetting({ auto_research: event.currentTarget.checked }));
  $('auto-refresh').addEventListener('change', event => saveSetting({ auto_refresh: event.currentTarget.checked }));
  $('auto-wake').addEventListener('change', event => saveSetting({ wake_for_market: event.currentTarget.checked }));
  $('auto-provider').addEventListener('change', event => {
    $('auto-model-other').hidden = true;
    state.typingModel = false;
    // the Overview's Refresh analysis follows the provider, so the whole page redraws
    saveSetting({ research_provider: event.currentTarget.value }).then(ok => ok && refresh());
  });
  $('auto-model').addEventListener('change', event => chooseModel(event.currentTarget.value));
  $('auto-model-other').addEventListener('keydown', event => {
    if (event.key === 'Enter') { event.preventDefault(); saveOtherModel(); }
    if (event.key === 'Escape') { event.stopPropagation(); event.currentTarget.value = ''; saveOtherModel(); }
  });
  $('auto-model-other').addEventListener('blur', () => { if (state.typingModel) saveOtherModel(); });
  for (const [id, key] of SIZING_FIELDS) $(id).addEventListener('change', () => saveSizing(id, key));
  $('ms-scale').addEventListener('change', async event => {
    if (await saveSetting({ scale_for_market: event.currentTarget.checked })) refresh();
  });
  $('mood').addEventListener('click', () => {
    if (!closeBreadthPop()) openBreadthPop();
  });
  // A click outside the Auto button or the mood line and its popover closes that popover.
  document.addEventListener('click', event => {
    if (!$('autobox').contains(event.target)) closeAutoPop();
    if (!$('moodbox').contains(event.target)) closeBreadthPop();
  });
  $('search').addEventListener('input', event => applySearch(event.currentTarget.value));
  // Esc clears the search: in the box, or anywhere but another form field (the add-ticker form keeps its own).
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    if (closeAutoPop()) {
      event.preventDefault();
      $('auto').focus();
      return;
    }
    if (closeBreadthPop()) {
      event.preventDefault();
      $('mood').focus();
      return;
    }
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
registerTab('traders', traders);
registerTab('journal', journal);
setCompact(readFlag('compact'), false);
wire();
singleTab({ onDuplicate: () => {
  notes.action = 'The tracker is already open in another tab. You can close this one.';
  notes.actionKeep = true;
  renderBanner();
} });
refresh();

/* The News tab (addendum A5, A14): every headline that names its ticker from the last 72 hours, newest first,
   with ticker filter chips. Rows come from /api/news (all tickers) or /api/news?symbol=X (one), fetched when
   the tab opens, when a chip is chosen and on every refresh. Headline text is shown as text; a link is kept
   only when it is http(s). The header's search narrows the chip's rows to headlines holding every word (A22). */

import { searchFor, setFiltered, state } from '../app.js';
import { hasWords } from './tables.js';
import { ago, api, esc, safeLink } from './util.js';

const $ = id => document.getElementById(id);
const TONES = { positive: ['pos', 'Positive'], negative: ['neg', 'Negative'], mixed: ['mix', 'Mixed'] };
const EMPTY_ALL = 'No headlines naming your tickers in the last 72 hours.';

// The rows shown and which filter they are for (undefined: none loaded yet), the per-ticker counts, the
// All count from the last unfiltered load, and the fetch in flight.
const local = { rows: null, shownFor: undefined, counts: {}, allCount: null, error: null, seq: 0 };

function chips(data) {
  const symbols = Object.keys(data.tickers ?? {});
  for (const symbol of Object.keys(local.counts)) if (!symbols.includes(symbol)) symbols.push(symbol);
  const chosen = state.selected.news ?? null;
  const chip = (value, label, count) => `<button class="chip" type="button" data-chip="${esc(value ?? '')}" aria-pressed="${value === chosen}">`
    + `${esc(label)}${count != null ? `<small>${esc(count)}</small>` : ''}</button>`;
  $('n-chips').innerHTML = chip(null, 'All', local.allCount) + symbols.map(s => chip(s, s, local.counts[s] ?? 0)).join('');
}

function row(h, nowIso, chosen) {
  const [cls, word] = TONES[h.tone] ?? TONES.mixed;
  const tickers = (h.tickers ?? []).map(t => `<span class="${t === chosen ? 'named' : ''}">${esc(t)}</span>`).join('');
  return `<div class="nrow"><span class="sent ${cls}">${word}</span>`
    + `<span class="hl" title="${esc(h.title)}">${h.key ? '<span class="badge key">Key</span> ' : ''}${safeLink(h.url, h.title)}</span>`
    + `<span class="tks">${tickers}</span><span class="src">${esc(h.source)}</span><span class="src age">${esc(ago(h.published, nowIso))}</span></div>`;
}

function list(data) {
  const chosen = state.selected.news ?? null;
  const sub = $('n-sub');
  if (local.error) {
    sub.textContent = '';
    $('n-list').innerHTML = `<p class="why warn">Couldn't load the news: ${esc(local.error)}</p>`;
    return;
  }
  if (local.rows == null || local.shownFor !== chosen) {
    $('n-list').innerHTML = '<p class="muted pad">Loading…</p>';
    return;
  }
  const all = local.rows;
  const query = searchFor('news');
  const rows = all.filter(h => hasWords(query, h.title));
  setFiltered('news', rows.length, all.length);
  sub.textContent = chosen
    ? `${all.length} headline${all.length === 1 ? '' : 's'} naming ${chosen} from the last 72 hours, newest first; each opens in a new tab`
    : `${all.length} headline${all.length === 1 ? '' : 's'} naming your tickers from the last 72 hours, newest first; each opens in a new tab`;
  let empty = chosen ? `No headlines naming ${chosen} in the last 72 hours.` : EMPTY_ALL;
  if (all.length) empty = 'No headline matches the search.';
  $('n-list').innerHTML = rows.length ? rows.map(h => row(h, data.now, chosen)).join('') : `<div class="empty">${esc(empty)}</div>`;
}

function draw() {
  if (!state.data) return;
  chips(state.data);
  list(state.data);
}

async function load() {
  const chosen = state.selected.news ?? null;
  const seq = ++local.seq;
  try {
    // The All view asks without ?symbol= (an empty one is refused).
    const payload = await api(chosen ? `/api/news?symbol=${encodeURIComponent(chosen)}` : '/api/news');
    if (seq !== local.seq) return;
    local.rows = payload.rows ?? [];
    local.shownFor = chosen;
    local.counts = payload.counts ?? {};
    if (!chosen) local.allCount = local.rows.length;
    local.error = null;
  } catch (error) {
    if (seq !== local.seq) return;
    local.error = error.message;
  }
  if (state.tab === 'news') draw();
}

function render() {
  draw();
  load();
}

/** Preselects a ticker's chip (an "All AAPL news" link). */
function select(symbol) {
  state.selected.news = symbol ?? null;
  draw();
  $('n-list').scrollTop = 0;
  load();
}

$('n-chips').addEventListener('click', event => {
  const chip = event.target.closest('[data-chip]');
  if (chip) select(chip.dataset.chip || null);
});

/** Draws the list again for the header's search. */
function filter() {
  if (state.data) list(state.data);
}

export default { render, select, filter };

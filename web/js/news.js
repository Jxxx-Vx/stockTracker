/* The News tab (addendum A5, A14): every headline that names its ticker from the last 72 hours, with ticker filter
   chips. Rows come from /api/news (all tickers) or /api/news?symbol=X (one), fetched when the tab opens, when a
   chip is chosen and on every refresh. Two columns: Top stories (research's key headlines, then the newest real
   headline of each ticker) and Latest (the rest, in time groups, with fund-holdings filings folded into one row
   per group; see newsgroup.js). Headline text is shown as text; a link is kept only when it is http(s). The
   header's search narrows both columns to headlines holding every word (A22). */

import { searchFor, setFiltered, state } from '../app.js';
import { groupOf, latestGroups, topStories } from './newsgroup.js';
import { hasWords } from './tables.js';
import { ago, api, changeTag, esc, safeLink } from './util.js';

const $ = id => document.getElementById(id);
const TONES = { positive: ['pos', 'Positive'], negative: ['neg', 'Negative'], mixed: ['mix', 'Mixed'] };
const EMPTY_ALL = 'No headlines naming your tickers in the last 72 hours.';

// The rows shown and which filter they are for (undefined: none loaded yet), the per-ticker counts, the
// All count from the last unfiltered load, the fetch in flight, and which groups' filings rows are open.
const local = { rows: null, shownFor: undefined, counts: {}, allCount: null, error: null, seq: 0, open: new Set(), time: 'all', tone: 'all' };
const TIME_KEEP = { all: () => true, today: g => g === 'hour' || g === 'today', hour: g => g === 'hour' };

/** The heat board: a tile per ticker, coloured by its news tone (the trend row's word) and sized by how many
    headlines name it; the busiest get wider tiles. Clicking one filters the feed; All clears it. */
function chips(data) {
  const symbols = Object.keys(data.tickers ?? {});
  for (const symbol of Object.keys(local.counts)) if (!symbols.includes(symbol)) symbols.push(symbol);
  const chosen = state.selected.news ?? null;
  const rowOf = s => (data.trend ?? []).find(r => r.symbol === s) ?? {};
  const count = s => local.counts[s] ?? 0;
  symbols.sort((a, b) => count(b) - count(a) || a.localeCompare(b));
  const max = Math.max(1, ...symbols.map(count));
  const tile = s => {
    const row = rowOf(s);
    const n = count(s);
    const [cls, word] = TONES[row.news_word] ?? (n ? TONES.mixed : ['none', 'No news']);
    const size = n >= max * 0.6 ? 'big' : n >= max * 0.3 ? 'mid' : '';
    const move = data.tickers?.[s]?.move ?? row.move;
    const plural = n === 1 ? '' : 's';
    return `<button class="ntile t-${cls} ${size}" type="button" data-chip="${esc(s)}" aria-pressed="${s === chosen}" title="${esc(`${s}: ${n} headline${plural}, ${word.toLowerCase()} tone`)}">`
      + `<span class="ttk">${esc(s)}</span><span class="tn">${esc(n)}</span>`
      + `<span class="tw">${esc(word)}${Number.isFinite(move) ? ` · ${changeTag(move)}` : ''}</span></button>`;
  };
  const all = `<button class="ntile all" type="button" data-chip="" aria-pressed="${chosen === null}"><span class="ttk">All</span>`
    + `<span class="tn">${esc(local.allCount ?? '')}</span><span class="tw">every ticker</span></button>`;
  $('n-chips').innerHTML = all + symbols.map(tile).join('');
}

/** One headline card: the sentiment is the left border's colour (its word in the tooltip). */
function card(h, nowIso, chosen) {
  const [cls, word] = TONES[h.tone] ?? TONES.mixed;
  const tickers = (h.tickers ?? []).map(t => `<span class="${t === chosen ? 'named' : ''}">${esc(t)}</span>`).join('');
  const key = h.key ? '<span class="badge key">Key</span>' : '';
  return `<article class="ncard t-${cls}" title="${esc(word)}"><span class="vh">${esc(word)}: </span>`
    + `<div class="ntks">${key}${tickers}</div>`
    + `<div class="ntitle">${safeLink(h.url, h.title)}</div>`
    + `<div class="nmeta"><span class="nsrc">${esc(h.source)}</span> · ${esc(ago(h.published, nowIso))}</div></article>`;
}

function group(g, nowIso, chosen) {
  const cards = g.stories.map(h => card(h, nowIso, chosen)).join('');
  const noise = g.noise.length
    ? `<details class="noise" data-group="${esc(g.id)}"${local.open.has(g.id) ? ' open' : ''}>`
      + `<summary>Fund holdings filings <small>(${esc(g.noise.length)})</small><span class="caret">▸</span></summary>`
      + `<div class="ngrid">${g.noise.map(h => card(h, nowIso, chosen)).join('')}</div></details>`
    : '';
  const count = g.stories.length + g.noise.length;
  return `<section class="ngroup"><h3>${esc(g.label)} <small>${esc(count)}</small></h3>`
    + `${cards ? `<div class="ngrid">${cards}</div>` : ''}${noise}</section>`;
}

function message(html) {
  $('n-top').innerHTML = '';
  $('n-list').innerHTML = html;
}

function list(data) {
  const chosen = state.selected.news ?? null;
  const sub = $('n-sub');
  if (local.error) {
    sub.textContent = '';
    message(`<p class="why warn">Couldn't load the news: ${esc(local.error)}</p>`);
    return;
  }
  if (local.rows == null || local.shownFor !== chosen) {
    message('<p class="muted pad">Loading…</p>');
    return;
  }
  const all = local.rows;
  const query = searchFor('news');
  const rows = all.filter(h => hasWords(query, h.title)
    && TIME_KEEP[local.time](groupOf(h.published, data.now))
    && (local.tone === 'all' || (h.tone ?? 'mixed') === local.tone));
  setFiltered('news', rows.length, all.length);
  const plural = all.length === 1 ? '' : 's';
  sub.textContent = `${all.length} headline${plural} naming ${chosen ?? 'your tickers'} from the last 72 hours; each opens in a new tab`;
  if (!rows.length) {
    let empty = chosen ? `No headlines naming ${chosen} in the last 72 hours.` : EMPTY_ALL;
    if (all.length) empty = 'No headline matches the filters or the search.';
    message(`<div class="empty">${esc(empty)}</div>`);
    return;
  }
  const top = topStories(rows);
  $('n-top').innerHTML = top.length ? top.map(h => card(h, data.now, chosen)).join('')
    : '<div class="empty">Only fund holdings filings here.</div>';
  const groups = latestGroups(rows, data.now, new Set(top));
  $('n-list').innerHTML = groups.length ? groups.map(g => group(g, data.now, chosen)).join('')
    : '<div class="empty">Every headline is in Top stories.</div>';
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
  $('n-top').scrollTop = 0;
  load();
}

$('n-chips').addEventListener('click', event => {
  const chip = event.target.closest('[data-chip]');
  if (chip) select(chip.dataset.chip || null);
});

// A filings row stays open or shut across refreshes ('toggle' doesn't bubble, so listen on the way down).
$('n-list').addEventListener('toggle', event => {
  const id = event.target.dataset?.group;
  if (id) (event.target.open ? local.open.add(id) : local.open.delete(id));
}, true);

$('n-filters').addEventListener('click', event => {
  const button = event.target.closest('button[data-time], button[data-tone]');
  if (!button) return;
  const key = button.dataset.time ? 'time' : 'tone';
  local[key] = button.dataset[key];
  for (const b of button.parentElement.children) b.setAttribute('aria-pressed', String(b === button));
  if (state.data) list(state.data);
});

/** Draws the list again for the header's search. */
function filter() {
  if (state.data) list(state.data);
}

export default { render, select, filter };

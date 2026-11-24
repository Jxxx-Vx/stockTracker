/* The News tab: a briefing. Every headline that names one of your tickers in the last 72 hours, from /api/news
   (all tickers) or /api/news?symbol=X (one), fetched when the tab opens, when a ticker is chosen and on every
   refresh.
   - The ticker strip: each ticker with its news tone (a dot) and headline count; click to filter, All clears.
   - Top stories (left): headlines about the same event are folded into one story, ranked by how many outlets
     carry it (research's key headlines first); each story opens to show every source.
   - Latest (right): a dense wire, one line per headline (time, tone, tickers, title, source) in time groups, with
     the fund-holdings filings folded into one row per group (newsgroup.js). Time and tone filters sit in its head.
   Headline text is shown as text; a link is kept only when it is http(s). The header's search narrows both. */

import { searchFor, setFiltered, state } from '../app.js';
import { groupOf, isNoise, latestGroups } from './newsgroup.js';
import { hasWords } from './tables.js';
import { ago, api, esc, safeLink } from './util.js';

const $ = id => document.getElementById(id);
const TONES = { positive: ['pos', 'Positive'], negative: ['neg', 'Negative'], mixed: ['mix', 'Mixed'] };
const EMPTY_ALL = 'No headlines naming your tickers in the last 72 hours.';
const STORIES_SHOWN = 12;
const SAME_STORY = 0.34;   // word overlap (Jaccard) at which two titles count as the same story
const STOP = new Set(('a an the of to in on for and or but is are was were be as at by with from its it this that '
  + 'after amid over into than more says say said new why how what stock stocks shares here you your will can '
  + 'could may today week up down').split(' '));
const TIME_KEEP = { all: () => true, today: g => g === 'hour' || g === 'today', hour: g => g === 'hour' };

// The rows shown and which filter they are for (undefined: none loaded yet), the per-ticker counts, the All count
// from the last unfiltered load, the fetch in flight, which filings rows and stories are open, and the filters.
const local = {
  rows: null, shownFor: undefined, counts: {}, allCount: null, error: null, seq: 0,
  open: new Set(), openStories: new Set(), time: 'all', tone: 'all',
};

const toneOf = h => TONES[h.tone] ?? TONES.mixed;

function strip(data) {
  const symbols = Object.keys(data.tickers ?? {});
  for (const symbol of Object.keys(local.counts)) if (!symbols.includes(symbol)) symbols.push(symbol);
  const count = s => local.counts[s] ?? 0;
  symbols.sort((a, b) => count(b) - count(a) || a.localeCompare(b));
  const chosen = state.selected.news ?? null;
  const word = s => (data.trend ?? []).find(r => r.symbol === s)?.news_word;
  const chip = (value, label, n, tone) => `<button class="nchip" type="button" data-chip="${esc(value ?? '')}" aria-pressed="${value === chosen}">`
    + `${tone ? `<i class="ndot t-${tone}"></i>` : ''}${esc(label)}${n != null ? `<small>${esc(n)}</small>` : ''}</button>`;
  $('n-chips').innerHTML = chip(null, 'All', local.allCount, null)
    + symbols.map(s => chip(s, s, count(s), (TONES[word(s)] ?? (count(s) ? TONES.mixed : ['none']))[0])).join('');
}

// --- stories: headlines folded by shared words ------------------------------------------------------------------

function words(title) {
  return new Set(String(title ?? '').toLowerCase().replace(/[^a-z0-9$%. ]+/g, ' ').split(/\s+/)
    .map(w => w.replace(/\.$/, '')).filter(w => w.length > 2 && !STOP.has(w)));
}

function overlap(a, b) {
  let shared = 0;
  for (const w of a) if (b.has(w)) shared += 1;
  return shared / (a.size + b.size - shared || 1);
}

/** Folds the headlines into stories: each joins the first story whose lead it overlaps enough with. Biggest first,
    research's key headlines ahead of their size. */
function stories(rows) {
  const out = [];
  const newest = [...rows].sort((a, b) => (Date.parse(b.published) || 0) - (Date.parse(a.published) || 0));
  for (const h of newest) {
    if (isNoise(h.title)) continue;
    const w = words(h.title);
    const home = out.find(s => overlap(s.words, w) >= SAME_STORY);
    if (home) home.items.push(h);
    else out.push({ words: w, items: [h] });
  }
  for (const s of out) {
    s.lead = s.items.find(h => h.key) ?? s.items[0];
    s.key = s.items.some(h => h.key);
    s.tickers = [...new Set(s.items.flatMap(h => h.tickers ?? []))];
    s.sources = new Set(s.items.map(h => h.source)).size;
    const tally = { pos: 0, neg: 0, mix: 0 };
    for (const h of s.items) tally[toneOf(h)[0]] += 1;
    s.tone = tally.neg > tally.pos && tally.neg >= tally.mix ? 'neg' : tally.pos > tally.neg && tally.pos >= tally.mix ? 'pos' : 'mix';
  }
  return out.sort((a, b) => (b.key - a.key) || (b.items.length - a.items.length)).slice(0, STORIES_SHOWN);
}

function story(s, nowIso, chosen) {
  const id = s.lead.url || s.lead.title;
  const [, word] = Object.values(TONES).find(([c]) => c === s.tone);
  const tickers = s.tickers.map(t => `<span class="${t === chosen ? 'named' : ''}">${esc(t)}</span>`).join('');
  const more = s.items.length > 1
    ? `<details class="nmore" data-story="${esc(id)}"${local.openStories.has(id) ? ' open' : ''}><summary>${esc(s.items.length)} headlines · ${esc(s.sources)} source${s.sources === 1 ? '' : 's'}</summary>`
      + `<ul>${s.items.map(h => `<li><span class="nsrc">${esc(h.source)}</span>${safeLink(h.url, h.title)}<span class="nage">${esc(ago(h.published, nowIso))}</span></li>`).join('')}</ul></details>`
    : '';
  return `<article class="nstory t-${s.tone}" title="${esc(word)}"><span class="vh">${esc(word)}: </span>`
    + `<div class="ntks">${s.key ? '<span class="badge key">Key</span>' : ''}${tickers}</div>`
    + `<h3 class="ntitle">${safeLink(s.lead.url, s.lead.title)}</h3>`
    + `<div class="nmeta"><span class="nsrc">${esc(s.lead.source)}</span> · ${esc(ago(s.lead.published, nowIso))}</div>${more}</article>`;
}

// --- the wire ---------------------------------------------------------------------------------------------------

function clock(iso) {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? '' : at.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: 'America/Los_Angeles' });
}

function line(h, nowIso, chosen) {
  const [cls, word] = toneOf(h);
  const tickers = (h.tickers ?? []).map(t => `<span class="${t === chosen ? 'named' : ''}">${esc(t)}</span>`).join('');
  return `<li class="nline t-${cls}" title="${esc(word)}"><span class="vh">${esc(word)}: </span><time>${esc(clock(h.published))}</time>`
    + `<i class="ndot t-${cls}"></i><span class="ntks">${tickers}</span><span class="ntitle">${safeLink(h.url, h.title)}</span>`
    + `<span class="nsrc">${esc(h.source)}</span><span class="nage">${esc(ago(h.published, nowIso))}</span></li>`;
}

function group(g, nowIso, chosen) {
  const lines = g.stories.map(h => line(h, nowIso, chosen)).join('');
  const noise = g.noise.length
    ? `<details class="noise" data-group="${esc(g.id)}"${local.open.has(g.id) ? ' open' : ''}>`
      + `<summary>Fund holdings filings <small>(${esc(g.noise.length)})</small></summary>`
      + `<ul class="nwire">${g.noise.map(h => line(h, nowIso, chosen)).join('')}</ul></details>`
    : '';
  return `<section class="ngroup"><h4>${esc(g.label)} <small>${esc(g.stories.length + g.noise.length)}</small></h4>`
    + `${lines ? `<ul class="nwire">${lines}</ul>` : ''}${noise}</section>`;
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
  sub.textContent = `${all.length} headline${plural} naming ${chosen ?? 'your tickers'} · last 72 hours`;
  if (!rows.length) {
    let empty = chosen ? `No headlines naming ${chosen} in the last 72 hours.` : EMPTY_ALL;
    if (all.length) empty = 'No headline matches the filters or the search.';
    message(`<div class="empty">${esc(empty)}</div>`);
    return;
  }
  const top = stories(rows);
  $('n-top').innerHTML = top.length ? top.map(s => story(s, data.now, chosen)).join('')
    : '<div class="empty">Only fund holdings filings here.</div>';
  const groups = latestGroups(rows, data.now);
  $('n-list').innerHTML = groups.map(g => group(g, data.now, chosen)).join('');
}

function draw() {
  if (!state.data) return;
  strip(state.data);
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

/** Preselects a ticker (an "All AAPL news" link). */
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

$('n-filters').addEventListener('click', event => {
  const button = event.target.closest('button[data-time], button[data-tone]');
  if (!button) return;
  const key = button.dataset.time ? 'time' : 'tone';
  local[key] = button.dataset[key];
  for (const b of button.parentElement.children) b.setAttribute('aria-pressed', String(b === button));
  if (state.data) list(state.data);
});

// Open filings rows and stories stay open across refreshes ('toggle' doesn't bubble, so listen on the way down).
$('n-list').addEventListener('toggle', event => {
  const id = event.target.dataset?.group;
  if (id) (event.target.open ? local.open.add(id) : local.open.delete(id));
}, true);
$('n-top').addEventListener('toggle', event => {
  const id = event.target.dataset?.story;
  if (id) (event.target.open ? local.openStories.add(id) : local.openStories.delete(id));
}, true);

/** Draws the list again for the header's search. */
function filter() {
  if (state.data) list(state.data);
}

export default { render, select, filter };

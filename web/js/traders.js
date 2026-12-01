/* The Traders tab: 100 rule-based personas (no Claude), each trading its own $100,000.

   Data from /api/traders (the leaderboard with every period's returns and ranks, the groups and strategy
   scoreboard per period, highlights and the crowd), /api/traders/<id> (one trader's pane) and
   /api/traders/compare (2 to 4 equity curves). Every number comes from the server; this file only filters,
   orders and places rows by values the payload holds. Persona names and bios are hand-edited text and go through
   esc, like every other string.

   Left: highlights (top strip), the strategy scoreboard with its regime-aware / not split and the crowd
   (collapsible), the controls (period, group by, strategy, risk and regime chips, holding / traded-today toggles),
   and the leaderboard: sortable by any column
   (return, descending, by default), searchable from the header box, with ☆ pins (kept in the browser, always
   first) and checkboxes to compare. Middle: the selected trader (or the comparison). Right: the decision log of
   the selected position, order or trade, drawn by the Accounts tab's own components.

   Compact view: highlights and the leaderboard's rank, name, return and today; a short detail; no scoreboard,
   crowd, compare or decision log. */

import { searchFor, setFiltered, state } from '../app.js';
import { clearCharts, equityChart } from './charts.js';
import { paneHtml, rowHtml, upDown } from './accounts.js';
import { readFlag, readList, sorter, sortRows, writeFlag, writeList } from './tables.js';
import { api, dayLabel, esc, keepScroll, money, pct, sideChip } from './util.js';

const $ = id => document.getElementById(id);
const MINUS = '−';
const COMPARE_MAX = 4;
// One warm, palette-safe colour per compared trader (CSS tokens), QQQ stays grey and dashed.
const COMPARE_COLORS = ['--cmp-1', '--cmp-2', '--cmp-3', '--cmp-4'];
const GROUP_BYS = [['none', 'None'], ['strategy', 'Strategy'], ['risk', 'Risk level'], ['universe', 'Universe'], ['regime', 'Regime-aware']];
const REGIME_TITLE = 'regime-aware traders scale their risk with the market and with each ticker’s volatility, under a heat cap';
const COLUMNS = [
  ['rank', 'Rank', 'asc', '#'], ['move', 'Move', 'desc', '±'], ['name', 'Trader', 'asc'], ['strategy', 'Strategy', 'asc'],
  ['ret', 'Return', 'desc'], ['today', 'Today', 'desc'], ['vs', 'vs QQQ', 'desc'], ['win', 'Win rate', 'desc', 'Win'],
  ['dd', 'Max drawdown', 'desc', 'Max DD'], ['sharpe', 'Sharpe-like ratio', 'desc', 'Sharpe'],
  ['pf', 'Profit factor', 'desc', 'PF'], ['trades', 'Trades', 'desc'], ['value', 'Value', 'desc'],
];
const DEFAULT_SORT = { col: 'ret', dir: 'desc' };
const NAMES = { pos: 'positions', ord: 'orders', trade: 'trades', not: 'rejected' };

// The latest payloads, the fetch counters and what the user has chosen on this tab.
const local = { board: null, error: null, detail: null, detailError: null, compare: null, seq: 0, dseq: 0, cseq: 0, open: new Set() };
// The trader chart's ranges: [label, days, or 'all'].
const RANGES = [['1D', 1], ['1W', 7], ['1M', 31], ['All', 'all']];

/** The trader chart's range saved in this browser: a number of days, or 'all'. */
function savedRange() {
  const saved = readList('traders.range')[0];
  return RANGES.some(([, days]) => String(days) === saved) ? saved : 'all';
}

const ui = {
  period: 'all', groupBy: 'none', strategies: new Set(), bands: new Set(), regimes: new Set(), holding: false, today: false, shorts: false, ticker: null,
  checked: new Set(), comparing: false, collapsed: new Set(), item: null, range: savedRange(),
  pins: new Set(readList('traders.pins')), panels: !readFlag('traders.panels-hidden'),
};
const sort = sorter('traders', Object.fromEntries(COLUMNS.map(([k, , first]) => [k, first])), () => drawBoard());
if (!sort.sort) sort.sort = DEFAULT_SORT;  // return, best first, until a header is clicked

const valueOf = (r, col) => ({
  rank: r.rank?.[ui.period], move: r.rank_move, name: r.name, strategy: r.label, ret: r.ret?.[ui.period],
  today: r.ret?.today, vs: r.vs_qqq, win: r.win_rate, dd: r.max_drawdown, sharpe: r.sharpe, pf: r.profit_factor,
  trades: r.trades, value: r.value,
})[col];

// --- formatting -----------------------------------------------------------------------------

const na = '<span class="muted">n/a</span>';
const dash = '<span class="muted">—</span>';
const signed = v => (v == null || !Number.isFinite(v) ? dash : upDown(v, pct(v)));
const ratio = v => (v == null || !Number.isFinite(v) ? na : esc(v.toFixed(2)));
const whole = v => (v == null || !Number.isFinite(v) ? '—' : `$${Math.round(v).toLocaleString('en-US')}`);
function move(m) {
  if (m == null) return '<span class="muted">–</span>';
  if (m === 0) return '<span class="muted">=</span>';
  return `<span class="${m > 0 ? 'up' : 'down'}">${m > 0 ? '▲' : '▼'}${Math.abs(m)}</span>`;
}
const periodLabel = () => (local.board?.periods ?? []).find(p => p.key === ui.period)?.label ?? 'Since start';

// --- filters, order and groups ---------------------------------------------------------------------

function active() {
  return ui.strategies.size > 0 || ui.bands.size > 0 || ui.regimes.size > 0 || ui.holding || ui.today || ui.shorts || ui.ticker != null;
}

function visible(r, query) {
  if (query && ![r.name, r.id, r.label].some(t => String(t ?? '').toLowerCase().includes(query))) return false;
  if (ui.strategies.size && !ui.strategies.has(r.strategy)) return false;
  if (ui.bands.size && !ui.bands.has(r.risk_band)) return false;
  if (ui.regimes.size && !ui.regimes.has(r.regime)) return false;
  if (ui.holding && !(r.holding > 0)) return false;
  if (ui.today && !(r.trades_today > 0)) return false;
  if (ui.shorts && !r.can_short) return false;
  if (ui.ticker != null && !(r.held ?? []).includes(ui.ticker)) return false;
  return true;
}

/** The rows in the chosen order, pinned ones first (each keeps its place among the pinned). */
function ordered(rows) {
  const byRank = sortRows(rows, { col: 'rank', dir: 'asc' }, valueOf);  // ties keep the period's rank order
  const sorted = sortRows(byRank, sort.sort ?? DEFAULT_SORT, valueOf);
  return [...sorted.filter(r => ui.pins.has(r.id)), ...sorted.filter(r => !ui.pins.has(r.id))];
}

// --- highlights, scoreboard and crowd ----------------------------------------------------------------

function highlightsHtml(h) {
  const item = (label, x, body) => (x
    ? `<button class="hi" type="button" data-trader="${esc(x.id)}"><span class="k">${esc(label)}</span><b>${esc(x.name)}</b>${body}</button>`
    : `<div class="hi none"><span class="k">${esc(label)}</span><span class="muted">none yet</span></div>`);
  return item('Best today', h?.best_today, signed(h?.best_today?.ret))
    + item('Worst today', h?.worst_today, signed(h?.worst_today?.ret))
    + item('Biggest winning trade', h?.biggest_win, h?.biggest_win ? `<span>${esc(h.biggest_win.symbol)} ${upDown(1, `+${money(h.biggest_win.pnl)}`)}</span>` : '')
    + item('Longest win streak', h?.streak, h?.streak ? `<span>${esc(h.streak.streak)} wins in a row</span>` : '')
    + item('Most active today', h?.most_active, h?.most_active ? `<span>${esc(h.most_active.trades)} fills</span>` : '');
}

function member(m) {
  return m ? `<span class="mem" title="${esc(m.name)}">${esc(m.name)} ${signed(m.ret)}</span>` : dash;
}

/** The strategy scoreboard, then the regime split (regime-aware against the rest) under a rule. Each row filters
    the leaderboard to its group. */
function scoreboardHtml(groups, regimes) {
  if (!groups?.length) return '<div class="aempty">No traders yet.</div>';
  const head = '<tr><th>Strategy</th><th>N</th><th>Avg</th><th>Median</th><th>In profit</th><th>Best</th><th>Worst</th>'
    + '<th class="c-hide" title="closed long trades: count · win rate · P&amp;L">Longs</th>'
    + '<th class="c-hide" title="closed short trades: count · win rate · P&amp;L">Shorts</th></tr>';
  const side = x => (!x?.trades ? dash : `${esc(x.trades)} · ${esc(`${Math.round((x.win_rate ?? 0) * 100)}%`)} · `
    + upDown(x.pnl, money(x.pnl)));
  const line = (g, attr, on) => `<tr class="${on ? 'on' : ''}" ${attr}="${esc(g.key)}" role="button" tabindex="0">`
    + `<th>${esc(g.label)}</th><td>${esc(g.count)}</td><td>${signed(g.avg)}</td><td>${signed(g.median)}</td>`
    + `<td>${g.in_profit == null ? dash : esc(`${Math.round(g.in_profit * 100)}%`)}</td><td>${member(g.best)}</td><td>${member(g.worst)}</td>`
    + `<td class="trside c-hide">${side(g.sides?.long)}</td><td class="trside c-hide">${side(g.sides?.short)}</td></tr>`;
  const rows = groups.map(g => line(g, 'data-strategy', ui.strategies.size === 1 && ui.strategies.has(g.key))).join('');
  const split = (regimes ?? []).map(g => line(g, 'data-regime', ui.regimes.size === 1 && ui.regimes.has(g.key))).join('');
  const splitHead = split ? `<tr class="trsplit"><th colspan="9" title="${esc(REGIME_TITLE)}">Regime-aware or not</th></tr>` : '';
  return `<table class="trscore"><thead>${head}</thead><tbody>${rows}${splitHead}${split}</tbody></table>`;
}

function crowdHtml(crowd) {
  if (!crowd?.length) return '<div class="aempty">No trader holds anything yet.</div>';
  return crowd.map(c => `<div class="crow${ui.ticker === c.symbol ? ' on' : ''}">`
    + `<button class="tk" type="button" data-ticker="${esc(c.symbol)}" title="Show only the traders holding ${esc(c.symbol)}">${esc(c.symbol)}</button>`
    + `<span>held by <b>${esc(c.held_by)}</b> · bought today by <b>${esc(c.bought_today)}</b></span>`
    + `<span class="spacer"></span><button class="symlink" type="button" data-go="trend" data-sym="${esc(c.symbol)}">Trend</button>`
    + `<button class="symlink" type="button" data-go="day" data-sym="${esc(c.symbol)}">Day</button></div>`).join('');
}

// --- controls -----------------------------------------------------------------------------------------

function chip(kind, key, label, on, title = '') {
  return `<button class="chip" type="button" data-${kind}="${esc(key)}" aria-pressed="${on}"${title ? ` title="${esc(title)}"` : ''}>${esc(label)}</button>`;
}

function controlsHtml(board) {
  const periods = (board.periods ?? []).map(p => `<button class="seg" type="button" data-period="${esc(p.key)}" aria-pressed="${ui.period === p.key}">${esc(p.label)}</button>`).join('');
  const groupBy = `<label class="grp">Group by <select id="tr-groupby">${GROUP_BYS.map(([k, l]) => `<option value="${k}"${ui.groupBy === k ? ' selected' : ''}>${l}</option>`).join('')}</select></label>`;
  const strategies = (board.strategies ?? []).map(s => chip('fstrategy', s.key, s.label, ui.strategies.has(s.key))).join('');
  const bands = (board.risk_bands ?? []).map(b => chip('fband', b.key, `${b.label} ${b.range}`, ui.bands.has(b.key), 'risk per trade')).join('');
  const regimes = (board.regimes ?? []).map(g => chip('fregime', g.key, g.label, ui.regimes.has(g.key), REGIME_TITLE)).join('');
  const toggles = chip('ftoggle', 'holding', 'Holding positions now', ui.holding) + chip('ftoggle', 'today', 'Traded today', ui.today)
    + chip('ftoggle', 'shorts', `Shorts${board.shorters ? ` (${board.shorters})` : ''}`, ui.shorts, 'only the traders that may sell short')
    + (ui.ticker ? chip('ftoggle', 'ticker', `Holding ${ui.ticker} ×`, true, 'clear the crowd filter') : '');
  return `<div class="trow"><div class="segs" role="group" aria-label="Period">${periods}</div>${groupBy}<span class="spacer"></span>${toggles}</div>`
    + `<div class="trow c-hide">${strategies}<span class="sep"></span>${bands}<span class="sep"></span>${regimes}</div>`;
}

// --- the leaderboard ----------------------------------------------------------------------------------

function headHtml() {
  const s = sort.sort ?? DEFAULT_SORT;
  const heads = COLUMNS.map(([key, label, , short]) => {
    const on = s.col === key;
    const num = !['name', 'strategy'].includes(key);
    return `<button class="sorth${num ? ' num' : ''}${on ? ' on' : ''} c-${key}" type="button" data-sort="${key}" title="${esc(label)}" aria-label="Sort by ${esc(label)}${on ? (s.dir === 'asc' ? ', ascending' : ', descending') : ''}">`
      + `${esc(short ?? label)}<span class="dir">${on ? (s.dir === 'asc' ? '▲' : '▼') : ''}</span></button>`;
  }).join('');
  return `<span class="c-pick c-hide" title="Pick 2 to 4 to compare">⊞</span><span class="c-pin" title="Pinned first">☆</span>${heads}`;
}

function rowHtmlT(r) {
  const sel = r.id === state.selected.traders ? ' sel' : '';
  const pinned = ui.pins.has(r.id);
  const checked = ui.checked.has(r.id);
  const full = ui.checked.size >= COMPARE_MAX && !checked;
  return `<div class="trrow tr-cols${sel}${r.started ? '' : ' unstarted'}" data-trader="${esc(r.id)}" role="button" tabindex="0">`
    + `<span class="c-pick c-hide"><input type="checkbox" data-check="${esc(r.id)}" aria-label="Compare ${esc(r.name)}"${checked ? ' checked' : ''}${full ? ' disabled' : ''}></span>`
    + `<button class="pin${pinned ? ' on' : ''}" type="button" data-pin="${esc(r.id)}" aria-pressed="${pinned}" aria-label="${pinned ? 'Unpin' : 'Pin'} ${esc(r.name)}">${pinned ? '★' : '☆'}</button>`
    + `<span class="num c-rank">${esc(r.rank?.[ui.period] ?? '')}</span><span class="num c-move">${move(r.rank_move)}</span>`
    + `<span class="c-name" title="${esc(r.bio)}">${esc(r.name)}${r.shorts_held?.length ? ` ${sideChip('short')}` : ''}</span><span class="c-strategy" title="${esc(r.label)}">${esc(r.label)}</span>`
    + `<span class="num c-ret">${signed(r.ret?.[ui.period])}</span><span class="num c-today">${signed(r.ret?.today)}</span>`
    + `<span class="num c-vs">${signed(r.vs_qqq)}</span><span class="num c-win">${r.win_rate == null ? dash : esc(`${Math.round(r.win_rate * 100)}%`)}</span>`
    + `<span class="num c-dd">${r.max_drawdown == null ? dash : esc(pct(r.max_drawdown))}</span><span class="num c-sharpe">${ratio(r.sharpe)}</span>`
    + `<span class="num c-pf">${ratio(r.profit_factor)}</span><span class="num c-trades">${esc(r.trades ?? 0)}</span>`
    + `<span class="num c-value">${esc(whole(r.value))}</span></div>`;
}

function groupHead(g, shown) {
  const open = !ui.collapsed.has(g.key);
  const best = g.best ? ` · best ${esc(g.best.name)} ${pct(g.best.ret)}` : '';
  return `<button class="trgroup" type="button" data-group="${esc(g.key)}" aria-expanded="${open}"><span class="caret">${open ? '▾' : '▸'}</span>`
    + `<b>${esc(g.label)}</b><span>${esc(g.count)} traders${shown !== g.count ? ` (${shown} shown)` : ''} · avg ${esc(pct(g.avg))}${best}</span></button>`;
}

function drawBoard() {
  const board = local.board;
  if (!board) return;
  const query = searchFor('traders');
  const rows = board.rows ?? [];
  const kept = rows.filter(r => visible(r, query));
  setFiltered('traders', kept.length, rows.length, active());
  $('tr-head').innerHTML = headHtml();
  $('tr-controls').innerHTML = controlsHtml(board);
  $('tr-board-sub').textContent = `${periodLabel()} · ${kept.length} of ${rows.length}`;
  let html = '';
  if (ui.groupBy === 'none') {
    html = ordered(kept).map(rowHtmlT).join('');
  } else {
    const byId = new Map(kept.map(r => [r.id, r]));
    for (const g of board.groups?.[ui.period]?.[ui.groupBy] ?? []) {
      const members = g.ids.map(id => byId.get(id)).filter(Boolean);
      if (!members.length) continue;
      html += groupHead(g, members.length);
      if (!ui.collapsed.has(g.key)) html += ordered(members).map(rowHtmlT).join('');
    }
  }
  $('tr-list').innerHTML = html || `<div class="aempty">${rows.length ? 'No trader matches.' : 'No traders: personas.toml is missing or empty.'}</div>`;
  $('tr-score').innerHTML = scoreboardHtml(board.groups?.[ui.period]?.strategy, board.groups?.[ui.period]?.regime);
  $('tr-score-sub').textContent = `${periodLabel()} · click a row to filter`;
  $('tr-crowd').innerHTML = crowdHtml(board.crowd);
  const compare = $('tr-compare');
  compare.textContent = `Compare (${ui.checked.size})`;
  compare.disabled = ui.checked.size < 2;
}

// --- the selected trader ----------------------------------------------------------------------------

/** Every selectable row of the trader's account, as the Accounts components want them. */
/** Every fill as a chart event: entries (buy or short) of open positions and closed trades, and the exits
    (sell or cover) of closed trades, each pointing at its row for the decision log. */
function tradeEvents(d) {
  const a = d?.account;
  if (!a) return [];
  const out = [];
  const add = (kind, r) => {
    const short = r.side === 'short';
    out.push({ at: r.entry_at, kind: short ? 'short' : 'buy', symbol: r.symbol, shares: r.shares, price: r.entry_price,
      why: r.entry_reason, item: `t:${kind}:${r.id}` });
    if (kind === 'trade' && r.exit_at) {
      out.push({ at: r.exit_at, kind: short ? 'cover' : 'sell', symbol: r.symbol, shares: r.shares, price: r.exit_price,
        pnl: r.pnl, why: r.exit_reason, item: `t:${kind}:${r.id}` });
    }
  };
  for (const r of a.positions ?? []) add('pos', r);
  for (const r of a.trades ?? []) add('trade', r);
  return out;
}

function items(detail) {
  const a = detail?.account;
  const all = {};
  if (!a) return all;
  const who = { name: 'trader', label: detail.name };
  for (const [kind, key] of Object.entries(NAMES)) for (const r of a[key] ?? []) all[`t:${kind}:${r.id}`] = { a: who, kind, r };
  return all;
}

function rankSpark(history, of) {
  if (!history || history.length < 2) return '<span class="muted">Rank history starts after two session closes.</span>';
  const w = 180;
  const h = 34;
  const n = Math.max(of, 2);
  const x = i => (i / (history.length - 1)) * (w - 4) + 2;
  const y = rank => ((rank - 1) / (n - 1)) * (h - 4) + 2;
  const points = history.map((p, i) => `${x(i).toFixed(1)},${y(p.rank).toFixed(1)}`).join(' ');
  const last = history[history.length - 1];
  return `<svg class="rspark" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" role="img" aria-label="Rank at each session close, from #${esc(history[0].rank)} to #${esc(last.rank)}">`
    + `<polyline points="${points}" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>`
    + `<span class="muted">#${esc(history[0].rank)} on ${esc(dayLabel(history[0].session))} → #${esc(last.rank)}</span>`;
}

function listsHtml(detail, all) {
  const a = detail.account;
  if (!a) return '<div class="aempty">Starts with $100,000 on the first trading day the loop sees it.</div>';
  const group = (title, n) => `<div class="group">${title}<span>${n}</span></div>`;
  const rows = (kind, records, empty) => (records.length
    ? records.map(r => rowHtml(`t:${kind}:${r.id}`, all[`t:${kind}:${r.id}`], ui.item)).join('')
    : `<div class="aempty">${empty}</div>`);
  return group('Open positions', a.positions.length) + rows('pos', a.positions, 'None. All cash.')
    + group('Open orders', a.orders.length) + rows('ord', a.orders, 'None open.')
    + group('Trade history', a.trades.length) + rows('trade', a.trades, 'No closed trades yet.')
    + group('Never filled', a.rejected.length) + rows('not', a.rejected, 'None.');
}

function detailHtml(d) {
  const r = d.row;
  const tile = (k, v) => `<div><span>${esc(k)}</span><b>${v}</b></div>`;
  const stats = tile('Value', esc(whole(r.value))) + tile('Since start', signed(r.ret?.all)) + tile('This week', signed(r.ret?.week))
    + tile('Today', signed(r.ret?.today)) + tile('vs QQQ', signed(r.vs_qqq)) + tile('Max drawdown', r.max_drawdown == null ? dash : esc(pct(r.max_drawdown)))
    + tile('Sharpe-like', ratio(r.sharpe)) + tile('Profit factor', ratio(r.profit_factor))
    + tile('Win rate', r.win_rate == null ? dash : esc(`${Math.round(r.win_rate * 100)}%`)) + tile('Trades', esc(r.trades ?? 0));
  const regime = d.regime_aware ? `<span class="tag rgaware" title="${esc(REGIME_TITLE)}">Regime-aware</span>` : '';
  const shorts = d.can_short ? '<span class="tag trshorts" title="Sells short too: cash-secured, 100% of each short held as a reserve">Can short</span>' : '';
  return `<div class="head"><h2>${esc(d.name)}</h2><span class="tag">${esc(d.label)}</span>${regime}${shorts}<div class="spacer"></div>`
    + `<span class="sub">#${esc(r.rank?.all)} of ${esc(d.of)} ${move(r.rank_move)}</span></div>
    <div class="pbody scroll" id="tr-body">
      <p class="trbio">${esc(d.bio)}</p>
      <div class="facts trstats">${stats}</div>
      <div class="trchart c-hide">
        <div class="trchart-head"><span class="k">Portfolio value</span><div class="seg" id="tr-range" role="group" aria-label="Chart range">${
          RANGES.map(([label, days]) => `<button type="button" data-range="${days}" aria-pressed="${String(days) === String(ui.range)}">${label}</button>`).join('')}</div></div>
        <div class="legend" id="tr-leg"></div>
        <div class="chart-wrap"><div id="tr-chart"></div><div id="tr-gapbands"></div><div class="chart-tip" id="tr-tip" hidden></div></div>
        <p class="muted small trchart-key">▲ buy · ▼ short · ● sell or cover, green for a gain and red for a loss. Hover a marker for what happened and why; click it to open the decision log.</p>
      </div>
      <div class="trspark c-hide"><span class="k">Rank at each close</span>${rankSpark(d.rank_history, d.of)}</div>
      <ul class="trrules c-hide">${(d.rules ?? []).map(line => `<li>${esc(line)}</li>`).join('')}</ul>
      <div class="alist trlists c-hide" id="tr-rows">${listsHtml(d, items(d))}</div>
    </div>`;
}

function compareHtml() {
  const c = local.compare;
  const names = (c?.traders ?? []).map(t => esc(t.name)).join(', ');
  return `<div class="head"><h2>Compare</h2><span class="sub">${names || 'Loading…'}</span><div class="spacer"></div>`
    + '<button class="btn mini" type="button" id="tr-compare-close">Close</button></div>'
    + '<div class="pbody"><div class="legend" id="tr-leg"></div><div class="chart-wrap tall"><div id="tr-chart"></div><div id="tr-gapbands"></div></div>'
    + '<p class="muted small">Each trader rebased to $100,000 at its start; QQQ dashed. Hatched breaks are times the PC was off.</p></div>';
}

const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function drawDetail() {
  const pane = $('tr-detail');
  const view = $('v-traders');
  keepScroll(pane, () => {
    clearCharts(pane);
    if (ui.comparing) {
      pane.innerHTML = compareHtml();
      if (local.compare) {
        const lines = local.compare.traders.map((t, i) => ({ key: t.id, name: t.name, color: css(COMPARE_COLORS[i]) }));
        equityChart($('tr-chart'), $('tr-leg'), $('tr-gapbands'), local.compare.equity,
          [...lines, { key: 'qqq', name: 'QQQ', color: css('--acct-qqq'), dashed: true }]);
      }
      return;
    }
    const d = local.detail;
    if (!d || d.id !== state.selected.traders) {
      pane.innerHTML = `<div class="head"><h2>Trader</h2></div><div class="pbody"><p class="muted">${local.detailError ? `Couldn't load: ${esc(local.detailError)}` : (state.selected.traders ? 'Loading…' : 'Select a trader on the left.')}</p></div>`;
      return;
    }
    pane.innerHTML = detailHtml(d);
    if (d.equity?.length) {
      const chart = equityChart($('tr-chart'), $('tr-leg'), $('tr-gapbands'), d.equity, [
        { key: 'trader', name: d.name, color: css('--acct-trader') },
        { key: 'qqq', name: 'QQQ', color: css('--acct-qqq'), dashed: true },
      ]);
      if (chart) {
        chart.events('trader', tradeEvents(d), $('tr-tip'), item => {
          ui.item = item;
          drawLog();
          for (const row of document.querySelectorAll('#tr-rows .arow[data-item]')) row.classList.toggle('sel', row.dataset.item === item);
          document.querySelector(`#tr-rows .arow[data-item="${CSS.escape(item)}"]`)?.scrollIntoView({ block: 'nearest' });
        });
        chart.range(ui.range === 'all' ? null : Number(ui.range));
        local.chart = chart;
      }
    } else {
      $('tr-chart').hidden = true;
      $('tr-leg').innerHTML = '<span class="muted">The chart appears once this trader has started.</span>';
    }
  });
  view.classList.toggle('comparing', ui.comparing);
  drawLog();
}

function drawLog() {
  const pane = $('tr-pane');
  const all = items(local.detail);
  if (!all[ui.item]) ui.item = Object.keys(all).find(k => k.startsWith('t:pos:')) ?? Object.keys(all).find(k => k.startsWith('t:trade:')) ?? null;
  const it = all[ui.item];
  const top = pane.dataset.key === ui.item ? ($('tr-log')?.scrollTop ?? 0) : 0;
  pane.dataset.key = ui.item ?? '';
  pane.innerHTML = it ? paneHtml(it, ui.item, 'tr-log')
    : '<div class="phead"><h2>Decision log</h2></div><div class="pbody" id="tr-log"><p class="muted">Select a position, order or trade of this trader to read why it was made.</p></div>';
  $('tr-log').scrollTop = top;
  for (const row of document.querySelectorAll('#tr-rows .arow')) row.classList.toggle('sel', row.dataset.item === ui.item);
}

// --- loading --------------------------------------------------------------------------------------

async function loadBoard() {
  const seq = ++local.seq;
  try {
    const board = await api('/api/traders');
    if (seq !== local.seq) return;
    local.board = board;
    local.error = null;
  } catch (error) {
    if (seq !== local.seq) return;
    local.error = error.message;
  }
  if (state.tab === 'traders') draw();
}

async function loadDetail() {
  const id = state.selected.traders;
  if (!id) return;
  const seq = ++local.dseq;
  try {
    const detail = await api(`/api/traders/${encodeURIComponent(id)}`);
    if (seq !== local.dseq) return;
    local.detail = detail;
    local.detailError = null;
  } catch (error) {
    if (seq !== local.dseq) return;
    local.detailError = error.message;
  }
  if (state.tab === 'traders') drawDetail();
}

async function loadCompare() {
  const ids = [...ui.checked];
  const seq = ++local.cseq;
  local.compare = null;
  drawDetail();
  try {
    const body = await api(`/api/traders/compare?ids=${ids.map(encodeURIComponent).join(',')}`);
    if (seq !== local.cseq) return;
    local.compare = body;
  } catch (error) {
    if (seq !== local.cseq) return;
    local.compare = null;
    local.detailError = error.message;
    ui.comparing = false;
  }
  if (state.tab === 'traders') drawDetail();
}

function draw() {
  const view = $('v-traders');
  const board = local.board;
  view.classList.toggle('nopanels', !ui.panels);
  $('tr-panels').textContent = ui.panels ? 'Hide panels' : 'Show panels';
  $('tr-panels').setAttribute('aria-pressed', String(!ui.panels));
  if (!board) {
    $('tr-list').innerHTML = `<div class="aempty">${local.error ? `Couldn't load the traders: ${esc(local.error)}` : 'Loading…'}</div>`;
    return;
  }
  const rows = board.rows ?? [];
  if (!rows.some(r => r.id === state.selected.traders)) {
    state.selected.traders = ordered(rows)[0]?.id ?? null;
  }
  keepScroll(view, () => {
    $('tr-high').innerHTML = highlightsHtml(board.highlights);
    drawBoard();
    const notes = [...(board.errors ?? []), board.error, local.error ? `Couldn't refresh: ${local.error}` : null].filter(Boolean);
    $('tr-errors').hidden = !notes.length;
    $('tr-errors').textContent = notes.join(' · ');
  });
  if (local.detail?.id !== state.selected.traders || !ui.comparing) drawDetail();
}

function render() {
  draw();
  loadBoard().then(() => (ui.comparing ? loadCompare() : loadDetail()));
}

function select(id) {
  if (!id) return;
  state.selected.traders = id;
  ui.comparing = false;
  ui.item = null;
  for (const row of document.querySelectorAll('#tr-list .trrow')) row.classList.toggle('sel', row.dataset.trader === id);
  drawDetail();
  loadDetail();
}

// --- wiring -----------------------------------------------------------------------------------------

function toggle(set, key) {
  if (set.has(key)) set.delete(key);
  else set.add(key);
}

$('v-traders').addEventListener('change', event => {
  const box = event.target.closest('[data-check]');
  if (box) {
    if (box.checked && ui.checked.size < COMPARE_MAX) ui.checked.add(box.dataset.check);
    else ui.checked.delete(box.dataset.check);
    drawBoard();
    return;
  }
  if (event.target.id === 'tr-groupby') {
    ui.groupBy = event.target.value;
    ui.collapsed.clear();
    drawBoard();
  }
});

$('v-traders').addEventListener('click', event => {
  const t = event.target;
  if (t.closest('[data-check]') || t.closest('select')) return;
  if (t.closest('#tr-head') && sort.click(event)) return;
  const step = t.closest('#tr-pane .dstep[data-step]');
  if (step && document.body.classList.contains('compact') && !t.closest('a')) {
    toggle(local.open, step.dataset.step);
    step.classList.toggle('open', local.open.has(step.dataset.step));
    return;
  }
  const hit = sel => t.closest(sel);
  let el;
  if ((el = hit('[data-pin]'))) {
    toggle(ui.pins, el.dataset.pin);
    writeList('traders.pins', ui.pins);
    drawBoard();
  } else if ((el = hit('[data-period]'))) {
    ui.period = el.dataset.period;
    drawBoard();
  } else if ((el = hit('[data-fstrategy]'))) {
    toggle(ui.strategies, el.dataset.fstrategy);
    drawBoard();
  } else if ((el = hit('[data-fband]'))) {
    toggle(ui.bands, el.dataset.fband);
    drawBoard();
  } else if ((el = hit('[data-fregime]'))) {
    toggle(ui.regimes, el.dataset.fregime);
    drawBoard();
  } else if ((el = hit('tr[data-regime]'))) {
    const key = el.dataset.regime;
    const only = ui.regimes.size === 1 && ui.regimes.has(key);
    ui.regimes = only ? new Set() : new Set([key]);
    drawBoard();
  } else if ((el = hit('[data-ftoggle]'))) {
    const key = el.dataset.ftoggle;
    if (key === 'ticker') ui.ticker = null;
    else ui[key] = !ui[key];
    drawBoard();
  } else if ((el = hit('tr[data-strategy]'))) {
    const key = el.dataset.strategy;
    const only = ui.strategies.size === 1 && ui.strategies.has(key);
    ui.strategies = only ? new Set() : new Set([key]);
    drawBoard();
  } else if ((el = hit('[data-ticker]'))) {
    ui.ticker = ui.ticker === el.dataset.ticker ? null : el.dataset.ticker;
    drawBoard();
  } else if ((el = hit('[data-group]'))) {
    toggle(ui.collapsed, el.dataset.group);
    drawBoard();
  } else if (hit('#tr-compare')) {
    if (ui.checked.size >= 2) {
      ui.comparing = true;
      loadCompare();
    }
  } else if (hit('#tr-compare-close')) {
    ui.comparing = false;
    drawDetail();
  } else if (hit('#tr-panels')) {
    ui.panels = !ui.panels;
    writeFlag('traders.panels-hidden', !ui.panels);
    draw();
  } else if ((el = hit('[data-range]'))) {
    ui.range = el.dataset.range;
    writeList('traders.range', [ui.range]);
    for (const b of el.parentElement.children) b.setAttribute('aria-pressed', String(b === el));
    local.chart?.range(ui.range === 'all' ? null : Number(ui.range));
  } else if ((el = hit('[data-item]'))) {
    ui.item = el.dataset.item;
    drawLog();
  } else if ((el = hit('[data-trader]'))) {
    select(el.dataset.trader);
  }
});

$('v-traders').addEventListener('keydown', event => {
  if (event.key !== 'Enter' && event.key !== ' ') return;
  const el = event.target.closest('.trrow[data-trader], tr[data-strategy], tr[data-regime], .arow[data-item]');
  if (el && el === event.target) {
    event.preventDefault();
    el.click();
  }
});

export default { render, select, filter: drawBoard };

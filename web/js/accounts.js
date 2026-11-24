/* The Accounts tab (addendum A5, A11, A20; the approved mockup mockup-accounts/accounts-mockup-color.html): both
   account cards, one chart of their value with QQQ, each account's positions, orders, trades and orders that
   never filled, and the selected row's decision log as numbered steps.

   Data from /api/accounts, fetched when the tab opens and on every refresh while it is on screen. The log lines
   were written by the engine when each thing happened; this file only lays them out, by what they say. Every
   line, reason and name goes through esc: Claude's order reasons are untrusted text. The trade history sorts by
   a clicked header and the header's search narrows every list by ticker (A22).

   Compact view: the cards keep value, today, total return and vs QQQ; trades, orders and never-filled rows keep
   their first line; each decision-log step shows its title and one headline line taken from its own log lines,
   and opens to its full body on a click.

   An open position's pane starts with the position tracker: a bar from the stop to the target (or, with no
   target, to the 2R level the server gives) with the entry and the current price placed on it; the numbers under
   it come from the payload. The Traders tab reuses the rows, the tracker and the decision-log pane from here. */

import { searchFor, setFiltered, state } from '../app.js';
import { clearCharts, equityChart } from './charts.js';
import { hasText, sortButtons, sorter } from './tables.js';
import { api, esc, isShort, keepScroll, money, pct, ptClock, ptDay, ptStamp, dayLabel, sideChip } from './util.js';

const $ = id => document.getElementById(id);
const MINUS = '−';
const NAMES = ['rules', 'claude'];
const LABELS = { rules: 'Rules', claude: 'Claude' };
const BLURBS = { rules: 'follows the trade plans to the letter', claude: 'its own judgment, from the research run' };
const STYLES = { day: 'Day', trend: 'Trend', dip: 'Dip' };
const STYLE_WORDS = { day: 'Day trade', trend: 'Trend trade', dip: 'Dip buy' };
// An order's side in words: a short is sold short and bought back to cover.
const SIDE_WORDS = { buy: 'Buy', sell: 'Sell', short: 'Sell short', cover: 'Buy to cover' };
const sideWord = side => SIDE_WORDS[side] ?? cap1(side);
/** The row's side chip: "Short" for a short position or trade and for sell-short and buy-to-cover orders. */
const chipOf = r => sideChip(isShort(r) ? 'short' : 'long');
const TYPES = { market: 'market', limit: 'limit', trigger: 'trigger', close_above: 'close above' };
const EXITS = {
  'target': 'Target', 'stop': 'Stop', 'trend stop': 'Trend stop', 'end of day': 'End of day',
  'end of day (late)': 'End of day (late)', 'sell order': 'Claude sold', 'time stop': 'Time stop',
  'cover order': 'Claude covered', 'part sale': 'Part sale',
};
const NEVER = { rejected: 'Rejected', expired: 'Expired', cancelled: 'Cancelled' };
const STEP_TITLES = {
  1: 'Why this trade', 2: 'Why this price', 3: 'Why this many shares', 4: 'Stops and targets', 5: 'Why it closed', 6: 'Never filled',
};
const PENDING = {
  2: 'Written when it fills: the 5-minute bar, the fill rule and the slippage.',
  3: 'Written when it fills: the sizing sum and the binding limit.',
  4: 'Written when it fills: the stop and target, then every change.',
  5: 'Written when it closes.',
};
const GAP_NOTE = 'Hatched breaks are times the PC was off or asleep: nothing was traded or recorded then.';

// The latest /api/accounts payload (or the error fetching it), the chart's marker handle, the fetch in flight and
// the decision-log steps opened in the compact view ("rules:trade:3:2").
const local = { payload: null, error: null, chart: null, seq: 0, open: new Set() };
// The trade history's sort (both accounts): the date newest first, text A to Z, P&L biggest first.
const TRADE_COLUMNS = [['date', 'Closed'], ['ticker', 'Ticker'], ['style', 'Style'], ['pnl', 'P&L'], ['pnl_pct', 'P&L %']];
const sort = sorter('trades', { date: 'desc', ticker: 'asc', style: 'asc', pnl: 'desc', pnl_pct: 'desc' }, () => redrawLists());
const tradeValue = (r, col) => ({
  date: Date.parse(r.exit_at ?? ''), ticker: r.symbol, style: r.style, pnl: r.pnl, pnl_pct: r.pnl_pct,
})[col];

// --- formatting -----------------------------------------------------------------------------

const cap1 = s => (s ? s[0].toUpperCase() + s.slice(1) : '');
export const signedMoney = v => (v == null || !Number.isFinite(v) ? '—' : `${v >= 0 ? '+' : MINUS}${money(Math.abs(v))}`);
const wholeMoney = v => (v == null || !Number.isFinite(v) ? '—' : `$${Math.round(Math.abs(v)).toLocaleString('en-US')}`);
const shares = n => (n == null ? '—' : Number(n).toLocaleString('en-US'));
export function upDown(v, text) {
  if (v == null || !Number.isFinite(v)) return '<span class="muted">—</span>';
  return `<span class="${v >= 0 ? 'up' : 'down'}">${v >= 0 ? '▲' : '▼'} ${esc(text)}</span>`;
}
/** The server's change over the latest session: "▲ +$1,240.15 today (+1.2%)", "▼ Fri −$310.00 (−0.3%)", "—". */
export function dayChange(d) {
  if (d?.change == null || !Number.isFinite(d.change)) return '<span class="muted">—</span>';
  const amount = d.is_today ? `${signedMoney(d.change)} today` : `${d.label} ${signedMoney(d.change)}`;
  const text = `${amount} (${pct(d.pct)})`;
  if (d.change === 0) return `<span class="muted">${esc(text)}</span>`;
  return upDown(d.change, text);
}
const styleTag = style => `<span class="stag ${STYLES[style] ? style : ''}">${esc(STYLES[style] ?? style)}</span>`;
const typeWord = type => TYPES[type] ?? type ?? '';
const exitWord = reason => EXITS[reason] ?? cap1(reason ?? '');

// --- the rows that can be selected ------------------------------------------------------------

/** Every selectable row by id ("rules:trade:3"): its account, kind (pos, ord, trade, not) and record. */
function items(payload) {
  const all = {};
  for (const a of payload?.accounts ?? []) {
    for (const r of a.positions ?? []) all[`${a.name}:pos:${r.id}`] = { a, kind: 'pos', r };
    for (const r of a.orders ?? []) all[`${a.name}:ord:${r.id}`] = { a, kind: 'ord', r };
    for (const r of a.trades ?? []) all[`${a.name}:trade:${r.id}`] = { a, kind: 'trade', r };
    for (const r of a.rejected ?? []) all[`${a.name}:not:${r.id}`] = { a, kind: 'not', r };
  }
  return all;
}

// --- cards ------------------------------------------------------------------------------------

function cardHead(name, started) {
  return `<div class="head"><i class="sw"></i><h2>${LABELS[name]}</h2><span class="sub c-hide">${BLURBS[name]}</span><div class="spacer"></div>`
    + `<span class="sub">${started ? `since ${esc(dayLabel(started))}` : 'not started'}</span></div>`;
}

/** What became of the last research run's orders, with each dropped entry's reason (A11). */
function claudeCaption(payload) {
  const orders = payload.research_orders ?? {};
  const research = state.data?.research ?? {};
  if (orders.state === 'applied') {
    const run = research.started_at ? ` <b>${esc(ptClock(research.started_at))}</b>` : '';
    const model = research.model ? ` (${esc(research.model)})` : '';
    const drops = (orders.dropped ?? []).map(d => esc(d.entry?.symbol ? `${d.entry.symbol}: ${d.reason}` : d.reason));
    return `<div class="acap">Orders from the${run} research run${model}: ${esc(orders.message)}`
      + `${drops.length ? ` <span class="w">(${drops.join('; ')})</span>` : ''}</div>`;
  }
  return `<div class="acap warn">⚠ ${esc(orders.message || 'No research run has handed over orders yet.')}</div>`;
}

/** The Rules account's portfolio heat as the server worked it out: open and pending risk as a share of equity,
    against the cap its buys are sized under. */
function heatLine(h) {
  if (!h || !Number.isFinite(h.fraction)) return '';
  const share = v => `${(v * 100).toFixed(1)}%`;
  const near = h.cap_fraction != null && h.fraction >= h.cap_fraction * 0.8;
  const title = `Open positions ${wholeMoney(h.open)} + pending buys ${wholeMoney(h.pending)} at risk if every stop is hit`;
  return `<div class="ln heat c-hide" title="${esc(title)}"><span class="k">Heat</span><b class="${near ? 'hot' : ''}">${esc(share(h.fraction))}</b>`
    + `${h.cap_fraction != null ? `<span class="k">of a ${esc(`${Math.round(h.cap_fraction * 100)}%`)} cap</span>` : ''}</div>`;
}

function card(payload, name) {
  const a = (payload.accounts ?? []).find(x => x.name === name);
  if (!a) {
    return cardHead(name, null) + `<div class="acct"><div class="aval"><div class="big">${money(100000)}</div><div class="ln"><span class="k">starting cash</span></div></div>`
      + '<div class="aempty">No trades yet. The accounts start on the first trading day the app runs.</div></div>';
  }
  const winRate = v => (v == null ? '<span class="muted">—</span>' : `${Math.round(v * 100)}%`);
  const row = (label, s = {}) => `<tr><th>${label}</th><td>${esc(s.trades ?? 0)}</td><td>${winRate(s.win_rate)}</td>`
    + `<td>${s.avg_win == null ? '<span class="muted">—</span>' : upDown(1, wholeMoney(s.avg_win))}</td>`
    + `<td>${s.avg_loss == null ? '<span class="muted">—</span>' : upDown(-1, wholeMoney(s.avg_loss))}</td></tr>`;
  const caption = name === 'rules'
    ? (payload.trend_skipped ? `<div class="acap warn">⚠ ${esc(payload.trend_skipped)}</div>` : '<div class="acap">Trades the rule plans: day picks, trend picks and dip buys.</div>')
    : claudeCaption(payload);
  const s = a.stats ?? {};
  return cardHead(name, a.started_on) + `<div class="acct">
    <div class="aval"><div class="big">${money(a.equity)}</div>
      <div class="ln">${upDown(a.total_return, pct(a.total_return))}<span class="k">total return</span></div>
      <div class="ln today">${dayChange(a.today)}</div>
      <div class="ln">${upDown(a.vs_qqq, pct(a.vs_qqq))}<span class="k">vs QQQ</span></div>
      <div class="ln c-hide"><span class="k">Cash</span><b>${money(a.cash)}</b></div>
      ${a.short_reserve > 0 ? `<div class="ln c-hide" title="Cash held against the open shorts: 100% of their value, marked to market"><span class="k">Short reserve</span><b>${money(a.short_reserve)}</b></div>` : ''}
      <div class="ln c-hide"><span class="k">Max drawdown</span>${upDown(a.max_drawdown, pct(a.max_drawdown))}</div>
      ${name === 'rules' ? heatLine(a.heat) : ''}</div>
    <table class="astats c-hide"><thead><tr><th></th><th>Trades</th><th>Win rate</th><th>Avg win</th><th>Avg loss</th></tr></thead>
      <tbody>${row('All', s.all)}${row('Day', s.day)}${row('Trend', s.trend)}${row('Dip', s.dip)}${s.short?.trades ? row('Shorts', s.short) : ''}</tbody></table></div><div class="c-hide">${caption}</div>`;
}

// --- lists ------------------------------------------------------------------------------------

export function rowHtml(id, it, selected = state.selected.accounts) {
  const { kind, r } = it;
  const open = `<div class="arow k-${kind}${id === selected ? ' sel' : ''}" data-item="${esc(id)}" role="button" tabindex="0">`;
  const tk = `<span class="tk">${esc(r.symbol)}</span>`;
  const chip = chipOf(r);
  if (kind === 'pos') {
    const short = isShort(r);
    const moved = r.initial_stop != null && (short ? r.stop < r.initial_stop : r.stop > r.initial_stop);
    const raised = moved ? ` <span class="muted">(${short ? 'lowered' : 'raised'} from ${money(r.initial_stop)})</span>` : '';
    return `${open}<span class="when">${esc(ptDay(r.entry_at))}</span>${tk}
      <span class="mid">${chip}${styleTag(r.style)}<span>${money(r.entry)} → ${money(r.price)}</span><span class="muted">· ${shares(r.shares)} sh</span></span>
      <span class="amt">${upDown(r.pnl, signedMoney(r.pnl))}</span>
      <span class="when t">${esc(ptClock(r.entry_at))}</span><span class="awhy"><span class="txt">stop ${money(r.stop)}${raised} · ${r.target != null ? `${short ? 'cover at' : 'target'} ${money(r.target)}` : 'no target'}</span></span>
      <span class="amt t">${esc(pct(r.pnl_pct))}</span></div>`;
  }
  if (kind === 'ord') {
    return `${open}<span class="when">${esc(ptDay(r.created_at))}</span>${tk}
      <span class="mid">${chip}${styleTag(r.style)}<span>${esc(sideWord(r.side))} ${esc(typeWord(r.type))} ${r.price != null ? money(r.price) : ''}</span>${r.stop != null ? `<span class="muted">· stop ${money(r.stop)}</span>` : ''}</span>
      <span class="amt"><span class="xtag st-open">${r.expires === 'gtc' ? 'Until cancelled' : 'Today only'}</span></span>
      <span class="when t">${esc(ptClock(r.created_at))}</span><span class="awhy"><span class="txt">${esc(r.reason)}</span></span><span></span></div>`;
  }
  if (kind === 'trade') {
    return `${open}<span class="when">${esc(ptDay(r.exit_at))}</span>${tk}
      <span class="mid">${chip}${styleTag(r.style)}<span>${money(r.entry_price)} → ${money(r.exit_price)}</span><span class="muted">· ${shares(r.shares)} sh</span></span>
      <span class="amt">${upDown(r.pnl, signedMoney(r.pnl))}</span>
      <span class="when t">${esc(ptClock(r.exit_at))}</span><span class="awhy"><span class="xtag">${esc(exitWord(r.exit_reason))}</span><span class="txt">${esc(r.entry_reason)}</span></span>
      <span class="amt t">${esc(pct(r.pnl_pct))}</span></div>`;
  }
  return `${open}<span class="when">${esc(ptDay(r.closed_at ?? r.created_at))}</span>${tk}
    <span class="mid">${chip}${styleTag(r.style)}<span>${esc(sideWord(r.side))} ${esc(typeWord(r.type))} ${r.price != null ? money(r.price) : ''}</span></span>
    <span class="amt"><span class="xtag st-${NEVER[r.status] ? r.status : 'expired'}">${esc(NEVER[r.status] ?? cap1(r.status))}</span></span>
    <span class="when t">${esc(ptClock(r.closed_at ?? r.created_at))}</span><span class="awhy"><span class="txt">${esc(r.status_reason)}</span></span><span></span></div>`;
}

/** An account's lists, narrowed to tickers holding `query`; `counts` adds up the rows shown and listed. */
function listHtml(payload, all, name, query, counts) {
  const a = (payload.accounts ?? []).find(x => x.name === name);
  const group = (title, n, extra = '') => `<div class="group">${title}<span>${n}</span>${extra ? `<em>${extra}</em>` : ''}</div>`;
  if (!a) {
    return ['Open positions', 'Open orders', 'Trade history'].map(t => `${group(t, 0)}<div class="aempty">Nothing yet.</div>`).join('');
  }
  const noMatch = '<div class="aempty">No match.</div>';
  const rows = (kind, records, empty) => {
    const kept = records.filter(r => hasText(query, r.symbol));
    counts.shown += kept.length;
    counts.total += records.length;
    const shown = kind === 'trade' ? sort.apply(kept, tradeValue) : kept;
    if (!shown.length) return records.length ? noMatch : empty;
    return shown.map(r => rowHtml(`${name}:${kind}:${r.id}`, all[`${name}:${kind}:${r.id}`])).join('');
  };
  const noOrders = name === 'rules'
    ? 'None open. Day orders expire at the close.'
    : "None open. Each research run replaces Claude's unfilled orders.";
  const trades = a.trades.length > 1 ? sortButtons(TRADE_COLUMNS, sort.sort) : '';
  return group('Open positions', a.positions.length) + rows('pos', a.positions, '<div class="aempty">None. All cash.</div>')
    + group('Open orders', a.orders.length) + rows('ord', a.orders, `<div class="aempty">${noOrders}</div>`)
    + group('Trade history', a.trades.length, sort.sort ? '' : 'newest first') + trades
    + rows('trade', a.trades, '<div class="aempty">No closed trades yet.</div>')
    + group('Never filled', a.rejected.length, 'rejected, expired, cancelled') + rows('not', a.rejected, '<div class="aempty">None.</div>');
}

/** Both accounts' lists, with the header's search applied and its count reported. */
function drawLists(payload, all) {
  const query = searchFor('accounts');
  const counts = { shown: 0, total: 0 };
  for (const name of NAMES) $(`a-rows-${name}`).innerHTML = listHtml(payload, all, name, query, counts);
  setFiltered('accounts', counts.shown, counts.total);
}

/** Draws the lists again for a new sort or search; the selected row stays selected. */
function redrawLists() {
  if (!local.payload) return;
  drawLists(local.payload, items(local.payload));
}

// --- the decision log: each step's lines, laid out by what they say -----------------------------

/** "fill = … = $287.10" with the last amount in bold. */
function boldEnd(line) {
  const m = /^(.*?)(\$[\d,]+\.\d\d)$/.exec(line);
  return m ? `${esc(m[1])}<b>${esc(m[2])}</b>` : esc(line);
}

function claudeBits(line) {
  if (line.startsWith('Claude: ')) return `<blockquote class="quote"><span class="ql">Claude's reason, word for word</span>${esc(line.slice(8))}</blockquote>`;
  if (line === 'Claude gave no reason') return '<p class="muted">Claude gave no reason.</p>';
  return null;
}

/** A step's lines as label / value rows: the order, where the level came from, the bar, the fill rule, the
    slippage and the exit. Returns the rows and the price after slippage, when a line gives one. */
function kvRows(lines, firstLabel = '') {
  let out = '';
  let end = '';
  lines.forEach((line, i) => {
    let k;
    let v;
    let m;
    if (/^bar /.test(line)) [k, v] = ['Bar', esc(cap1(line.slice(4)))];
    else if (/fill = /.test(line)) [k, v] = ['Fill rule', boldEnd(line)];
    else if ((m = /^slippage (.*?)(?: → (\S+))?$/.exec(line))) {
      [k, v] = ['Slippage', `${esc(m[1])}, against you`];
      end = m[2] ?? '';
    } else if (/^end of day: /.test(line)) [k, v] = ['Exit', `<b>End of day</b>: ${esc(line.slice(12))}`];
    else if (/^time stop: /.test(line)) [k, v] = ['Exit', `<b>Time stop</b>: ${esc(line.slice(11))}`];
    else if ((m = /^(target|stop|trend stop) (\$\S+)$/.exec(line))) [k, v] = ['Exit', `<b>${esc(cap1(m[1]))}</b> at ${esc(m[2])}`];
    else if (/^(market|limit|trigger|close above|close_above) order/.test(line)) [k, v] = ['Order', esc(cap1(line))];
    else [k, v] = [i === 0 && firstLabel ? firstLabel : 'Level from', esc(cap1(line))];
    out += `<span>${k}</span><div>${v}</div>`;
  });
  return { html: out ? `<div class="kvs">${out}</div>` : '', end };
}

/** Step 3's sizing sum as a table of the three limits, the binding one marked. */
function sizingTable(lines) {
  const get = re => lines.map(l => re.exec(l)).find(Boolean) ?? null;
  const equity = get(/^equity at the time: (.*)$/);
  const budget = get(/^risk budget: (\S+) = (.*)$/);
  const risk = get(/^risk per share = entry − stop = (.*) = (\S+) → the risk limit allows (.*)$/);
  const cap = get(/^position cap: (\S+) of equity = (\S+) → (.*)$/);
  const cash = get(/^cash available: (\S+) → (.*)$/);
  const heat = get(/^portfolio heat cap: (\S+) of equity = (\S+), less (\S+) open and pending risk = (\S+) room → (.*)$/);
  const chosen = get(/^chosen: (.*), limited by (.*)$/);
  const atRisk = get(/^at risk: (\S+) \((.*)\)$/);
  if (!equity || !risk || !cap || !cash || !chosen) return null;
  const entry = risk[1].split(' − ')[0];
  const bind = chosen[2];
  const tr = (key, label, how, n) => `<tr class="${bind === key ? 'bind' : ''}"><td>${label}${bind === key ? '<span class="bindtag">binding</span>' : ''}</td>`
    + `<td class="how">${how}</td><td><b>${esc(n)}</b></td></tr>`;
  const limits = heat ? 'four' : 'three';
  const result = /^0 share/.test(chosen[1])
    ? `<b>0 shares: nothing could be bought</b><span>the smallest of the ${limits} is ${esc(bind)}, so the order was rejected</span>`
    : `<b>${esc(cap1(chosen[1]))}</b><span>the smallest of the ${limits}, limited by ${esc(bind)}`
      + `${atRisk ? ` · at risk if stopped: <b class="inline">${esc(atRisk[1])}</b>, ${esc(atRisk[2])}` : ''}</span>`;
  return `<div class="sizing"><div class="eqline"><span>Equity at the time <b>${esc(equity[1])}</b></span>`
    + `<span>Risk budget, ${esc(budget?.[1] ?? '')} of equity <b>${esc(budget?.[2] ?? '—')}</b></span></div>
    <table><thead><tr><th>Limit</th><th>How many shares it allows</th><th>Shares</th></tr></thead><tbody>
    ${tr('the risk budget', 'Risk', `${esc(budget?.[2] ?? '')} ÷ risk per share <b>${esc(risk[2])}</b> <span class="muted">(entry ${esc(risk[1])})</span>`, risk[3])}
    ${tr('the position cap', 'Position cap', `${esc(cap[1])} of equity ${esc(cap[2])} ÷ entry ${esc(entry)}`, cap[3])}
    ${tr('available cash', 'Cash', `cash available ${esc(cash[1])} ÷ entry ${esc(entry)}`, cash[2])}
    ${heat ? tr('the portfolio heat cap', 'Heat cap', `${esc(heat[1])} of equity ${esc(heat[2])} − ${esc(heat[3])} already at risk = ${esc(heat[4])} ÷ risk per share <b>${esc(risk[2])}</b>`, heat[5]) : ''}
    </tbody></table><div class="chosen">${result}</div></div>`;
}

function step1(lines, it) {
  let lead = '';
  let out = '';
  let claude = '';
  let rest = '';
  for (const line of lines) {
    const c = claudeBits(line);
    if (c) claude += c;
    else if (/^Rule plan at the time: /.test(line)) rest += `<span>Rule plan then</span><div>${esc(line.slice(23))}</div>`;
    else if (/^Claude (followed|adjusted|acted)/.test(line)) rest += `<span>Claude</span><div><span class="verdict">${esc(cap1(line.replace(/^Claude /, '')))}</span></div>`;
    else if (/^Research run: /.test(line)) rest += `<span>Placed by</span><div>the research run of ${esc(line.slice(14))}</div>`;
    else if (/[✓✗]$/.test(line)) {
      out += `<ul class="checks">${line.split(' · ').map(part => {
        const ok = part.endsWith('✓');
        return `<li class="${ok ? 'ok' : 'no'}"><i>${ok ? '✓' : '✗'}</i>${esc(part.slice(0, -1).trim())}</li>`;
      }).join('')}</ul>`;
    } else if (/^(Setup|Market|In-play score)/.test(line)) out += `<div class="ctx">${line.split(' · ').map(p => `<span>${esc(cap1(p))}</span>`).join('')}</div>`;
    else lead += `<p class="lead">${esc(line)}</p>`;
  }
  const rule = it.a.name === 'rules' && (it.r.entry_reason || it.r.reason)
    ? `<blockquote class="quote rule"><span class="ql">The rule in words, saved with the order</span>${esc(it.r.entry_reason || it.r.reason)}</blockquote>` : '';
  return claude + lead + out + rule + (rest ? `<div class="kvs">${rest}</div>` : '');
}

/** How step 2 names the fill: a short's entry was sold short, a long's bought. */
const filledWord = lines => (lines.some(l => /^sell-short /.test(l)) ? 'Shorted at' : 'Bought at');

function step2(lines) {
  const { html, end } = kvRows(lines.filter(l => !l.startsWith('Claude: ')));
  return html + (end ? `<div><span class="endval"><span>${filledWord(lines)}</span><b>${esc(end)}</b><span>a share, after slippage</span></span></div>` : '');
}

function step3(lines) {
  return sizingTable(lines) || `<div class="kvs">${lines.map(l => `<span></span><div>${esc(l)}</div>`).join('')}</div>`;
}

function step4(entries) {
  let base = '';
  const changes = [];
  for (const line of entries.flatMap(e => e.lines)) {
    let m;
    if ((m = /^initial stop (\$\S+)(?: = (.*))?$/.exec(line))) base += `<span>Stop</span><div><b>${esc(m[1])}</b>${m[2] ? ` <span class="muted">= ${esc(m[2])}</span>` : ''}</div>`;
    else if ((m = /^target (\$\S+)(?: = (.*))?$/.exec(line))) base += `<span>Target</span><div><b>${esc(m[1])}</b>${m[2] ? ` <span class="muted">= ${esc(m[2])}</span>` : ''}</div>`;
    else if ((m = /^no target(?:: (.*))?$/.exec(line))) base += `<span>Target</span><div>None${m[1] ? ` <span class="muted">· ${esc(m[1])}</span>` : ''}</div>`;
    else if ((m = /^(\d{4}-\d\d-\d\d): (.*)$/.exec(line))) changes.push(`<li><span>${esc(dayLabel(m[1]))}</span><span>${esc(cap1(m[2]))}</span></li>`);
    else base += `<span></span><div>${esc(line)}</div>`;
  }
  return `<div class="kvs">${base}</div>`
    + (changes.length ? `<div class="subhead">Stop changes since, newest last</div><ul class="changes">${changes.join('')}</ul>` : '');
}

function step5(lines) {
  let quote = '';
  let run = '';
  const result = {};
  const rest = [];
  for (const line of lines) {
    let m;
    const c = claudeBits(line);
    if (c) quote += c;
    else if (/^Research run: /.test(line)) run = `<span>Sell placed by</span><div>the research run of ${esc(line.slice(14))}</div>`;
    else if (line === 'market order from Claude') continue;
    else if ((m = /^P&L (\S+) \((.*)\)$/.exec(line))) result.pnl = m;
    else if ((m = /^(\S+R) against the planned risk$/.exec(line))) result.r = m[1];
    else if ((m = /^held (.*)$/.exec(line))) result.held = m[1];
    else rest.push(line);
  }
  const { html, end } = kvRows(rest);
  let tiles = '';
  if (result.pnl) {
    const neg = result.pnl[1].startsWith(MINUS);
    const rNeg = result.r?.startsWith(MINUS);
    tiles = `<div class="results"><div><span>Result</span><b class="${neg ? 'down' : 'up'}">${neg ? '▼' : '▲'} ${esc(result.pnl[1])}</b> <small class="${neg ? 'down' : 'up'}">${esc(result.pnl[2])}</small></div>`
      + `<div><span>Against the planned risk</span><b class="${rNeg ? 'down' : 'up'}">${result.r ? `${rNeg ? '▼' : '▲'} ${esc(result.r)}` : '—'}</b></div>`
      + `<div><span>Held</span><b>${esc(result.held ?? '—')}</b></div></div>`;
  }
  return quote + (run ? `<div class="kvs">${run}</div>` : '') + html
    + (end ? `<div><span class="endval"><span>Sold at</span><b>${esc(end)}</b><span>a share, after slippage</span></span></div>` : '') + tiles;
}

function step6(lines, it) {
  const [why = '', ...rest] = lines;
  const sizing = rest.findIndex(l => l.startsWith('equity at the time'));
  const kv = kvRows(sizing >= 0 ? rest.slice(0, sizing) : rest, 'Detail');
  return `<p class="notwhy${it.r.status === 'rejected' ? '' : ' plain'}">${esc(cap1(why))}</p>` + kv.html
    + (sizing >= 0 ? (sizingTable(rest.slice(sizing)) || '') : '');
}

const RENDER = { 1: step1, 2: step2, 3: step3, 5: step5, 6: step6 };

/** Why an open position is still open, in words from its own levels. */
function stillOpen(it) {
  const r = it.r;
  const ways = [`its stop, now ${money(r.stop)}`];
  if (r.target != null) ways.push(`its target ${money(r.target)}`);
  if (r.style === 'day') ways.push('the end of the day');
  if (r.style === 'dip') ways.push('the time stop');
  if (it.a.name === 'claude') ways.push('a sell order from a research run');
  const last = ways.pop();
  return `Still open. It closes at ${ways.length ? `${ways.join(', ')} or ${last}` : last}.`;
}

/** A step's one headline line for the compact view, taken from its own log lines: what the step decided. */
function stepSummary(n, lines) {
  const find = re => lines.find(l => re.test(l));
  if (n === 1) return find(/^(?!Rule plan at the time: |Research run: |Setup|Market|In-play score)(?!.*[✓✗]$)/) ?? lines[0];
  if (n === 2) {
    const end = /→ (\S+)$/.exec(find(/^slippage /) ?? '')?.[1];
    return end ? `${filledWord(lines)} ${end} a share, after slippage` : (find(/fill = /) ?? lines[0]);
  }
  if (n === 3) return cap1(find(/^chosen: /)?.slice(8) ?? lines[0]);
  if (n === 4) {
    const stop = find(/^initial stop /)?.split(' = ')[0];
    const target = find(/^(target|no target)/)?.split(/ = |: /)[0];
    return [stop && cap1(stop), target].filter(Boolean).join(' · ') || lines[0];
  }
  if (n === 5) {
    const exit = find(/^(target|stop|trend stop) \$|^end of day: |^time stop: |^sell order/);
    return [exit && cap1(exit), find(/^P&L /)].filter(Boolean).join(' · ') || lines[0];
  }
  return cap1(lines[0]);
}

function steps(it, id) {
  const key = n => `${id}:${n}`;
  const openTag = (n, cls) => `<li class="dstep${cls}${local.open.has(key(n)) ? ' open' : ''}" data-step="${esc(key(n))}">`;
  const byStep = {};
  for (const entry of it.r.log ?? []) (byStep[entry.step] ??= []).push(entry);
  const wanted = it.kind === 'not' ? [1, 6] : [1, 2, 3, 4, 5];
  let html = '';
  for (const n of wanted) {
    const entries = byStep[n];
    if (!entries) {
      if (n === 1 && it.kind === 'not') {
        const why = it.a.name === 'claude'
          ? `${claudeBits(`Claude: ${it.r.reason ?? ''}`) ?? ''}<p class="muted small">The entry was dropped when the orders file was checked, so there is no rule-plan comparison.</p>`
          : `<p class="lead">${esc(it.r.reason)}</p>`;
        html += `${openTag(1, ' st1')}<div class="dnum">1</div><div><div class="dhead"><h3>${STEP_TITLES[1]}</h3><span class="dt">${esc(ptStamp(it.r.created_at))}</span></div><div class="dbody">${why}</div></div></li>`;
        continue;
      }
      let note = it.kind === 'ord' ? PENDING[n] : null;
      if (it.kind === 'ord' && n === 2 && (it.r.where_lines ?? []).length) {
        note = `${kvRows(it.r.where_lines).html}<p>${PENDING[2]}</p>`;
      } else if (note) note = esc(note);
      if (it.kind === 'pos' && n === 5) note = esc(stillOpen(it));
      if (!note) continue;
      html += `<li class="dstep pending st${n}"><div class="dnum">${n}</div><div><div class="dhead"><h3>${STEP_TITLES[n]}</h3></div><div class="dbody">${note}</div></div></li>`;
      continue;
    }
    const lines = entries.flatMap(e => e.lines);
    const body = n === 4 ? step4(entries) : RENDER[n](lines, it);
    const title = n === 6 ? `Never filled: ${esc(String(entries[0].title ?? '').toLowerCase())}` : esc(entries[0].title || STEP_TITLES[n]);
    html += `${openTag(n, `${n === 6 ? ' not' : ''} st${n}`)}<div class="dnum">${n}</div><div><div class="dhead"><h3>${title}</h3>`
      + `<span class="dt">${esc(ptStamp(entries[0].at))}</span></div><div class="dsum c-only">${esc(stepSummary(n, lines) ?? '')}</div>`
      + `<div class="dbody">${body}</div></div></li>`;
  }
  return `<ol class="dlog">${html}</ol>`;
}

function atRisk(log) {
  const line = ((log ?? []).find(s => s.step === 3)?.lines ?? []).find(l => l.startsWith('at risk: '));
  const m = line && /^at risk: (\S+) \((.*) of the account\)$/.exec(line);
  return m ? [m[1], m[2]] : null;
}

function facts(it) {
  const r = it.r;
  const fact = (k, v, small = '') => `<div><span>${esc(k)}</span><b>${v}</b><small>${small ? esc(small) : '&nbsp;'}</small></div>`;
  const risk = atRisk(r.log);
  const short = isShort(r);
  const moved = r.initial_stop != null && (short ? r.stop < r.initial_stop : r.stop > r.initial_stop);
  const stop = moved
    ? fact('Stop now', money(r.stop), `from ${money(r.initial_stop)}`) : fact('Stop', money(r.stop), short ? 'initial, above' : 'initial');
  const target = fact(short ? 'Cover at' : 'Target', r.target != null ? money(r.target) : 'None', short && r.target != null ? 'below' : '');
  if (it.kind === 'trade' || it.kind === 'pos') {
    const entry = it.kind === 'trade' ? r.entry_price : r.entry;
    const second = it.kind === 'trade'
      ? fact(short ? 'Covered' : 'Sold', money(r.exit_price), `${ptDay(r.exit_at)}, ${ptClock(r.exit_at)}`)
      : fact('Now', money(r.price), 'latest price');
    const held = short
      ? fact('Shares', esc(shares(r.shares)), `${wholeMoney(r.reserve ?? r.shares * entry)} cash reserve`)
      : fact('Shares', esc(shares(r.shares)), `${wholeMoney(r.shares * entry)} in`);
    return fact(short ? 'Shorted' : 'Bought', money(entry), `${ptDay(r.entry_at)}, ${ptClock(r.entry_at)}`) + second
      + held + stop + target
      + fact('At risk', esc(risk ? risk[0] : '—'), risk ? `${risk[1]} of equity` : '');
  }
  const when = it.kind === 'ord' ? r.created_at : (r.closed_at ?? r.created_at);
  return fact('Order', esc(`${sideWord(r.side)} ${typeWord(r.type)}`), STYLE_WORDS[r.style] ?? '') + fact('Level', money(r.price))
    + fact('Stop', money(r.stop)) + target
    + fact('Good for', r.expires === 'gtc' ? 'GTC' : 'Today', r.expires === 'gtc' ? 'until cancelled' : 'expires at the close')
    + fact(it.kind === 'ord' ? 'Placed' : (NEVER[r.status] ?? 'Closed'), esc(ptDay(when)), ptClock(when));
}

// --- the position tracker: where an open position stands between its stop and its target ----------------------

const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);

/** The tracker bar for an open position (payload fields only: entry, price, stop, initial_stop, target, two_r,
    pnl, pnl_pct, r_multiple, to_stop, to_target, held, side). The bar always runs from the bad end on the left (the
    stop, in red) to the good end on the right (the target). A long's prices rise left to right; a short's fall
    left to right, so its stop sits on the left although it is above the price, its target (where it is covered)
    on the right below, and a falling price moves the marker toward the target. Every level is placed on one
    linear scale between the stop end (the farther of the stop and the initial stop) and the target, or, with no
    target, the farther of the price and the 2R level; a price beyond either end sits at the end with a note. */
export function positionTracker(r) {
  if (r == null || ![r.entry, r.price, r.stop].every(Number.isFinite)) return '';
  const short = r.side === 'short';
  const dir = short ? -1 : 1; // +1: a higher price is better (long); −1: a lower price is better (short)
  const hasTarget = r.target != null && Number.isFinite(r.target);
  const initial = Number.isFinite(r.initial_stop) ? r.initial_stop : r.stop;
  const bad = short ? Math.max(r.stop, initial) : Math.min(r.stop, initial);
  const good = hasTarget ? r.target : (short ? Math.min(r.price, r.two_r ?? r.entry) : Math.max(r.price, r.two_r ?? r.entry));
  if (!((good - bad) * dir > 0)) return '';
  const at = v => clamp(((v - bad) / (good - bad)) * 100, 0, 100);
  const entryAt = at(r.entry);
  const nowAt = at(r.price);
  const up = (r.price - r.entry) * dir >= 0; // in profit
  const pastStop = (r.price - r.stop) * dir < 0;
  const pastTarget = hasTarget && (r.price - r.target) * dir > 0;
  const note = pastStop ? (short ? 'above stop' : 'below stop') : pastTarget ? 'beyond target' : '';
  const moved = (r.stop - initial) * dir > 0;
  const tick = (cls, x, title) => `<i class="pt-${cls}" style="left:${x.toFixed(2)}%"${title ? ` title="${esc(title)}"` : ''}></i>`;
  const right = hasTarget
    ? `<span class="pt-end r"><span class="k">${short ? 'Cover at ▼ below' : 'Target'}</span><b class="up">${esc(money(r.target))}</b></span>`
    : `<span class="pt-end r"><span class="k">No target (trailing)</span><b class="muted">${r.two_r != null ? `2R ${esc(money(r.two_r))}` : ''}</b></span>`;
  const stopLabel = short ? `Stop loss ▲ above${moved ? ' (lowered)' : ''}` : `Stop loss${moved ? ' (raised)' : ''}`;
  const stat = (k, v) => `<span><span class="k">${esc(k)}</span>${v}</span>`;
  const stats = [
    stat('Unrealised', upDown(r.pnl, `${signedMoney(r.pnl)} (${pct(r.pnl_pct)})`)),
    stat('R multiple', r.r_multiple == null ? '<span class="muted">—</span>' : `<b>${esc(`${r.r_multiple >= 0 ? '+' : MINUS}${Math.abs(r.r_multiple).toFixed(2)}R`)}</b>`),
    stat(short ? 'Up to stop' : 'To stop', `<b>${esc(pct(r.to_stop))}</b>`),
    stat(short ? 'Down to target' : 'To target', r.to_target == null ? '<span class="muted">no target</span>' : `<b>${esc(pct(r.to_target))}</b>`),
    ...(short && r.reserve != null ? [stat('Cash reserve', `<b>${esc(money(r.reserve))}</b>`)] : []),
    ...(short && r.borrow_fee ? [stat('Borrow fee', `<b>${esc(money(r.borrow_fee))}</b>`)] : []),
    stat('Held', `<b>${esc(r.held ?? '—')}</b>`),
  ].join('');
  const label = `${short ? 'Short. ' : ''}Entry ${money(r.entry)}, current ${money(r.price)}, stop ${money(r.stop)}${short ? ' above' : ''}`
    + `${hasTarget ? `, ${short ? 'cover at' : 'target'} ${money(r.target)}${short ? ' below' : ''}` : ', no target'}`;
  return `<div class="ptrack${short ? ' short' : ''}" role="img" aria-label="${esc(label)}">
    <div class="pt-top"><span><span class="k">${short ? 'Shorted at' : 'Entry'}</span> <b>${esc(money(r.entry))}</b></span>${note ? `<span class="pt-note">${esc(note)}</span>` : ''}<span><span class="k">Current</span> <b class="${up ? 'up' : 'down'}">${esc(money(r.price))}</b></span></div>
    <div class="pt-bar"><span class="pt-fill ${up ? 'up' : 'down'}" style="left:${Math.min(entryAt, nowAt).toFixed(2)}%;width:${Math.abs(nowAt - entryAt).toFixed(2)}%"></span>
      ${moved ? tick('init', at(initial), 'initial stop') : ''}${tick('stop', at(r.stop), `stop ${money(r.stop)}`)}${tick('entry', entryAt, `entry ${money(r.entry)}`)}${tick('now', nowAt, `current ${money(r.price)}`)}</div>
    <div class="pt-ends"><span class="pt-end"><span class="k">${esc(stopLabel)}</span><b class="down">${esc(money(r.stop))}</b></span>
      <span class="pt-end c" style="left:${entryAt.toFixed(2)}%"><span class="k">Entry</span><b>${esc(money(r.entry))}</b></span>${right}</div>
    ${short ? '<div class="pt-dir c-hide"><span>◀ price rising</span><span>price falling ▶</span></div>' : ''}
    <div class="pt-stats c-hide">${stats}</div></div>`;
}

export function paneHtml(it, id, bodyId = 'a-body') {
  const r = it.r;
  let tag;
  let total;
  if (it.kind === 'trade') {
    tag = `<span class="tag st-filled">Closed: ${esc(exitWord(r.exit_reason).toLowerCase())}</span>`;
    const closing = (r.log ?? []).find(s => s.step === 5)?.lines ?? [];
    const rr = closing.find(l => / against the planned risk$/.test(l))?.split(' ')[0];
    const held = closing.find(l => l.startsWith('held '));
    const sub = [pct(r.pnl_pct), rr, held].filter(Boolean).join(' · ');
    total = `<div class="total"><b class="${r.pnl >= 0 ? 'up' : 'down'}">${r.pnl >= 0 ? '▲' : '▼'} ${signedMoney(r.pnl)}</b><span>${esc(sub)}</span></div>`;
  } else if (it.kind === 'pos') {
    tag = '<span class="tag st-open">Open position</span>';
    total = `<div class="total"><b class="${r.pnl >= 0 ? 'up' : 'down'}">${r.pnl >= 0 ? '▲' : '▼'} ${signedMoney(r.pnl)}</b><span>${esc(pct(r.pnl_pct))} so far, at ${money(r.price)}</span></div>`;
  } else if (it.kind === 'ord') {
    tag = '<span class="tag st-open">Open order</span>';
    total = `<div class="total"><b class="flat">${money(r.price)}</b><span>${esc(sideWord(r.side).toLowerCase())} ${esc(typeWord(r.type))}, not filled yet</span></div>`;
  } else {
    tag = `<span class="tag st-${NEVER[r.status] ? r.status : 'expired'}">${esc(NEVER[r.status] ?? cap1(r.status))}</span>`;
    total = `<div class="total"><b class="flat">${money(r.price)}</b><span>${esc(sideWord(r.side).toLowerCase())} ${esc(typeWord(r.type))}, never filled</span></div>`;
  }
  const name = state.data?.tickers?.[r.symbol]?.name ?? '';
  return `<div class="phead"><span class="tk">${esc(r.symbol)}</span><div><div class="nm">${esc(name)} ${chipOf(r)}${tag}</div>
      <div class="who"><span class="abadge ${it.a.name}">${LABELS[it.a.name] ?? esc(it.a.label)} account</span> · ${esc(STYLE_WORDS[r.style] ?? r.style)}${r.shares ? ` · ${esc(shares(r.shares))} shares` : ''}</div></div>
      <div class="spacer"></div>${total}</div>
    <div class="pbody scroll" id="${bodyId}">${it.kind === 'pos' ? positionTracker(r) : ''}<div class="facts c-hide">${facts(it)}</div>${steps(it, id)}
      <p class="pfoot c-hide">Each step was written down when it happened and is never rebuilt afterwards. Times are PT.</p></div>`;
}

function emptyPane(message) {
  return `<div class="phead"><h2>Decision log</h2></div><div class="pbody" id="a-body">${message}`
    + '<p class="muted">Each account starts with $100,000 in cash. Select any trade, open position or order to read why it was made: '
    + 'why this trade, why this price, why this many shares, the stops and targets, and why it closed.</p></div>';
}

// --- drawing --------------------------------------------------------------------------------

function markChart(it) {
  if (!local.chart) return;
  if (it && (it.kind === 'trade' || it.kind === 'pos')) local.chart.mark(it.a.name, it.r.entry_at, it.r.exit_at);
  else local.chart.mark(null);
}

function drawPane(all, reveal = false) {
  const pane = $('a-pane');
  const id = state.selected.accounts;
  const it = all[id];
  const top = pane.dataset.key === id ? ($('a-body')?.scrollTop ?? 0) : 0;
  pane.dataset.key = id ?? '';
  pane.innerHTML = it ? paneHtml(it, id) : emptyPane(local.payload?.accounts?.length
    ? '<p class="why">Select a row on the left.</p>'
    : '<p class="why">The accounts start on the first trading day the app runs.</p>');
  $('a-body').scrollTop = top;
  for (const row of document.querySelectorAll('#v-accounts .arow')) {
    const on = row.dataset.item === id;
    row.classList.toggle('sel', on);
    if (on && reveal) row.scrollIntoView({ block: 'nearest' });
  }
  markChart(it);
}

/** The first row to show: the newest Rules trade, else any row. */
function defaultItem(payload, all) {
  for (const a of payload.accounts ?? []) {
    if ((a.trades ?? []).length) return `${a.name}:trade:${a.trades[0].id}`;
  }
  return Object.keys(all)[0] ?? null;
}

function draw() {
  const view = $('v-accounts');
  const payload = local.payload;
  if (!payload) {
    $('a-pane').innerHTML = emptyPane(local.error ? `<p class="why warn">Couldn't load the accounts: ${esc(local.error)}</p>` : '<p class="muted">Loading…</p>');
    return;
  }
  const all = items(payload);
  if (!all[state.selected.accounts]) state.selected.accounts = defaultItem(payload, all);
  keepScroll(view, () => {
    clearCharts(view);
    local.chart = null;
    for (const name of NAMES) $(`a-card-${name}`).innerHTML = card(payload, name);
    drawLists(payload, all);
    const started = (payload.accounts ?? []).length > 0;
    $('a-chart-sub').textContent = started ? `both accounts and QQQ, from $100,000 on ${dayLabel(payload.started_on)}` : 'both accounts and QQQ, from $100,000';
    $('a-note').innerHTML = `${started ? `${esc(GAP_NOTE)} ` : ''}<b>${esc(payload.note)}</b>`
      + (payload.error ? ` <span class="warn">⚠ ${esc(payload.error)}</span>` : '')
      + (local.error ? ` <span class="warn">Couldn't refresh: ${esc(local.error)}</span>` : '');
    if (started) {
      const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
      local.chart = equityChart($('a-chart'), $('a-leg'), $('a-gapbands'), payload.equity, [
        { key: 'rules', name: 'Rules', color: css('--acct-rules') },
        { key: 'claude', name: 'Claude', color: css('--acct-claude') },
        { key: 'qqq', name: 'QQQ', color: css('--acct-qqq'), dashed: true },
      ]);
    } else {
      $('a-chart').hidden = true;
      $('a-gapbands').innerHTML = '';
      $('a-leg').innerHTML = '';
      $('a-chart-sub').textContent = 'The accounts start on the first trading day the app runs.';
    }
    drawPane(all);
  });
}

async function load() {
  const seq = ++local.seq;
  try {
    const payload = await api('/api/accounts');
    if (seq !== local.seq) return;
    local.payload = payload;
    local.error = null;
  } catch (error) {
    if (seq !== local.seq) return;
    local.error = error.message;
  }
  if (state.tab === 'accounts') draw();
}

function render() {
  draw();
  load();
}

function select(id) {
  if (!local.payload || !id) return;
  state.selected.accounts = id;
  drawPane(items(local.payload), true);
}

$('v-accounts').addEventListener('click', event => {
  if (sort.click(event)) return;
  // Compact view: a decision-log step's title opens or closes its full body.
  const step = event.target.closest('.dstep[data-step]');
  if (step && document.body.classList.contains('compact') && !event.target.closest('a')) {
    const on = !local.open.has(step.dataset.step);
    if (on) local.open.add(step.dataset.step);
    else local.open.delete(step.dataset.step);
    step.classList.toggle('open', on);
    return;
  }
  const row = event.target.closest('[data-item]');
  if (row) select(row.dataset.item);
});
$('v-accounts').addEventListener('keydown', event => {
  const row = event.target.closest('[data-item]');
  if (row && (event.key === 'Enter' || event.key === ' ')) {
    event.preventDefault();
    select(row.dataset.item);
  }
});

export default { render, select, filter: redrawLists };

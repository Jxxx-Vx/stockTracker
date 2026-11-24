/* Shared helpers for every tab: escaping, number and time formats, the one way Markdown becomes HTML, the API
   call, and the small bits of row markup (score bar, change, setup tag, plan line).

   Rule for every tab: HTML strings are built only from values passed through esc, safeLink or md. Text from
   feeds and from Claude (headlines, analysis, notes, order reasons) never reaches innerHTML or an attribute any
   other way. The numbers and wording come from the server; nothing here works out a score, level or limit. */

const PT = 'America/Los_Angeles';
const MINUS = '−';
const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const WRITE_METHODS = ['POST', 'DELETE'];
const LINK_ATTRS = 'target="_blank" rel="noopener noreferrer"';
// What the analysis Markdown may become: text structure and links only (no images, forms, frames or styles).
const MARKDOWN_TAGS = ['p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'strong', 'em', 'b', 'i',
  'del', 'code', 'pre', 'blockquote', 'a', 'table', 'thead', 'tbody', 'tr', 'th', 'td'];
const SETUP_CLASSES = {
  'Uptrend': 'su-up', 'Pullback in uptrend': 'su-pull', 'Near the 200-day': 'su-near',
  'Turning up': 'su-turn', 'Downtrend': 'su-down', 'Breaking down': 'su-break',
};
const PLAN_CLASSES = { ok: 'pl-ok', wait: 'pl-wait', skip: 'pl-skip', no_buy: 'pl-none', no_plan: 'pl-none' };

export const REQUEST_HEADER = 'X-StockTracker';

/** Text made safe for HTML, in element content or a quoted attribute. null and undefined become ''. */
export function esc(text) {
  return String(text ?? '').replace(/[&<>"']/g, c => ESCAPES[c]);
}

/** "$1,234.56", "−$3.10", or "—" when there is no number. */
export function money(v) {
  if (v == null || !Number.isFinite(v)) return '—';
  const text = Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${v < 0 ? MINUS : ''}$${text}`;
}

/** A fraction as a signed percentage: 0.034 → "+3.4%", −0.02 → "−2.0%"; "—" when there is no number. */
export function pct(v, digits = 1) {
  if (v == null || !Number.isFinite(v)) return '—';
  const text = Math.abs(v * 100).toFixed(digits);
  if (Number(text) === 0) return `${text}%`;
  return `${v > 0 ? '+' : MINUS}${text}%`;
}

/** How long before `nowIso` the moment `iso` was: "just now", "12m ago", "3h ago", "2d ago". */
export function ago(iso, nowIso) {
  if (!iso) return '';
  const minutes = Math.max(0, (Date.parse(nowIso ?? new Date().toISOString()) - Date.parse(iso)) / 60000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${Math.floor(minutes)}m ago`;
  if (minutes < 48 * 60) return `${Math.floor(minutes / 60)}h ago`;
  return `${Math.floor(minutes / 1440)}d ago`;
}

/** A moment's PT clock time, "7:02 AM". */
export function ptClock(iso) {
  if (!iso) return '';
  return new Date(iso).toLocaleTimeString('en-US', { timeZone: PT, hour: 'numeric', minute: '2-digit' });
}

/** A calendar date (ISO "2026-11-19") as shown: "Thu Nov 19". */
export function dayLabel(isoDate) {
  if (!isoDate) return '';
  const [y, m, d] = isoDate.slice(0, 10).split('-').map(Number);
  const day = new Date(Date.UTC(y, m - 1, d, 12));
  const parts = { timeZone: 'UTC', weekday: 'short', month: 'short', day: 'numeric' };
  const { weekday, month, day: date } = Object.fromEntries(
    new Intl.DateTimeFormat('en-US', parts).formatToParts(day).map(p => [p.type, p.value]));
  return `${weekday} ${month} ${date}`;
}

/** A moment's PT calendar date, "Nov 17". */
export function ptDay(iso) {
  if (!iso) return '';
  return new Date(iso).toLocaleDateString('en-US', { timeZone: PT, month: 'short', day: 'numeric' });
}

/** A moment as the decision log dates it: "Tue Nov 17 · 11:25 AM PT". */
export function ptStamp(iso) {
  if (!iso) return '';
  const day = new Date(iso).toLocaleDateString('en-US', { timeZone: PT, weekday: 'short', month: 'short', day: 'numeric' });
  return `${day.replace(',', '')} · ${ptClock(iso)} PT`;
}

/** A duration in seconds as "6 min" or "45 s". */
export function duration(seconds) {
  if (seconds == null || !Number.isFinite(seconds)) return '';
  return seconds < 60 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`;
}

/** The URL when it is an absolute http(s) one, else null. */
function httpUrl(url) {
  try {
    const parsed = new URL(String(url ?? ''));
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null;
  } catch {
    return null;
  }
}

/** A link that opens in a new tab for an http(s) URL; for anything else, the escaped text alone. */
export function safeLink(url, text) {
  const href = httpUrl(url);
  return href ? `<a href="${esc(href)}" ${LINK_ATTRS}>${esc(text)}</a>` : esc(text);
}

let markdownParser = null;

/** Claude's Markdown as sanitised HTML: marked, then DOMPurify (text structure and links only). Raw HTML
    written into the Markdown is shown as text, never parsed (even DOMPurify's inert parse of an <img onerror>
    trips the page's CSP). Every link opens in a new tab with rel="noopener noreferrer"; a link that isn't
    http(s) is unwrapped to its text. */
export function md(markdown) {
  markdownParser ??= new marked.Marked({
    renderer: { html: raw => esc(typeof raw === 'string' ? raw : raw?.text) },
  });
  const clean = DOMPurify.sanitize(markdownParser.parse(String(markdown ?? '')), {
    ALLOWED_TAGS: MARKDOWN_TAGS,
    ALLOWED_ATTR: ['href', 'title'],
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
  });
  const box = document.createElement('template');  // inert: nothing in it loads or runs
  box.innerHTML = clean;
  for (const link of box.content.querySelectorAll('a')) {
    const href = httpUrl(link.getAttribute('href'));
    if (href) {
      link.setAttribute('href', href);
      link.setAttribute('target', '_blank');
      link.setAttribute('rel', 'noopener noreferrer');
    } else {
      link.replaceWith(...link.childNodes);
    }
  }
  return box.innerHTML;
}

/** Calls the tracker's API on this origin and returns the parsed JSON. POST and DELETE carry the header the
    server requires. A failed call throws an Error with the server's own `error` text. */
export async function api(path, options = {}) {
  const method = (options.method ?? 'GET').toUpperCase();
  const headers = { Accept: 'application/json', ...options.headers };
  if (WRITE_METHODS.includes(method)) headers[REQUEST_HEADER] = '1';
  let body = options.body;
  if (body != null && typeof body !== 'string') {
    body = JSON.stringify(body);
    headers['Content-Type'] = 'application/json';
  }
  let response;
  try {
    response = await fetch(path, { ...options, method, headers, body, credentials: 'same-origin', cache: 'no-store' });
  } catch {
    throw new Error('Could not reach the tracker. Is the server running?');
  }
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    throw new Error(data?.error || `The server answered ${response.status} ${response.statusText}`.trim());
  }
  return data;
}

/** The score bar with its number; dim for names that don't pass their filter. */
export function scoreBar(v, dim = false) {
  if (v == null || !Number.isFinite(v)) return '';
  const width = Math.max(0, Math.min(100, v));
  return `<span class="score${dim ? ' dim' : ''}"><span class="bar"><span style="width:${width.toFixed(1)}%"></span></span>`
    + `<b>${Math.round(v)}</b></span>`;
}

/** Today's move: green ▲ up, red ▼ down, plain when flat, "—" when unknown. */
export function changeTag(move, cls = 'chg') {
  if (move == null || !Number.isFinite(move)) return `<span class="${cls} muted">—</span>`;
  const text = pct(move);
  if (!text.startsWith('+') && !text.startsWith(MINUS)) return `<span class="${cls} muted">${text}</span>`;
  return move > 0 ? `<span class="${cls} up">▲ ${text}</span>` : `<span class="${cls} down">▼ ${text}</span>`;
}

/** A ticker's setup tag from the dashboard payload; leveraged funds and new names say why they have none. */
export function setupTag(symbol, data) {
  const row = (data.trend ?? []).find(r => r.symbol === symbol);
  const ticker = data.tickers?.[symbol];
  if (row?.setup) return `<span class="tag ${SETUP_CLASSES[row.setup] ?? 's-weak'}">${esc(row.setup)}</span>`;
  if (row?.status === 'leveraged' || ticker?.kind === 'leveraged') {
    return `<span class="muted">day-trade only (${esc(ticker?.tracks || 'leveraged')})</span>`;
  }
  if (row?.status === 'too_new') return '<span class="muted">too new to rank</span>';
  return '';
}

/** A plan's one-line summary as the server words it: its call in the status colour, then the levels. Stale
    plans and plans for the next session say so. */
export function planLine(plan) {
  if (!plan) return '';
  const line = plan.line ?? '';
  const head = plan.headline && line.startsWith(plan.headline) ? plan.headline : '';
  const rest = line.slice(head.length);
  let html = `<div class="planline ${PLAN_CLASSES[plan.status] ?? 'pl-none'}">${head ? `<b>${esc(head)}</b>` : ''}${esc(rest)}`;
  if (plan.for_next_session) html += '<span class="when"> · for the next session</span>';
  if (plan.stale) html += ' <span class="stale-tag">stale: from an older session</span>';
  return `${html}</div>`;
}

const PLAN_SOURCES = { trend: 'trend_plans', dip: 'dip_plans', discount: 'discount_plans', short: 'short_plans' };
/** Each plan style's card title. */
export const PLAN_TITLES = { trend: 'Trade plan', dip: 'Dip plan', discount: 'Discount plan', short: 'Short plan' };

/** The plan that fits a ranked name best, as the server chose it (plan_choice: trend, dip or discount), with
    `kind` saying which, the other plans worth listing (`alternates`, each { kind, plan }) and the server's `note`
    when the chosen plan is a "No buy". Without a choice, the trend plan, or the dip plan of a dip buy whose trend
    plan has no buy. */
export function bestPlan(data, symbol) {
  const choice = data.plan_choice?.[symbol];
  const of = kind => data[PLAN_SOURCES[kind]]?.[symbol] ?? null;
  if (choice?.style && of(choice.style)) {
    const alternates = (choice.alternates ?? []).filter(of).map(kind => ({ kind, plan: of(kind) }));
    return { plan: of(choice.style), kind: choice.style, alternates, note: choice.note ?? '' };
  }
  const trend = of('trend');
  const dip = (data.dip_picks ?? []).includes(symbol) ? of('dip') : null;
  if (dip && (!trend || trend.status === 'no_buy' || trend.status === 'no_plan')) {
    return { plan: dip, kind: 'dip', alternates: [], note: '' };
  }
  return { plan: trend, kind: 'trend', alternates: [], note: '' };
}

/** A discount plan's ladder as a small table: each tranche's level, how far under the high, and whether it is
    buyable now; with "Your position" sized (plan.mine), each tranche's shares and their cost too. '' for any other
    plan. */
export function ladderTable(plan) {
  if (!plan?.ladder?.length) return '';
  const steps = plan.mine?.shares > 0 ? plan.mine.steps ?? [] : [];
  const sized = steps.length > 0;
  const rows = plan.ladder.map(t => {
    const s = steps.find(step => step.n === t.n);
    const mine = sized ? `<td class="num">${esc(s?.shares ?? '')}</td><td class="num">${s ? `~${wholeDollars(s.cost)}` : ''}</td>` : '';
    return `<tr${t.now ? ' class="now"' : ''}><td>${esc(t.n)}</td><td class="num">${money(t.level)}</td>`
      + `<td class="num">${esc(`${Math.round(t.below * 100)}%`)} under</td><td>${t.now ? 'buy now' : 'limit, waits'}</td>${mine}</tr>`;
  }).join('');
  const head = sized ? '<th class="num">Your shares</th><th class="num">Cost</th>' : '';
  return `<table class="ladder"><thead><tr><th>Tranche</th><th class="num">Level</th><th class="num">Off the high</th><th></th>${head}</tr></thead><tbody>${rows}</tbody></table>`;
}

/** Whole dollars, "$4,570" or "−$3,500" (signed: "+$1,234"); "—" when there is no number. */
export function wholeDollars(v, signed = false) {
  if (v == null || !Number.isFinite(v)) return '—';
  const rounded = Math.round(v);
  const text = `$${Math.abs(rounded).toLocaleString('en-US')}`;
  if (rounded < 0) return `${MINUS}${text}`;
  return signed && rounded > 0 ? `+${text}` : text;
}

/** "Your position" on a plan card, from the server's plan.mine (tracker/mysize.py): the shares and cost of each
    step, the average cost and break-even, the P&L at each level, reward:risk, the plan type's past results and
    the notes, with a one-line twin for the compact view. Only a hint until the account size is set in Auto. Every
    number is the server's; this only formats and escapes them. */
export function mineBlock(mine) {
  if (!mine) return '';
  if (mine.hint) return `<p class="mine-hint">${esc(mine.hint)}</p>`;
  const notes = (mine.notes ?? []).map(esc).join(' · ');
  const head = `<div class="sechead"><h4>Your position</h4>${notes ? `<span class="sub">${notes}</span>` : ''}</div>`;
  const compact = `<div class="mine-c c-only">${esc(mine.compact)}</div>`;
  if (!(mine.shares > 0)) return `<div class="mine c-hide">${head}<p class="mine-buy">${esc(mine.message)}</p></div>${compact}`;
  const rr = mine.reward_risk != null && Number.isFinite(mine.reward_risk) ? `${esc(mine.reward_risk.toFixed(2))} : 1` : '—';
  const short = mine.side === 'short';
  const cells = [
    cell(short ? 'Shares to short' : 'Shares', esc(mine.shares), short ? `~${wholeDollars(mine.reserve)} cash reserve` : `~${wholeDollars(mine.cost)} in all`),
    cell(short ? 'Short at' : 'Average cost', money(mine.average)),
    cell('Break-even', money(mine.break_even), 'with 0.05% slippage each way'),
    cell('Reward : risk', rr, mine.reward_risk == null ? 'no fixed target' : ''),
  ];
  const tone = v => (v > 0 ? 'up' : v < 0 ? 'down' : '');
  const rows = (mine.levels ?? []).map(l => `<tr><td>${esc(l.label)}${l.note ? `<small>${esc(l.note)}</small>` : ''}</td>`
    + `<td class="num ${tone(l.pnl)}">${wholeDollars(l.pnl, true)}</td><td class="num">${pct(l.pct_position)}</td>`
    + `<td class="num">${pct(l.pct_account, 2)}</td></tr>`).join('');
  const table = '<table class="ladder mine-pnl"><thead><tr><th>If it gets to</th><th class="num">P&amp;L</th>'
    + `<th class="num">Of the position</th><th class="num">Of the account</th></tr></thead><tbody>${rows}</tbody></table>`;
  const ex = mine.expected ?? {};
  const expected = `<p class="mine-exp">${esc(ex.line)}</p>${ex.note ? `<p class="foot">${esc(ex.note)}</p>` : ''}`;
  const math = mine.math ? `<p class="mine-math">${esc(mine.math)}</p>` : '';
  return `<div class="mine c-hide">${head}<p class="mine-buy">${esc(mine.buy_line)}</p>${math}<div class="levels">${cells.join('')}</div>`
    + `${table}${expected}</div>${compact}`;
}

/** The side chip shown on a short (position, order, trade or plan): "Short", '' for a long. Every place that lists
    positions, orders or trades puts it beside the symbol, so a short never reads as a buy. */
export function sideChip(side) {
  if (side !== 'short') return '';
  return '<span class="tag side-short" title="Sold short: cash-secured, 100% of its value held as a reserve">Short</span>';
}

/** Whether a row (position, order or trade) is a short: a position or trade with side "short", or a sell-short
    or buy-to-cover order. */
export function isShort(row) {
  return row?.side === 'short' || row?.side === 'cover';
}

const FOOTNOTE = 'Rule-based levels from price data, not a guarantee.';
const VOL_CLASSES = { Low: 'vol-low', Normal: 'vol-normal', High: 'vol-high', Extreme: 'vol-extreme' };

/** A ticker's volatility chip from the payload's { atr_pct, label, factor }: "High volatility · ATR 4.2%", with the
    risk factor it brings in the tooltip; '' when the ticker has none. */
export function volChip(vol) {
  if (!vol || !VOL_CLASSES[vol.label]) return '';
  const atr = Number.isFinite(vol.atr_pct) ? `${(vol.atr_pct * 100).toFixed(1)}%` : 'n/a';
  const risk = vol.factor != null && vol.factor !== 1 ? `, so the Rules account risks ${vol.factor}× on it` : '';
  return `<span class="tag vol ${VOL_CLASSES[vol.label]}" title="${esc(`ATR(14) is ${atr} of the price${risk}`)}">`
    + `${esc(`${vol.label} volatility · ATR ${atr}`)}</span>`;
}
const PLAN_CARD_CLASSES = { ok: '', wait: 'wait', skip: 'skip', no_buy: 'none', no_plan: 'none' };
const ENTRY_LABELS = { market: 'Buy up to', limit: 'Buy at', trigger: 'Buy above', close_above: 'Buy on a close above' };
// A short plan's entry: a limit sells a rally up to it, a trigger a fall below it.
const SHORT_ENTRY_LABELS = { market: 'Short now', limit: 'Short at', trigger: 'Short below' };

function cell(label, value, small = '') {
  return `<div><span>${esc(label)}</span><b>${value}</b>${small ? `<small>${esc(small)}</small>` : ''}</div>`;
}

/** A trade-plan card from a plan as the server sends it: its call, the level cells, the rule in words and the
    footnote, with "Your position" (mineBlock) when the server sized it. `title` heads it ("Trade plan", "Dip plan"); `more` is extra HTML after the rule; `vol` is the
    ticker's volatility, shown as a chip beside the title. A skip greys its cells; a stale plan and a plan for the
    next session say so. */
export function planCard(plan, title = 'Trade plan', more = '', vol = null) {
  if (!plan) return '';
  const when = [plan.for_next_session ? 'for the next session' : '', plan.inputs?.session ? `from the ${dayLabel(plan.inputs.session)} session` : '']
    .filter(Boolean).join(', ');
  const cells = [];
  const discount = plan.style === 'discount';
  const short = plan.side === 'short';
  if (short && plan.entry != null) {
    cells.push(cell(SHORT_ENTRY_LABELS[plan.order] ?? 'Short at', money(plan.entry)));
  } else if (discount && plan.entry != null) {
    cells.push(cell('Average cost', money(plan.inputs?.average ?? plan.entry), 'planned, all 3 tranches'));
  } else if (plan.entry != null) {
    const entry = plan.order === 'market' && plan.inputs?.cap != null ? plan.inputs.cap : plan.entry;
    cells.push(cell(ENTRY_LABELS[plan.order] ?? 'Buy at', money(entry)));
  }
  else if (plan.inputs?.trigger != null) cells.push(cell('Candidate above', money(plan.inputs.trigger)));
  if (discount && plan.inputs?.high_52w != null) cells.push(cell('52-week high', money(plan.inputs.high_52w)));
  if (plan.stop != null) cells.push(cell('Stop', money(plan.stop), short ? 'above the entry' : ''));
  if (plan.target != null) cells.push(cell(short ? 'Cover at' : discount ? 'Sell half at' : 'Target', money(plan.target)));
  if (discount && plan.risk_pct != null && Number.isFinite(plan.risk_pct)) {
    cells.push(cell('Risk', esc(`${(plan.risk_pct * 100).toFixed(1)}%`), 'average to stop'));
  } else if (plan.reward_risk != null && Number.isFinite(plan.reward_risk)) {
    cells.push(cell('Reward : risk', `${esc(plan.reward_risk.toFixed(2))} : 1`));
  } else if (plan.risk_pct != null && Number.isFinite(plan.risk_pct)) {
    cells.push(cell('Risk', esc(`${(plan.risk_pct * 100).toFixed(1)}%`), 'entry to stop'));
  }
  return `<div class="plan ${PLAN_CARD_CLASSES[plan.status] ?? 'none'}${short ? ' short-plan' : ''}">
    <div class="sechead"><h3>${esc(title)}</h3>${sideChip(plan.side)}${volChip(vol)}${when ? `<span class="sub">${esc(when)}</span>` : ''}${plan.stale ? '<span class="stale-tag">stale: from an older session</span>' : ''}</div>
    <div class="plan-main"><div class="plan-call">${esc(plan.headline)}</div><div class="levels">${cells.join('')}</div></div>
    ${plan.status === 'ok' ? ladderTable(plan) : ''}${mineBlock(plan.mine)}<p class="plan-rule">${esc(plan.rule)}</p>${more}<p class="foot">${FOOTNOTE}</p></div>`;
}

/** Headlines naming a ticker (A14): research's key ones first with a "Key" badge, then the rest as the server
    ordered them. Each opens in a new tab when its link is http(s); otherwise it is plain text. */
export function headlineList(rows, nowIso) {
  const sorted = [...(rows ?? [])].sort((a, b) => Number(Boolean(b.key)) - Number(Boolean(a.key)));
  if (!sorted.length) return '<p class="muted">No headlines naming it in the last 72 hours.</p>';
  return `<div class="hl-list">${sorted.map(h => `<div class="hl-row"><span class="hl" title="${esc(h.title)}">`
    + `${h.key ? '<span class="badge key">Key</span> ' : ''}${safeLink(h.url, h.title)}</span>`
    + `<span class="src">${esc(h.source)}, ${esc(ago(h.published, nowIso))}</span></div>`).join('')}</div>`;
}

/** Keeps the scroll position of every scrolling element with an id under `root` while `draw` replaces them. */
export function keepScroll(root, draw) {
  const scrolled = [...root.querySelectorAll('[id]')].filter(el => el.scrollTop > 0).map(el => [el.id, el.scrollTop]);
  draw();
  for (const [id, top] of scrolled) {
    const el = document.getElementById(id);
    if (el) el.scrollTop = top;
  }
}

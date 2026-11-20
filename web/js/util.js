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

/** Claude's Markdown as sanitised HTML: marked, then DOMPurify (text structure and links only). Every link
    opens in a new tab with rel="noopener noreferrer"; a link that isn't http(s) is unwrapped to its text. */
export function md(markdown) {
  const clean = DOMPurify.sanitize(marked.parse(String(markdown ?? '')), {
    ALLOWED_TAGS: MARKDOWN_TAGS,
    ALLOWED_ATTR: ['href', 'title'],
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

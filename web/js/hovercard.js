/* The ticker hover card: rest the pointer on a ticker anywhere on the page (a watchlist row's symbol, a headline's
   ticker chip, a trade, the Traders crowd …) and a small card shows its price and today's move, a one-month
   sparkline, its setup and Best buys score, the plan that fits it best and, when the account size is set, what
   "Your position" would buy. Click the ticker as before to open it.
   A ticker is any small element whose whole text is a watchlist symbol, or an element carrying data-sym. Everything
   but Your position comes from the dashboard payload already on the page; Your position is one /api/ticker call,
   cached until the next refresh. Text is escaped; the sparkline is a plain SVG polyline. */

import { state } from '../app.js';
import { api, bestPlan, changeTag, esc, money, planLine, setupTag } from './util.js';

const SHOW_MS = 350;        // rest this long before the card shows
const HIDE_MS = 150;        // and it lingers this long, so the pointer can move onto it
const SPARK_DAYS = 22;      // about a month of trading days
const SMALL = new Set(['SPAN', 'B', 'STRONG', 'BUTTON', 'A', 'TD', 'TH', 'EM', 'SMALL', 'LI', 'DIV']);

const card = document.createElement('div');
card.className = 'hovercard';
card.setAttribute('role', 'tooltip');
card.hidden = true;
document.body.appendChild(card);

const mine = new Map();     // symbol → Your position's compact line ('' when there is none), for this refresh
let minedAt = null;
let showTimer = 0;
let hideTimer = 0;
let current = null;

const rowOf = (rows, symbol) => (rows ?? []).find(r => r.symbol === symbol);

/** The symbol an element names, or null: data-sym, else its whole text when that is a watchlist symbol. */
function symbolOf(el) {
  if (!state.data || !el || el === card || card.contains(el)) return null;
  const tickers = state.data.tickers ?? {};
  const holder = el.closest('[data-sym]');
  if (holder && holder.dataset.sym && tickers[holder.dataset.sym] && holder.matches('button, .symlink, .tk, span, b, a')) return holder.dataset.sym;
  for (let node = el, depth = 0; node && depth < 2; node = node.parentElement, depth += 1) {
    if (!SMALL.has(node.tagName)) continue;
    const text = node.textContent.trim();
    if (text.length <= 6 && tickers[text] && node.children.length <= 1) return text;
  }
  return null;
}

function sparkSvg(symbol) {
  const rows = (state.data.sparks?.[symbol]?.daily ?? []).slice(-SPARK_DAYS).map(r => r[1]).filter(Number.isFinite);
  if (rows.length < 2) return '';
  const lo = Math.min(...rows);
  const hi = Math.max(...rows);
  const span = hi - lo || 1;
  const points = rows.map((v, i) => `${((i / (rows.length - 1)) * 200).toFixed(1)},${(38 - ((v - lo) / span) * 34).toFixed(1)}`).join(' ');
  const up = rows.at(-1) >= rows[0];
  return `<svg class="hc-spark ${up ? 'up' : 'down'}" viewBox="0 0 200 40" preserveAspectRatio="none" aria-hidden="true">`
    + `<polyline points="${points}" fill="none" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>`
    + `<div class="hc-range"><span>1 month</span><span>${esc(money(lo))} – ${esc(money(hi))}</span></div>`;
}

function render(symbol) {
  const data = state.data;
  const day = rowOf(data.day, symbol);
  const trend = rowOf(data.trend, symbol);
  const price = day?.price ?? trend?.price ?? null;
  const move = day?.move ?? null;
  const name = data.tickers?.[symbol]?.name ?? '';
  const best = trend?.best?.total;
  const { plan } = bestPlan(data, symbol);
  const yours = mine.get(symbol);
  card.innerHTML = `<div class="hc-head"><b class="hc-tk">${esc(symbol)}</b><span class="hc-nm">${esc(name)}</span></div>`
    + `<div class="hc-px"><span class="px">${price == null ? '—' : esc(money(price))}</span>${changeTag(move)}</div>`
    + sparkSvg(symbol)
    + `<div class="hc-tags">${setupTag(symbol, data)}${Number.isFinite(best) ? `<span class="hc-best">Best <b>${esc(Math.round(best))}</b></span>` : ''}</div>`
    + (plan ? `<div class="hc-plan">${planLine(plan)}</div>` : '')
    + (yours ? `<div class="hc-mine">${esc(yours)}</div>` : yours === undefined ? '<div class="hc-mine muted">…</div>' : '')
    + '<div class="hc-foot">Click to open</div>';
}

function place(anchor) {
  const r = anchor.getBoundingClientRect();
  const w = card.offsetWidth;
  const h = card.offsetHeight;
  let left = Math.min(Math.max(8, r.left), innerWidth - w - 8);
  let top = r.bottom + 6;
  if (top + h > innerHeight - 8) top = Math.max(8, r.top - h - 6);
  card.style.left = `${left}px`;
  card.style.top = `${top}px`;
}

async function loadMine(symbol, anchor) {
  if (minedAt !== state.data?.fetched_at) {
    mine.clear();
    minedAt = state.data?.fetched_at;
  }
  if (mine.has(symbol)) return;
  try {
    const detail = await api(`/api/ticker/${encodeURIComponent(symbol)}`);
    // The plan that fits best (plan_choice), else the first plan with a Your position line.
    const style = detail.plan_choice?.style ?? state.data?.plan_choice?.[symbol]?.style;
    const plans = [detail[`${style}_plan`], detail.trend_plan, detail.discount_plan, detail.dip_plan, detail.short_plan, detail.day_plan];
    const found = plans.find(p => p?.mine?.compact);
    mine.set(symbol, found ? found.mine.compact : '');
  } catch {
    mine.set(symbol, '');
  }
  if (current === symbol && !card.hidden) {
    render(symbol);
    place(anchor);
  }
}

function show(symbol, anchor) {
  current = symbol;
  render(symbol);
  card.hidden = false;
  place(anchor);
  loadMine(symbol, anchor);
}

function hide() {
  current = null;
  card.hidden = true;
}

document.addEventListener('pointerover', event => {
  if (event.pointerType === 'touch') return;
  if (card.contains(event.target)) {
    clearTimeout(hideTimer);
    return;
  }
  const symbol = symbolOf(event.target);
  clearTimeout(showTimer);
  if (!symbol) {
    if (!card.hidden) {
      clearTimeout(hideTimer);
      hideTimer = setTimeout(hide, HIDE_MS);
    }
    return;
  }
  clearTimeout(hideTimer);
  const anchor = event.target;
  if (symbol === current && !card.hidden) return;
  showTimer = setTimeout(() => show(symbol, anchor), card.hidden ? SHOW_MS : 60);
});

card.addEventListener('pointerleave', () => {
  clearTimeout(hideTimer);
  hideTimer = setTimeout(hide, HIDE_MS);
});

for (const type of ['scroll', 'keydown', 'click']) document.addEventListener(type, () => { clearTimeout(showTimer); hide(); }, true);

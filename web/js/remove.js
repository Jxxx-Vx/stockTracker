/* "Remove from watchlist" in the Trend and Day trade detail panes (addendum A12, A22): the button, then the same
   confirmation as the watchlist's ×, then DELETE /api/watchlist/<symbol> through util.api (which sends the
   required header) and a refresh. Each pane keeps its own state from removeState(). */

import { refresh } from '../app.js';
import { api, esc } from './util.js';

const KEEPS_POSITIONS = 'Open simulated positions stay until they close.';

/** A pane's removal state: the ticker awaiting "Remove XYZ?", whether the DELETE is running, and its error. */
export function removeState() {
  return { symbol: null, busy: false, error: null };
}

/** The pane's button, and the confirmation strip under the pane's head while `symbol` awaits an answer. Nothing
    for a ticker that isn't on the watchlist (one only held in an account, or just removed). */
export function removeHtml(data, symbol, r) {
  if (!symbol || !data.tickers?.[symbol]) return { button: '', strip: '' };
  const button = `<button class="btn rmbtn" type="button" data-pane-rm="${esc(symbol)}">Remove from watchlist</button>`;
  if (r.symbol !== symbol) return { button, strip: '' };
  const off = r.busy ? ' disabled' : '';
  const strip = `<div class="rmstrip" role="group" aria-label="Confirm removal">`
    + `<span class="ask">Remove ${esc(symbol)}? ${esc(KEEPS_POSITIONS)}</span>`
    + `<span class="acts"><button class="linkbtn" type="button" data-pane-remove="yes"${off}>${r.busy ? 'Removing…' : 'Remove'}</button>`
    + `<span class="muted">·</span><button class="linkbtn" type="button" data-pane-remove="no"${off}>Cancel</button></span>`
    + `${r.error ? `<span class="rmerr">${esc(r.error)}</span>` : ''}</div>`;
  return { button, strip };
}

async function remove(r, redraw) {
  const symbol = r.symbol;
  Object.assign(r, { busy: true, error: null });
  redraw();
  try {
    await api(`/api/watchlist/${encodeURIComponent(symbol)}`, { method: 'DELETE' });
    Object.assign(r, { symbol: null, busy: false });
    await refresh();
  } catch (error) {
    Object.assign(r, { busy: false, error: `Could not remove ${symbol}: ${error.message}` });
    redraw();
  }
}

/** Handles the pane's button and the confirmation's answers; `redraw()` draws the pane again. */
export function wireRemove(pane, r, redraw) {
  pane.addEventListener('click', event => {
    const ask = event.target.closest('[data-pane-rm]');
    const answer = event.target.closest('[data-pane-remove]');
    if (ask) {
      Object.assign(r, { symbol: ask.dataset.paneRm, busy: false, error: null });
      redraw();
      pane.querySelector('[data-pane-remove="no"]')?.focus();
    } else if (answer && !r.busy) {
      if (answer.dataset.paneRemove === 'yes') {
        remove(r, redraw);
      } else {
        Object.assign(r, { symbol: null, error: null });
        redraw();
        pane.querySelector('[data-pane-rm]')?.focus();
      }
    }
  });
}

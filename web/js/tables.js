/* Sorting and search for the lists (addendum A22): the Overview watchlist, the Trend and Day trade rankings and
   the Accounts trade history sort by a clicked column header, and the header's search box narrows the tab on
   screen. Both are display only: rows are ordered and hidden by values the payload already holds, and nothing
   here works out a score, level or limit.

   A table's sort is kept in localStorage under "stocktracker.sort.<table>" and read back only when it names
   one of the table's columns and a direction; anything else counts as no sort (the server's order). */

import { esc } from './util.js';

const PREFIX = 'stocktracker.sort.';
const DIRS = ['asc', 'desc'];
const ARROWS = { asc: '▲', desc: '▼' };
const collator = new Intl.Collator('en-US', { sensitivity: 'base', numeric: true });

/** Missing for sorting: null, undefined, NaN and the empty string. */
const missing = v => v == null || v === '' || (typeof v === 'number' && Number.isNaN(v));

function storageOf(storage) {
  try {
    return storage ?? globalThis.localStorage ?? null;
  } catch {
    return null;  // a browser that refuses storage access
  }
}

/** The saved sort for `table`, `{col, dir}`, when it names one of `keys` and asc or desc; else null. */
export function readSort(table, keys, storage) {
  let saved;
  try {
    saved = JSON.parse(storageOf(storage)?.getItem(PREFIX + table) ?? 'null');
  } catch {
    return null;
  }
  if (!saved || typeof saved !== 'object' || Array.isArray(saved)) return null;
  const { col, dir } = saved;
  if (typeof col !== 'string' || !keys.includes(col) || !DIRS.includes(dir)) return null;
  return { col, dir };
}

/** Saves `sort` for `table`, or forgets it when null. A browser that refuses storage just doesn't remember. */
export function writeSort(table, sort, storage) {
  try {
    const store = storageOf(storage);
    if (sort) store?.setItem(PREFIX + table, JSON.stringify({ col: sort.col, dir: sort.dir }));
    else store?.removeItem(PREFIX + table);
  } catch {
    // nothing to do: the sort still applies until the page reloads
  }
}

/** A saved on/off view setting (the Compact view: "stocktracker.compact"): true only for a stored "1". */
export function readFlag(name, storage) {
  try {
    return storageOf(storage)?.getItem(`stocktracker.${name}`) === '1';
  } catch {
    return false;
  }
}

/** Saves an on/off view setting. A browser that refuses storage just doesn't remember. */
export function writeFlag(name, on, storage) {
  try {
    storageOf(storage)?.setItem(`stocktracker.${name}`, on ? '1' : '0');
  } catch {
    // nothing to do: the setting still applies until the page reloads
  }
}

/** A saved list of short ids (the Traders tab's pinned favourites: "stocktracker.<name>"): only strings of
    a-z, 0-9 and dashes are kept, anything else counts as none. */
export function readList(name, storage) {
  let saved;
  try {
    saved = JSON.parse(storageOf(storage)?.getItem(`stocktracker.${name}`) ?? '[]');
  } catch {
    return [];
  }
  if (!Array.isArray(saved)) return [];
  return saved.filter(v => typeof v === 'string' && /^[a-z0-9][a-z0-9-]{0,39}$/.test(v));
}

/** Saves a list of ids. A browser that refuses storage just doesn't remember. */
export function writeList(name, values, storage) {
  try {
    storageOf(storage)?.setItem(`stocktracker.${name}`, JSON.stringify([...values]));
  } catch {
    // nothing to do: the list still applies until the page reloads
  }
}

/** The sort after clicking `col`: the same column reverses, a new one starts at `firstDir`. */
export function nextSort(sort, col, firstDir = 'desc') {
  if (sort?.col === col) return { col, dir: sort.dir === 'asc' ? 'desc' : 'asc' };
  return { col, dir: firstDir };
}

/** Orders two present values: numbers (and true/false as 1/0) by size, before text, which goes by its words
    case-insensitively. */
function compare(a, b) {
  const x = typeof a === 'boolean' ? Number(a) : a;
  const y = typeof b === 'boolean' ? Number(b) : b;
  const xNum = typeof x === 'number';
  const yNum = typeof y === 'number';
  if (xNum && yNum) return x - y;
  if (xNum !== yNum) return xNum ? -1 : 1;
  return collator.compare(String(x), String(y));
}

/** A sorted copy of `rows` by `valueOf(row, sort.col)`. Missing values go last in either direction and ties keep
    the order the rows came in. Without a sort, the copy keeps the server's order. */
export function sortRows(rows, sort, valueOf) {
  const copy = [...(rows ?? [])];
  if (!sort) return copy;
  const sign = sort.dir === 'asc' ? 1 : -1;
  const keyed = copy.map((row, i) => ({ row, i, v: valueOf(row, sort.col) }));
  keyed.sort((p, q) => {
    const pm = missing(p.v);
    const qm = missing(q.v);
    if (pm || qm) return pm === qm ? p.i - q.i : (pm ? 1 : -1);
    return sign * compare(p.v, q.v) || p.i - q.i;
  });
  return keyed.map(k => k.row);
}

/** A search query as it is compared: trimmed and lower case. */
export function normalize(query) {
  return String(query ?? '').trim().toLowerCase();
}

/** Whether any of `texts` holds the normalized query (an empty one matches everything). */
export function hasText(query, ...texts) {
  if (!query) return true;
  return texts.some(t => t != null && String(t).toLowerCase().includes(query));
}

/** Whether `text` holds every word of the normalized query, in any order (an empty one matches everything). */
export function hasWords(query, text) {
  const words = normalize(query).split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const body = String(text ?? '').toLowerCase();
  return text != null && words.every(w => body.includes(w));
}

/** A table's sort: read back from storage, changed by click(event) for a `[data-sort]` header or the
    `[data-sort-reset]` "Default order" control (the tab passes its panel's clicks), saved, and `redraw()` after
    each change. `firsts` gives each column's first direction: text A to Z ('asc'), numbers biggest first. */
export function sorter(table, firsts, redraw) {
  const keys = Object.keys(firsts);
  const s = {
    sort: readSort(table, keys),
    apply: (rows, valueOf) => sortRows(rows, s.sort, valueOf),
    set(sort) {
      s.sort = sort;
      writeSort(table, sort);
      redraw();
    },
    /** Handles a click on a header or the reset control; true when it was one. */
    click(event) {
      const head = event.target.closest('[data-sort]');
      if (head && keys.includes(head.dataset.sort)) {
        s.set(nextSort(s.sort, head.dataset.sort, firsts[head.dataset.sort]));
        return true;
      }
      if (event.target.closest('[data-sort-reset]')) {
        s.set(null);
        return true;
      }
      return false;
    },
  };
  return s;
}

/** Shows the sort on the static headers under `root`: ▲ or ▼ on the active column, and the "Default order"
    control only while a sort is on. */
export function paintSort(root, sort) {
  for (const head of root.querySelectorAll('[data-sort]')) {
    const on = sort?.col === head.dataset.sort;
    head.classList.toggle('on', on);
    head.querySelector('.dir').textContent = on ? ARROWS[sort.dir] : '';
    head.setAttribute('aria-label', `Sort by ${head.firstChild?.textContent.trim()}${on ? (sort.dir === 'asc' ? ', ascending' : ', descending') : ''}`);
  }
  for (const reset of root.querySelectorAll('[data-sort-reset]')) reset.hidden = !sort;
}

/** Header buttons for a list drawn in JS (the trade history): `columns` is [key, label] pairs. */
export function sortButtons(columns, sort, resetLabel = 'Default order') {
  const heads = columns.map(([key, label]) => {
    const on = sort?.col === key;
    const dir = on ? (sort.dir === 'asc' ? ', ascending' : ', descending') : '';
    return `<button class="sorth${on ? ' on' : ''}" type="button" data-sort="${esc(key)}" aria-label="Sort by ${esc(label)}${dir}">`
      + `${esc(label)}<span class="dir">${on ? ARROWS[sort.dir] : ''}</span></button>`;
  }).join('');
  const reset = sort ? `<button class="linkbtn sortreset" type="button" data-sort-reset>${esc(resetLabel)}</button>` : '';
  return `<div class="sortbar">${heads}${reset}</div>`;
}

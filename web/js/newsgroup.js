/* How the News tab arranges its headlines (display only; the server's rows are not changed): the fund-holdings
   noise test, the Top stories pick and the time groups of the Latest list. Pure functions, no page access, so
   tests/test_web_tables.py can run them in Node. */

const PT = 'America/Los_Angeles';
const HOUR_MS = 3600000;

/** Institutional-holdings filings ("…Holdings Trimmed by…", "…Shares Bought by…"): collapsed, never deleted. */
export const NOISE_PATTERNS = [
  /\bHoldings (Lifted|Trimmed|Raised|Lowered|Decreased|Increased)\b/i,
  /\bPosition (Lessened|Lifted|Raised|Trimmed|Increased|Decreased)\b/i,
  /\bStake (Lowered|Raised|Increased|Decreased|Boosted|Cut)\b/i,
  /\bShares (Bought|Sold|Acquired) by\b/i,
  /\b(Buys|Sells|Acquires) [\d,]+ Shares\b/i,
  /\b(Lowers|Boosts|Raises|Cuts|Trims|Increases|Decreases|Reduces|Grows|Lifts) (Its |Their )?(Position|Stake|Holdings)\b/i,
];

/** The time groups of the Latest list, in order. */
export const GROUPS = [
  { id: 'hour', label: 'Last hour' }, { id: 'today', label: 'Today' },
  { id: 'yesterday', label: 'Yesterday' }, { id: 'earlier', label: 'Earlier' },
];

/** True when a title is a fund-holdings filing. */
export function isNoise(title) {
  const text = String(title ?? '');
  return NOISE_PATTERNS.some(re => re.test(text));
}

function ptDay(ms) {
  return new Date(ms).toLocaleDateString('en-CA', { timeZone: PT });
}

/** Which group a headline published at `iso` falls in, as of `nowIso`: PT calendar days. */
export function groupOf(iso, nowIso) {
  const now = Date.parse(nowIso ?? new Date().toISOString());
  const at = Date.parse(iso);
  if (!Number.isFinite(at)) return 'earlier';
  if (now - at < HOUR_MS) return 'hour';
  const day = ptDay(at);
  if (day === ptDay(now)) return 'today';
  // Noon PT of today minus a day is always yesterday, whatever the DST change.
  const yesterday = ptDay(Date.parse(`${ptDay(now)}T12:00:00Z`) - 24 * HOUR_MS);
  return day === yesterday ? 'yesterday' : 'earlier';
}

const newest = (a, b) => (Date.parse(b.published) || 0) - (Date.parse(a.published) || 0);

/** Top stories: research's key headlines first, then the newest non-noise headline of each ticker not already
    shown. `rows` are the server's rows; returns a subset, in that order. */
export function topStories(rows) {
  const picked = [];
  const seen = new Set();
  const covered = new Set();
  const byTime = [...rows].sort(newest);
  for (const row of byTime) if (row.key) { picked.push(row); seen.add(row); }
  // A key headline doesn't stand in for its ticker's newest one: that can be days newer.
  for (const row of byTime) {
    if (seen.has(row) || isNoise(row.title)) continue;
    const tickers = row.tickers ?? [];
    if (tickers.some(t => !covered.has(t))) {
      picked.push(row);
      for (const t of tickers) covered.add(t);
    }
  }
  return picked;
}

/** The Latest list: `rows` (minus those in `skip`) in time groups, newest first, each split into its stories
    and its fund-holdings noise. Empty groups are left out. */
export function latestGroups(rows, nowIso, skip = new Set()) {
  const out = GROUPS.map(g => ({ ...g, stories: [], noise: [] }));
  const index = Object.fromEntries(out.map(g => [g.id, g]));
  for (const row of [...rows].sort(newest)) {
    if (skip.has(row)) continue;
    const group = index[groupOf(row.published, nowIso)];
    (isNoise(row.title) ? group.noise : group.stories).push(row);
  }
  return out.filter(g => g.stories.length || g.noise.length);
}

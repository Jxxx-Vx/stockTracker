"""Static checks on the page's own files under web/ (addendum A4, A5): nothing loads from another origin, the
vendored libraries are pinned by hash, the shell has its seven tabs, and untrusted text has one way into HTML."""

import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
VENDOR = WEB / "vendor"
TABS = ["overview", "trend", "day", "news", "accounts", "traders", "journal"]
# An absolute URL where the page would fetch it: in src= or href=, in CSS url( ), or in a JS import.
FOREIGN = re.compile(
    r"""(?:\b(?:src|href)\s*=\s*["']?|\burl\(\s*["']?|\bimport\b[^;'"]*["']|\bimport\(\s*["'])https?://""",
    re.IGNORECASE,
)
SHA256 = re.compile(r"\b[0-9a-f]{64}\b")


def _own_files() -> list[Path]:
    """index.html, styles.css and every script of ours (vendor/ holds the libraries)."""
    scripts = [path for path in WEB.rglob("*.js") if VENDOR not in path.parents]
    return [WEB / "index.html", WEB / "styles.css", *scripts]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class _Shell(HTMLParser):
    """The tab buttons' data-tab values and the ids of <main> elements."""

    def __init__(self) -> None:
        super().__init__()
        self.tabs: list[str] = []
        self.views: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if "data-tab" in found:
            self.tabs.append(found["data-tab"])
        if tag == "main" and "view" in (found.get("class") or "").split():
            self.views.append(found.get("id") or "")


def test_page_loads_nothing_from_another_origin():
    files = _own_files()
    assert len(files) > 3  # app.js and web/js/ exist
    for path in files:
        assert FOREIGN.search(_read(path)) is None, f"{path.relative_to(WEB)} loads from another origin"


def test_vendored_files_are_pinned():
    versions = _read(VENDOR / "VERSIONS.md")
    assert "lightweight-charts" in versions and "4.2.3" in versions
    for name in ("marked", "dompurify", "manrope"):
        assert name in versions.lower()
    files = {
        "lightweight-charts.standalone.production.js": VENDOR / "lightweight-charts.standalone.production.js",
        "marked.min.js": VENDOR / "marked.min.js",
        "purify.min.js": VENDOR / "purify.min.js",
        "manrope-latin-wght-normal.woff2": VENDOR / "fonts" / "manrope-latin-wght-normal.woff2",
    }
    rows = {name: line for line in versions.splitlines() for name in files if name in line and SHA256.search(line)}
    assert set(rows) == set(files), "each vendored file needs a row with its SHA-256"
    for name, path in files.items():
        assert SHA256.search(rows[name]).group() == hashlib.sha256(path.read_bytes()).hexdigest(), name
    licences = _read(VENDOR / "LICENSES.md")
    for licence in ("Apache-2.0", "MIT", "MPL-2.0", "OFL-1.1"):
        assert licence in licences


def test_index_has_the_seven_tabs_and_views():
    shell = _Shell()
    shell.feed(_read(WEB / "index.html"))
    assert shell.tabs == TABS
    assert shell.views == [f"v-{tab}" for tab in TABS]
    assert re.search(r'<script[^>]+type="module"[^>]+src="/static/app\.js"', _read(WEB / "index.html"))


def test_no_raw_inner_html_helpers():
    util = _read(WEB / "js" / "util.js")
    for helper in ("esc", "safeLink", "md"):
        assert re.search(rf"export function {helper}\(", util), helper
    assert "DOMPurify.sanitize" in util
    for path in _own_files():
        if path.suffix == ".js" and path.name != "util.js":
            assert "marked.parse" not in _read(path), f"{path.relative_to(WEB)} parses Markdown outside util.md"


def test_every_tab_has_its_module_and_is_registered():
    app = _read(WEB / "app.js")
    for tab in TABS:
        assert (WEB / "js" / f"{tab}.js").exists(), f"js/{tab}.js"
        assert re.search(rf"registerTab\('{tab}', \w+\)", app), f"{tab} is not registered"


def test_markdown_keeps_no_data_or_aria_attributes():
    util = _read(WEB / "js" / "util.js")
    assert "ALLOW_DATA_ATTR: false" in util
    assert "ALLOW_ARIA_ATTR: false" in util


def test_only_util_builds_links_or_calls_fetch():
    """Every request goes through util.api (POST and DELETE carry the header) and every link through safeLink
    or md (http(s) only, new tab, noopener noreferrer)."""
    for path in _own_files():
        if path.suffix == ".js" and path.name != "util.js":
            text = _read(path)
            assert re.search(r"\bfetch\(", text) is None, f"{path.relative_to(WEB)} calls fetch directly"
            assert re.search(r"<a[\s>]", text) is None, f"{path.relative_to(WEB)} writes its own <a> tag"


def test_every_scrolling_panel_has_an_id():
    """The page keeps each scrolling panel's position across re-renders by its id."""
    for path in _own_files():
        for tag in re.findall(r"<[a-z]+[^<>]*\bclass=\"[^\"]*\bscroll\b[^\"]*\"[^<>]*>", _read(path)):
            assert re.search(r"\bid=\"[^\"]+\"", tag), f"{path.relative_to(WEB)}: {tag}"


def test_dip_colour_token():
    assert re.search(r"--style-dip:\s*#[0-9a-f]{6}", _read(WEB / "styles.css"))


def test_the_page_shows_an_unreadable_accounts_database():
    assert "data.accounts_error" in _read(WEB / "js" / "overview.js")
    assert "payload.error" in _read(WEB / "js" / "accounts.js")


# --- A22: sorting, search and visible remove ---------------------------------------------------------------


class _Sortable(HTMLParser):
    """For each element with an id, the data-sort keys and whether a data-sort-reset control sit inside it."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str | None] = []
        self.keys: dict[str, list[str]] = {}
        self.resets: set[str] = set()
        self.inputs: list[dict[str, str | None]] = []
        self.header_ids: list[str] = []
        self.in_header = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if tag == "header":
            self.in_header += 1
        if self.in_header and found.get("id"):
            self.header_ids.append(found["id"])
        if tag == "input":
            self.inputs.append(found | {"_in_header": "1" if self.in_header else ""})
        for owner in filter(None, self.stack):
            if "data-sort" in found:
                self.keys.setdefault(owner, []).append(found["data-sort"])
            if "data-sort-reset" in found:
                self.resets.add(owner)
        if tag not in ("input", "br", "img", "link", "meta"):
            self.stack.append(found.get("id") or found.get("data-table"))

    def handle_endtag(self, tag: str) -> None:
        if tag == "header":
            self.in_header -= 1
        if tag not in ("input", "br", "img", "link", "meta") and self.stack:
            self.stack.pop()


def _sortable() -> _Sortable:
    parsed = _Sortable()
    parsed.feed(_read(WEB / "index.html"))
    return parsed


def test_header_has_one_search_box_and_a_filtered_count():
    parsed = _sortable()
    boxes = [i for i in parsed.inputs if i.get("id") == "search"]
    assert len(boxes) == 1 and boxes[0]["_in_header"] and boxes[0].get("type") == "search"
    assert "search-count" in parsed.header_ids
    app = _read(WEB / "app.js")
    assert "Filtered: " in app
    assert re.search(r"\.textContent = f \? `Filtered: ", app), "the count is set as text"
    assert "'Escape'" in app, "Esc clears the search"


def test_the_four_tables_have_sortable_headers_and_a_default_order_control():
    parsed = _sortable()
    assert parsed.keys["watch-table"] == ["ticker", "score", "price", "move"]
    assert parsed.keys["trend-table"] == ["ticker", "best", "trend", "price", "move", "setup"]
    assert parsed.keys["day-table"] == ["ticker", "move", "rvol", "range", "news", "score"]
    assert {"watch-table", "trend-table", "day-table"} <= parsed.resets
    accounts = _read(WEB / "js" / "accounts.js")
    assert re.search(r"sortButtons\(", accounts) and "data-sort-reset" in _read(WEB / "js" / "tables.js")
    for name in ("overview", "trend", "day", "accounts"):
        assert re.search(r"sorter\('[a-z-]+'", _read(WEB / "js" / f"{name}.js")), f"{name}.js keeps a sort"


def test_sort_state_is_kept_only_through_the_validating_helper():
    for path in _own_files():
        if path.suffix == ".js" and path.name != "tables.js":
            assert "localStorage" not in _read(path), f"{path.relative_to(WEB)} reads localStorage directly"
    tables = _read(WEB / "js" / "tables.js")
    assert re.search(r"try\s*\{[^}]*JSON\.parse", tables), "a saved sort is parsed inside try"


def test_the_search_text_never_reaches_html():
    """The query is only compared with, never written into markup: no template interpolates it."""
    for path in _own_files():
        if path.suffix == ".js":
            text = _read(path)
            assert re.search(r"\$\{[^}]*\b(query|search)\b", text) is None, f"{path.relative_to(WEB)} interpolates the query"


def test_detail_panes_have_a_remove_button_using_the_delete_flow():
    remove = _read(WEB / "js" / "remove.js")
    assert "Remove from watchlist" in remove
    assert re.search(r"api\(`/api/watchlist/\$\{encodeURIComponent\(\w+\)\}`, \{ method: 'DELETE' \}\)", remove)
    assert "Open simulated positions stay until they close." in remove
    for name in ("trend", "day"):
        text = _read(WEB / "js" / f"{name}.js")
        assert "from './remove.js'" in text and "removeHtml(" in text and "wireRemove(" in text, name
    assert 'data-rm="' in _read(WEB / "js" / "overview.js"), "the hover × stays"


def test_every_tab_can_filter():
    for name in TABS:
        text = _read(WEB / "js" / f"{name}.js")
        assert re.search(r"export default \{[^}]*\bfilter\b", text), f"{name}.js exports filter"
        assert f"setFiltered('{name}'" in text, f"{name}.js reports Filtered: N of M"


# --- Compact view: a header toggle that hides the secondary detail, presentation only ------------------------


def test_header_has_the_compact_toggle_next_to_refresh_now():
    page = _read(WEB / "index.html")
    header = page[page.index("<header>") : page.index("</header>")]
    toggle = re.search(r'<button[^>]*id="compact"[^>]*>Compact</button>', header)
    assert toggle and 'aria-pressed="false"' in toggle.group()
    assert header.index('id="compact"') < header.index('id="refresh-now"'), "Compact sits just left of Refresh now"


def test_compact_state_is_a_body_class_saved_through_the_storage_helper():
    app = _read(WEB / "app.js")
    assert "classList.toggle('compact'" in app
    assert "'Full view' : 'Compact'" in app, "the button reads Full view while compact is on"
    assert "readFlag('compact')" in app and "writeFlag('compact'" in app
    tables = _read(WEB / "js" / "tables.js")
    for helper in ("readFlag", "writeFlag"):
        assert re.search(rf"export function {helper}\(", tables), helper
    # the flag is applied once at start-up, before the first refresh, so every 60 s refresh keeps it
    assert app.index("setCompact(readFlag('compact'), false)") < app.rindex("refresh();")


def test_compact_is_presentation_only():
    """No new endpoint or request: compact draws from the payloads the tabs already have."""
    for path in _own_files():
        if path.suffix == ".js":
            assert re.search(r"api\(['`][^'`]*compact", _read(path)) is None, path.name
    css = _read(WEB / "styles.css")
    assert "body:not(.compact) .c-only { display: none !important; }" in css
    assert "body.compact .c-hide { display: none !important; }" in css


def test_compact_blocks_exist_on_every_tab():
    page = _read(WEB / "index.html")
    for block in ('id="o-events-c"', 'id="o-accts"'):
        assert block in page, block
    overview = _read(WEB / "js" / "overview.js")
    assert "function compactLine(" in overview
    assert "e.impact === 'high'" in overview and "HIGH_EVENTS_SHOWN = 2" in overview
    for name in ("trend", "day"):
        assert 'class="cplan c-only"' in _read(WEB / "js" / f"{name}.js"), f"{name}.js rows carry the plan line"
    accounts = _read(WEB / "js" / "accounts.js")
    assert "function stepSummary(" in accounts and 'class="dsum c-only"' in accounts
    assert "esc(stepSummary(" in accounts, "a step's headline line is escaped"
    css = _read(WEB / "styles.css")
    assert "body.compact .hl-list .hl-row:nth-child(n+4)" in css, "at most three headlines"
    assert "body.compact .nline .ntks" in css, "the compact wire keeps the time, tone and title"


def test_compact_styles_keep_to_the_palette():
    """The compact rules use the palette tokens: no hard-coded colours, so no blue, purple or neon slips in."""
    css = _read(WEB / "styles.css")
    compact = css[css.index("/* ---------- Compact view") :]
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", compact) is None


# --- News tab: Top stories and Latest in time groups, fund-holdings filings folded away ------------------------


def test_news_has_top_stories_and_latest_columns():
    page = _read(WEB / "index.html")
    view = page[page.index('id="v-news"') : page.index("</main>", page.index('id="v-news"'))]
    for block in ('id="n-chips"', 'id="n-sub"', 'id="n-top"', 'id="n-list"', ">Top stories<", ">Latest<"):
        assert block in view, block
    assert view.index('id="n-top"') < view.index('id="n-list"'), "Top stories is the left column"
    css = _read(WEB / "styles.css")
    assert "#v-news { grid-template-columns: minmax(0, 40fr) minmax(0, 60fr);" in css
    assert ".nline { display: grid;" in css, "Latest is a one-line wire"
    news = _read(WEB / "js" / "news.js")
    assert "function stories(rows)" in news and "SAME_STORY" in news, "Top stories folds the same event into one"


def test_news_cards_escape_and_link_safely():
    news = _read(WEB / "js" / "news.js")
    assert "safeLink(h.url, h.title)" in news, "titles link through safeLink (http(s), new tab, noopener)"
    assert "esc(h.source)" in news and "esc(t)" in news
    assert re.search(r"\$\{h\.(title|source|url)\}", news) is None, "no raw headline field reaches the HTML"
    assert 'title="${esc(word)}"' in news, "the sentiment word is the row's tooltip"
    assert "hasWords(query, h.title)" in news, "the header search filters the cards"


def test_news_sentiment_borders_use_the_palette_tokens():
    css = _read(WEB / "styles.css")
    assert ".nstory.t-pos { --tone: var(--up); } .nstory.t-neg { --tone: var(--down); }" in css
    assert ".ndot.t-pos { background: var(--up); } .ndot.t-neg { background: var(--down); }" in css
    news = css[css.index("/* ---------- News: ") : css.index("/* ---------- Accounts tab")]
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", news) is None, "news styles use tokens only"


def test_noise_patterns_live_in_one_constant():
    group = _read(WEB / "js" / "newsgroup.js")
    assert group.count("export const NOISE_PATTERNS = [") == 1
    assert "NOISE_PATTERNS" not in _read(WEB / "js" / "news.js"), "news.js asks isNoise via newsgroup.js"
    assert "Fund holdings filings" in _read(WEB / "js" / "news.js")


# --- Auto switches: a header button with a popover of two switches --------------------------------------------


def test_header_has_the_auto_button_next_to_compact():
    page = _read(WEB / "index.html")
    header = page[page.index("<header>") : page.index("</header>")]
    button = re.search(r'<button[^>]*id="auto"[^>]*>Settings</button>', header)
    assert button and 'aria-haspopup="true"' in button.group() and 'aria-expanded="false"' in button.group()
    assert header.index('id="compact"') < header.index('id="auto"') < header.index('id="refresh-now"')
    pop = re.search(r'<div[^>]*id="auto-pop"[^>]*>', header)
    assert pop and " hidden" in pop.group(), "the popover starts closed"
    body = header[pop.start() :]
    assert 'id="auto-research"' in body and 'id="auto-refresh"' in body
    assert "Auto research (6:10 AM + catch-up at login)" in body
    assert "Auto price updates &amp; trading (every 5 min)" in body
    assert "Off = the simulated accounts don’t trade." in body


def test_auto_button_talks_to_the_settings_api_and_closes_on_esc_or_outside_click():
    app = _read(WEB / "app.js")
    assert "api('/api/settings', { method: 'POST', body:" in app, "changes go through api(), which adds the header"
    assert "fetch(" not in app
    assert "button.textContent = 'Settings';" in app and "automatic updates ${on === 2 ? 'on'" in app
    assert "Auto updates off" in app
    assert "closeAutoPop(" in app
    assert "!$('autobox').contains(event.target)" in app, "a click outside closes the popover"


def test_auto_styles_keep_to_the_palette():
    css = _read(WEB / "styles.css")
    auto = css[css.index("/* ---------- Auto switches") : css.index("/* ---------- end Auto switches")]
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", auto) is None, "auto styles use tokens only"


def test_auto_popover_chooses_the_research_model_and_shows_the_last_run():
    page = _read(WEB / "index.html")
    pop = page[page.index('id="auto-pop"') : page.index("</header>")]
    assert "Research by" in pop and '<select id="auto-provider"' in pop and 'id="auto-providers"' in pop
    assert '<select id="auto-model">' in pop and 'id="auto-model-other"' in pop and 'id="auto-lastrun"' in pop
    app = _read(WEB / "app.js")
    assert "saveSetting({ research_model:" in app and "saveSetting({ research_provider:" in app
    assert "Other…" in app, "any model name can be typed"
    assert "${esc(p.label)}" in app and "${esc(p.note)}" in app, "provider labels and notes are escaped"
    assert "`<option value=\"${esc(m.id)}\">${esc(m.label)}</option>`" in app, "model labels are escaped"
    assert "Last run: ${parts.filter(Boolean).map(esc).join(' · ')}" in app, "the last run's text is escaped"


# --- Best buys: the combined ranking ----------------------------------------------------------------------------


def test_best_buys_replace_trend_picks_on_the_overview_and_head_the_trend_tab():
    page = _read(WEB / "index.html")
    assert "Trend picks" not in page and page.count('<h2 class="sec sec-trend">Best buys</h2>') == 2
    overview = _read(WEB / "js" / "overview.js")
    assert "data.best_picks" in overview and "bestPlan(data, symbol)" in overview
    assert "esc(why)" in overview, "the reasons are escaped"


def test_trend_tab_ranks_by_best_and_defaults_its_sort_to_it():
    trend = _read(WEB / "js" / "trend.js")
    assert "sorter('trend', { ticker: 'asc', best: 'desc', trend: 'desc'," in trend
    assert "best: sortRows(ranked, { col: 'best', dir: 'desc' }, bestTotal)" in trend
    assert "col === 'score'" not in trend, "an old saved 'score' sort no longer applies, so Best is the default"


def test_why_its_ranked_here_escapes_every_reason_and_shows_na():
    trend = _read(WEB / "js" / "trend.js")
    assert "Why it's ranked here" in trend
    assert "(c.reasons ?? []).map(r => `<li>${esc(r)}</li>`)" in trend
    assert "n/a — ${esc(c.na || 'no data')}" in trend
    assert "esc(c.label)" in trend and "esc(b.formula)" in trend and "esc(b.note)" in trend
    assert "trendDetail(row, d.trend_breakdown)" in trend, "the trend checks sit inside the Trend card"
    assert 'class="bestsum c-only"' in trend, "compact keeps the total and its top reasons"


def test_best_buys_styles_keep_to_the_palette():
    css = _read(WEB / "styles.css")
    best = css[css.index("/* ---------- Best buys") : css.index("/* ---------- end Best buys")]
    assert ".bcards" in best
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", best) is None, "Best buys styles use tokens only"


# --- Traders tab: leaderboard, scoreboard, crowd, compare, pins; the position tracker -------------------------


def _traders() -> str:
    return _read(WEB / "js" / "traders.js")


def test_traders_tab_is_sixth_after_accounts_with_its_panels():
    page = _read(WEB / "index.html")
    assert page.index('data-tab="accounts"') < page.index('data-tab="traders"')
    for block in ('id="tr-high"', 'id="tr-score"', 'id="tr-crowd"', 'id="tr-list"', 'id="tr-detail"', 'id="tr-pane"',
                  'id="tr-compare"', 'id="tr-panels"'):
        assert block in page, block
    assert 'data-table="traders-table"' in page


def test_traders_reads_only_its_three_endpoints_and_never_works_out_a_metric():
    text = _traders()
    assert "api('/api/traders')" in text
    assert "api(`/api/traders/${encodeURIComponent(id)}`)" in text
    assert "api(`/api/traders/compare?ids=${ids.map(encodeURIComponent).join(',')}`)" in text
    # the numbers come from the payload: no averages, medians, ratios or ranks computed here
    for sum_word in ("reduce(", "Math.sqrt", "median(", "stdev"):
        assert sum_word not in text, sum_word


def test_traders_leaderboard_sorts_every_column_with_return_first_and_pins_on_top():
    text = _traders()
    assert re.search(r"sorter\('traders'", text)
    for col in ("rank", "move", "name", "strategy", "ret", "today", "vs", "win", "dd", "sharpe", "pf", "trades", "value"):
        assert f"['{col}'," in text, col
    assert "const DEFAULT_SORT = { col: 'ret', dir: 'desc' };" in text
    assert "readList('traders.pins')" in text and "writeList('traders.pins'" in text
    assert "ui.pins.has(r.id)" in text
    tables = _read(WEB / "js" / "tables.js")
    assert re.search(r"export function readList\(", tables) and re.search(r"export function writeList\(", tables)


def test_traders_filters_group_period_and_count():
    text = _traders()
    assert "setFiltered('traders', kept.length, rows.length, active())" in text
    for control in ("data-period", "data-fstrategy", "data-fband", "data-ftoggle", "data-ticker", "data-group",
                    "tr-groupby", "data-strategy"):
        assert control in text, control
    assert "board.groups?.[ui.period]?.[ui.groupBy]" in text
    assert "export function setFiltered(tab, shown, total, active = false)" in _read(WEB / "app.js")


def test_traders_compare_uses_the_equity_chart_with_warm_tokens():
    text = _traders()
    assert "COMPARE_MAX = 4" in text and "ui.checked.size < 2" in text
    assert "equityChart(" in text and "--acct-qqq" in text
    css = _read(WEB / "styles.css")
    for i in range(1, 5):
        assert re.search(rf"--cmp-{i}:\s*#[0-9a-f]{{6}}", css), i
    assert re.search(r"--acct-trader:\s*#[0-9a-f]{6}", css)


def test_traders_text_is_escaped_and_reuses_the_accounts_pane():
    text = _traders()
    for field in ("r.name", "r.bio", "d.bio", "d.name", "c.symbol", "g.label"):
        for m in re.finditer(r"\$\{([^}]*" + re.escape(field) + r"[^}]*)\}", text):
            assert "esc(" in m.group(1) or "member(" in m.group(1), m.group(0)
    assert "from './accounts.js'" in text and "paneHtml(" in text and "rowHtml(" in text
    accounts = _read(WEB / "js" / "accounts.js")
    for helper in ("rowHtml", "paneHtml", "positionTracker"):
        assert re.search(rf"export function {helper}\(", accounts), helper


def test_traders_compact_keeps_highlights_and_the_leaderboard():
    page = _read(WEB / "index.html")
    assert re.search(r'class="tr-top c-hide"', page) and re.search(r'id="tr-pane"[^>]*|class="panel c-hide" id="tr-pane"', page)
    css = _read(WEB / "styles.css")
    assert "body.compact #v-traders" in css and "body.compact .tr-cols" in css


def test_position_tracker_places_the_payloads_levels():
    accounts = _read(WEB / "js" / "accounts.js")
    body = accounts[accounts.index("export function positionTracker("):accounts.index("export function paneHtml(")]
    for field in ("r.entry", "r.price", "r.stop", "r.initial_stop", "r.target", "r.two_r", "r.r_multiple",
                  "r.to_stop", "r.to_target", "r.held", "r.pnl"):
        assert field in body, field
    for words in ("Stop loss", "Entry", "Current", "Target", "No target (trailing)", "2R ", "initial stop",
                  "below stop", "beyond target"):
        assert words in body, words
    assert "pt-stats c-hide" in body, "compact keeps the bar and hides the stats row"
    assert "it.kind === 'pos' ? positionTracker(r)" in accounts
    css = _read(WEB / "styles.css")
    block = css[css.index("/* ---------- Position tracker"):css.index("/* ---------- end Position tracker")]
    assert re.search(r"#[0-9a-fA-F]{3,8}|rgba?\(\s*\d", block) is None, "tokens only"
    assert ".pt-fill.up { background: var(--up); }" in block and ".pt-fill.down { background: var(--down); }" in block


# --- Market breadth in the header ---------------------------------------------------------------------------------


def test_mood_line_opens_the_breadth_popover():
    page = _read(WEB / "index.html")
    bar = page[page.index('id="moodbar"') : page.index('id="banner"')]
    assert '<button class="mood" type="button" id="mood" aria-haspopup="dialog"' in bar
    assert 'aria-controls="breadth-pop"' in bar and 'id="breadth-pop" role="dialog"' in bar
    app = _read(WEB / "app.js")
    assert "import { breadthPart, breadthPop } from './js/breadth.js';" in app
    assert "breadthPart(mood?.breadth)" in app and "breadthPop(state.data?.mood)" in app
    assert "!$('moodbox').contains(event.target)" in app and "closeBreadthPop()" in app, "outside click and Esc close it"


def test_breadth_escapes_every_text_and_shows_na():
    js = _read(WEB / "js" / "breadth.js")
    assert "const NA = 'n/a';" in js
    for piece in ("esc(d)", "esc(r)", "esc(s)", "esc(row.name)", "esc(mood.adjusted_by)", "esc(word)", "esc(r.name)"):
        assert piece in js, piece
    assert "innerHTML" not in js, "breadth.js only builds strings; app.js places them"
    for label in ("Leaders today", "Laggards today", "Leaders 20d", "Laggards 20d", "Sectors above 50-day"):
        assert label in js, label


def test_compact_shows_only_the_breadth_label():
    css = _read(WEB / "styles.css")
    assert "body.compact .mood-bd { display: none; }" in css


def test_breadth_styles_keep_to_the_palette():
    css = _read(WEB / "styles.css")
    breadth = css[css.index("/* ---------- Breadth") : css.index("/* ---------- end Breadth")]
    assert ".breadthpop" in breadth
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", breadth) is None, "breadth styles use tokens only"
    for colour in ("blue", "purple", "violet", "cyan", "magenta", "neon"):
        assert colour not in breadth.lower(), colour


# --- Regime sizing: volatility chip, heat, regime-aware traders ---------------------------------------------------


def test_plan_cards_show_the_tickers_volatility_chip():
    util = _read(WEB / "js" / "util.js")
    assert "export function volChip(vol)" in util and "${volChip(vol)}" in util
    assert "export function planCard(plan, title = 'Trade plan', more = '', vol = null)" in util
    body = util[util.index("export function volChip(vol)"):util.index("export function planCard(")]
    assert "esc(`${vol.label} volatility · ATR ${atr}`)" in body, "the label is escaped"
    for word in ("Low", "Normal", "High", "Extreme"):
        assert f"{word}: 'vol-{word.lower()}'" in util, word
    assert "d.volatility" in _read(WEB / "js" / "day.js") and _read(WEB / "js" / "trend.js").count("d.volatility") == 3


def test_the_rules_card_shows_its_heat_and_the_sizing_table_its_heat_row():
    accounts = _read(WEB / "js" / "accounts.js")
    assert "name === 'rules' ? heatLine(a.heat) : ''" in accounts
    for field in ("h.fraction", "h.cap_fraction", "h.open", "h.pending"):
        assert field in accounts, field
    assert "tr('the portfolio heat cap', 'Heat cap'," in accounts


def test_traders_filter_group_and_compare_by_regime_awareness():
    text = _traders()
    assert "['regime', 'Regime-aware']" in text
    assert "data-fregime" in text and "ui.regimes.has(r.regime)" in text and "board.regimes" in text
    assert "scoreboardHtml(board.groups?.[ui.period]?.strategy, board.groups?.[ui.period]?.regime)" in text
    assert "d.regime_aware ?" in text


def test_regime_styles_keep_to_the_palette():
    css = _read(WEB / "styles.css")
    block = css[css.index("/* ---------- Regime sizing") : css.index("/* ---------- end Regime sizing")]
    assert ".tag.vol-extreme" in block and ".trsplit" in block
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", block) is None, "tokens only"
    for colour in ("blue", "purple", "violet", "cyan", "magenta", "neon"):
        assert colour not in block.lower(), colour


# --- One tracker tab: a tab the server opens closes itself when the tracker is already open --------------------


def test_launched_tab_closes_itself_when_another_is_open():
    js = _read(WEB / "js" / "singletab.js")
    assert "new BroadcastChannel(CHANNEL)" in js and "export const LAUNCH_PARAM = 'launched';" in js
    assert "if (event.data === 'hello' && !checking) channel.postMessage('here');" in js, "open tabs answer"
    assert "if (!launched) return;" in js, "only a tab the server opened asks, so tabs opened by hand never close"
    assert "window.close();" in js and "history.replaceState(" in js, "a reload of a launched tab is a normal tab"
    app = _read(WEB / "app.js")
    assert "import { singleTab } from './js/singletab.js';" in app and "singleTab({ onDuplicate:" in app
    from tracker import startup
    assert startup.LAUNCH_URL == "http://127.0.0.1:8501/?launched"


# --- My position sizing and "Your position" ----------------------------------------------------------------------


def test_auto_popover_has_my_position_sizing():
    page = _read(WEB / "index.html")
    pop = page[page.index('id="auto-pop"') : page.index("</header>")]
    assert "My position sizing" in pop
    for field in ('id="ms-account"', 'id="ms-max"', 'id="ms-risk"', 'id="ms-scale"'):
        assert field in pop, field
    assert 'placeholder="not set"' in pop
    app = _read(WEB / "app.js")
    assert "saveSetting({ [key]: value })" in app and "saveSetting({ scale_for_market:" in app
    assert "['ms-account', 'account_size']" in app and "['ms-max', 'max_per_stock_pct']" in app
    assert "['ms-risk', 'risk_per_trade_pct']" in app
    assert "validity.badInput ? undefined" in app, "a typo in a number field never clears the account size"


def test_your_position_styles_keep_to_the_palette():
    css = _read(WEB / "styles.css")
    block = css[css.index("/* ---------- Your position") : css.index("/* ---------- end Your position")]
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", block) is None, "tokens only"
    assert "--cyan" not in block and "--magenta" not in block
    sizing = css[css.index(".mysize {") : css.index("/* ---------- end Auto switches")]
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", sizing) is None


def test_your_position_is_drawn_by_the_plan_card():
    util = _read(WEB / "js" / "util.js")
    assert "${mineBlock(plan.mine)}" in util
    assert "esc(mine.buy_line)" in util and "esc(mine.compact)" in util and "esc(l.label)" in util
    assert "esc(ex.line)" in util and "esc(mine.hint)" in util


def test_the_page_has_its_own_icon():
    assert '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">' in _read(WEB / "index.html")
    svg = _read(WEB / "favicon.svg")
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"') and "#c4a03c" in svg
    import xml.dom.minidom
    xml.dom.minidom.parseString(svg)  # well-formed: a "--" in a comment once broke it


def test_ticker_hover_card_is_loaded_escapes_and_keeps_to_the_palette():
    assert "import './js/hovercard.js';" in _read(WEB / "app.js")
    js = _read(WEB / "js" / "hovercard.js")
    assert "esc(symbol)" in js and "esc(name)" in js and "esc(yours)" in js
    assert "/api/ticker/${encodeURIComponent(symbol)}" in js, "Your position comes from the ticker endpoint, escaped"
    css = _read(WEB / "styles.css")
    block = css[css.index("/* ---------- Hover card") : css.index("/* ---------- end Hover card")]
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", block) is None, "tokens only"


def test_trader_chart_marks_every_fill_and_explains_it():
    js = _read(WEB / "js" / "traders.js")
    assert "function tradeEvents(d)" in js and "chart.events('trader', tradeEvents(d), $('tr-tip')" in js
    assert "RANGES = [['1D', 1], ['1W', 7], ['1M', 31], ['All', 'all']]" in js and "writeList('traders.range'" in js
    charts = _read(WEB / "js" / "charts.js")
    assert "events(key, list, tipEl, onPick)" in charts and "range(days)" in charts
    assert "esc(e.symbol)" in charts and "esc(why" in charts, "the marker note escapes the trade's words"
    assert "NEAR_MARKER_SECONDS" in charts, "a hover snaps to the nearest marker"

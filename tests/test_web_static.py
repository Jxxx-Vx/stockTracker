"""Static checks on the page's own files under web/ (addendum A4, A5): nothing loads from another origin, the
vendored libraries are pinned by hash, the shell has its five tabs, and untrusted text has one way into HTML."""

import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
VENDOR = WEB / "vendor"
TABS = ["overview", "trend", "day", "news", "accounts"]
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


def test_index_has_the_five_tabs_and_views():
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
    assert parsed.keys["trend-table"] == ["ticker", "score", "price", "move", "setup"]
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

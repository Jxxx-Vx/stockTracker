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

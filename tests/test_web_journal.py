"""Static checks on the Journal tab (web/js/journal.js, its view in index.html and its styles): it sits after
Traders, reads only the journal endpoints, renders Claude's markdown only through util.md, escapes every other
string, supports compact mode and keeps to the palette."""

import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _journal() -> str:
    return _read(WEB / "js" / "journal.js")


def _css() -> str:
    css = _read(WEB / "styles.css")
    return css[css.index("/* ---------- Journal") : css.index("/* ---------- end Journal")]


def test_journal_tab_comes_after_the_existing_tabs_with_its_panels():
    page = _read(WEB / "index.html")
    assert page.index('data-tab="traders"') < page.index('data-tab="journal"')
    assert page.index('id="v-traders"') < page.index('id="v-journal"')
    for block in ('id="j-runs"', 'id="j-list"', 'id="j-pane"', 'id="j-ticker"', 'id="j-clear"', 'id="j-sub"'):
        assert block in page, block
    app = _read(WEB / "app.js")
    assert "import journal from './js/journal.js';" in app
    assert "registerTab('journal', journal);" in app
    assert "'traders', 'journal']" in app, "Journal is the last tab"


def test_journal_reads_only_its_endpoints():
    text = _journal()
    for call in ("api('/api/journal')", "api(`/api/journal/${encodeURIComponent(id)}`)",
                 "api(`/api/journal/ticker/${encodeURIComponent(symbol)}`)"):
        assert call in text, call
    assert text.count("api(") == 3, "no other endpoint"
    assert "method:" not in text, "the journal is read-only"


def test_markdown_goes_through_util_md_and_every_other_string_through_esc():
    text = _journal()
    assert "import { api, dayLabel, duration, esc, keepScroll, md, money, ptClock } from './util.js';" in text
    for field in ("e.analysis", "e.big_picture", "r.verdict", "r.entry", "r.day", "r.trend"):
        assert f"md({field}" in text, field
    # Claude's and the run's own text never reaches the HTML unescaped
    for field in ("e.headline", "e.message", "o.reason", "d.reason", "e.model_label", "mood.line"):
        assert re.search(rf"esc\({re.escape(field)}", text), field
    assert "marked.parse" not in text and "DOMPurify.sanitize" not in text, "markdown is parsed only by util.md"
    # attribute values built from the payload are escaped too
    for attr in ("data-jrun", "data-jticker", "data-sym", "title"):
        for value in re.findall(rf'{attr}="\$\{{([^}}]+)\}}"', text):
            assert value.startswith("esc("), f'{attr}="${{{value}}}"'


def test_journal_can_filter_and_follow_a_ticker():
    text = _journal()
    assert re.search(r"export default \{[^}]*\bfilter\b", text)
    assert re.search(r"export default \{[^}]*\bselect\b", text)
    assert "setFiltered('journal'" in text
    assert "searchFor('journal')" in text


def test_journal_shows_what_changed_with_a_toggle():
    text = _journal()
    assert "['changes', 'What changed']" in text
    assert 'id="j-only"' in text and "ui.changesOnly" in text
    assert "e.changes" in text and "e.change_counts" in text


def test_journal_supports_compact_mode():
    text = _journal()
    assert 'class="c-only' in text and "c-hide" in text
    css = _css()
    assert "body.compact #v-journal" in css
    assert "body.compact .j-hl" in css


def test_journal_styles_keep_to_the_palette():
    css = _css()
    assert "#v-journal" in css and ".j-run" in css
    assert re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d", css) is None, "Journal styles use tokens only"
    for colour in ("blue", "purple", "violet", "cyan", "magenta", "neon", "teal"):
        assert colour not in css.lower(), colour
    whole = _read(WEB / "styles.css")
    assert whole.index("/* ---------- Journal") < whole.index("/* ---------- end Journal")


def test_journal_scrolling_panels_have_ids():
    text = _journal()
    for tag in re.findall(r"<[a-z]+[^<>]*\bclass=\"[^\"]*\bscroll\b[^\"]*\"[^<>]*>", text):
        assert 'id="j-read"' in tag, tag

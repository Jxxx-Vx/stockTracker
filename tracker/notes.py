"""Claude's per-ticker notes in analysis.md (addendum A13).

`## Ticker notes` holds a `### SYMBOL` subsection for each ranked ticker (the trend note), and
`## Day-trade notes for today` one for each ticker in play (the day note). The page shows each part in that
ticker's detail pane, and the rest of the analysis on the Overview.
"""

import re

TICKER_NOTES_HEADING = "## Ticker notes"
DAY_NOTES_HEADING = "## Day-trade notes for today"
KEY_HEADLINES_LABEL = re.compile(r"\*\*Key headlines\b")
# A Markdown link [title](url); the url stops at the first ")" or space, so "javascript:alert(1)" is cut short.
LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
HTTP_URL = re.compile(r"https?://", re.IGNORECASE)


def _bounds(lines: list[str], heading: str) -> tuple[int, int] | None:
    """The section under `heading`: the index of its heading line and of the next level-2 heading (or the end).
    None when the heading isn't a line of its own."""
    stripped = [line.strip() for line in lines]
    if heading not in stripped:
        return None
    start = stripped.index(heading)
    end = next((i for i in range(start + 1, len(lines)) if stripped[i].startswith("## ")), len(lines))
    return start, end


def _section(lines: list[str], heading: str) -> list[str] | None:
    """The lines under `heading`, without the heading itself; None when it isn't there."""
    bounds = _bounds(lines, heading)
    return None if bounds is None else lines[bounds[0] + 1 : bounds[1]]


def _subsections(lines: list[str] | None) -> dict[str, str]:
    """Each `### SYMBOL` subsection's body, stripped, by symbol: the first word of its heading."""
    found: dict[str, list[str]] = {}
    body = None
    for line in lines or []:
        if line.strip().startswith("### "):
            words = line.strip()[4:].split()
            body = found.setdefault(words[0], []) if words else None
        elif body is not None:
            body.append(line)
    return {symbol: "\n".join(body).strip() for symbol, body in found.items()}


def _key_headlines(trend: str | None) -> list[dict]:
    """The http(s) links after the **Key headlines** label of a trend note."""
    label = KEY_HEADLINES_LABEL.search(trend or "")
    if label is None:
        return []
    return [
        {"title": title.strip(), "url": url}
        for title, url in LINK.findall(trend[label.end():])
        if HTTP_URL.match(url)
    ]


def ticker_notes(analysis_text: str) -> dict[str, dict]:
    """{symbol: {"trend": markdown | None, "day": markdown | None, "key": [{"title", "url"}]}} for every ticker
    with a subsection in either section."""
    lines = analysis_text.splitlines()
    trend = _subsections(_section(lines, TICKER_NOTES_HEADING))
    day = _subsections(_section(lines, DAY_NOTES_HEADING))
    return {
        symbol: {"trend": trend.get(symbol), "day": day.get(symbol), "key": _key_headlines(trend.get(symbol))}
        for symbol in [*trend, *(s for s in day if s not in trend)]
    }


def without_ticker_notes(analysis_text: str) -> str:
    """The analysis with the whole `## Ticker notes` section taken out."""
    lines = analysis_text.splitlines(keepends=True)
    bounds = _bounds(lines, TICKER_NOTES_HEADING)
    if bounds is None:
        return analysis_text
    return "".join(lines[: bounds[0]] + lines[bounds[1] :])

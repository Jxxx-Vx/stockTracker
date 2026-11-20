"""Claude's per-ticker notes in analysis.md (addendum A13): the trend and day parts, and the key headlines."""

from tracker.notes import ticker_notes, without_ticker_notes

TEXT = (
    """## Day-trade notes for today\n\nIntro.\n\n### AGQ\nSilver is falling.\n\n## Risks and what I'm watching\n\nx\n\n"""
    """## Ticker notes\n\n### AAPL\n**Case for** strong.\n**Key headlines**\n- [Apple hits record](https://example.com/a)\n"""
    """- [Bad](javascript:alert(1))\n\n### GE\n**Verdict** wait.\n"""
)


def test_ticker_notes_splits_trend_and_day():
    n = ticker_notes(TEXT)
    assert n["AAPL"]["trend"].startswith("**Case for** strong.") and n["AAPL"]["day"] is None
    assert n["AGQ"]["day"] == "Silver is falling." and n["AGQ"]["trend"] is None and "GE" in n
    assert n["GE"] == {"trend": "**Verdict** wait.", "day": None, "key": []}
    assert set(n) == {"AAPL", "AGQ", "GE"}


def test_key_headlines_are_http_links_only():
    assert ticker_notes(TEXT)["AAPL"]["key"] == [{"title": "Apple hits record", "url": "https://example.com/a"}]


def test_links_before_the_key_headlines_label_are_not_key():
    text = (
        "## Ticker notes\n\n### AAPL\n**Case for** [a source](https://example.com/src).\n"
        "**Key headlines**\n- [One](http://example.com/1)\n- [Two](https://example.com/2)\n"
    )
    assert ticker_notes(text)["AAPL"]["key"] == [
        {"title": "One", "url": "http://example.com/1"},
        {"title": "Two", "url": "https://example.com/2"},
    ]


def test_a_ticker_in_both_sections_has_both_notes():
    text = "## Day-trade notes for today\n\n### UPCO\nGapping up.\n\n## Ticker notes\n\n### UPCO\n**Verdict** hold.\n"
    assert ticker_notes(text)["UPCO"] == {"trend": "**Verdict** hold.", "day": "Gapping up.", "key": []}


def test_missing_sections_give_no_notes():
    assert ticker_notes("## Big picture\n\nhello") == {}


def test_without_ticker_notes():
    result = without_ticker_notes(TEXT)
    assert "## Ticker notes" not in result and "### AAPL" not in result and "### GE" not in result
    assert result.rstrip().endswith("## Risks and what I'm watching\n\nx")
    assert "### AGQ" in result


def test_without_ticker_notes_keeps_the_sections_after_it():
    text = "## Big picture\n\nA.\n\n## Ticker notes\n\n### AAPL\nB.\n\n## Risks and what I'm watching\n\nC.\n"
    assert without_ticker_notes(text) == "## Big picture\n\nA.\n\n## Risks and what I'm watching\n\nC.\n"
    assert without_ticker_notes("## Big picture\n\nA.\n") == "## Big picture\n\nA.\n"

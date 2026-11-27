"""Adding and removing watchlist tickers by editing the text of watchlist.toml (addendum A12)."""

import math

import pandas as pd
import pytest

from tracker import watchlist_edit
from tracker.config import ConfigError, load_settings
from tracker.watchlist_edit import WatchlistError, add_ticker, remove_ticker, yahoo_lookup

SYMBOL_HELP = "^Enter a ticker symbol, such as MU$"


def ok(symbol):
    return 60, "Xyz Corp"


def none(symbol):
    return 0, ""


def symbols(path):
    return [t.symbol for t in load_settings(path).tickers]


@pytest.fixture
def path(home):
    return home / "watchlist.toml"


def test_add_appends_a_block_and_loads(path):
    before = path.read_text(encoding="utf-8")
    ticker = add_ticker(path, "XYZ", "stock", lookup=ok)
    added = load_settings(path).by_symbol("XYZ")
    assert added == ticker
    assert (added.name, added.news_query, added.aliases) == ("Xyz Corp", "Xyz Corp", ("Xyz Corp",))
    assert (added.kind, added.tracks) == ("stock", "")
    assert symbols(path) == ["UPCO", "DOWNCO", "NEWCO", "LEVX", "XYZ"]
    assert path.read_text(encoding="utf-8") == before + (
        '\n[[ticker]]\nsymbol = "XYZ"\nname = "Xyz Corp"\nkind = "stock"\nnews_query = "Xyz Corp"\n'
        'aliases = ["Xyz Corp"]\n'
    )
    # Without a short name from Yahoo, the symbol stands in for it.
    assert add_ticker(path, "ABC", "etf", lookup=lambda s: (60, "")).name == "ABC"


def test_add_normalises_and_rejects_duplicates(path):
    assert add_ticker(path, " xyz ", "stock", lookup=ok).symbol == "XYZ"
    for symbol, listed in (("upco", "UPCO"), ("XYZ", "XYZ")):
        with pytest.raises(WatchlistError, match=f"^{listed} is already on the watchlist$"):
            add_ticker(path, symbol, "stock", lookup=ok)


def test_add_rejects_bad_symbols(path):
    before = path.read_bytes()
    looked_up = []
    for bad in ("", "AB CD", 'X"Y', "TOOLONGSYMBOL", "../x", "1ABC", "A\nB"):
        with pytest.raises(WatchlistError, match=SYMBOL_HELP):
            add_ticker(path, bad, "stock", lookup=lambda s: looked_up.append(s) or ok(s))
    assert path.read_bytes() == before
    assert looked_up == []  # Yahoo is never asked about a symbol that can't be one


def test_add_rejects_an_unknown_kind(path):
    with pytest.raises(WatchlistError, match="^Kind must be stock, etf or leveraged$"):
        add_ticker(path, "XYZ", "bond", lookup=ok)


def test_add_needs_yahoo_data(path):
    before = path.read_bytes()

    def broken(symbol):
        raise OSError("network down")

    for lookup in (none, lambda s: (13, "X"), broken):
        with pytest.raises(WatchlistError, match="^Yahoo has no data for XYZ$"):
            add_ticker(path, "XYZ", "stock", lookup=lookup)
    assert path.read_bytes() == before
    assert add_ticker(path, "XYZ", "stock", lookup=lambda s: (14, "X")).symbol == "XYZ"  # 14 bars are enough


def test_leveraged_needs_tracks(path):
    for tracks in ("", "   "):
        with pytest.raises(WatchlistError, match="^Say what the fund tracks, such as 2× silver$"):
            add_ticker(path, "XYZ", "leveraged", tracks, lookup=ok)
    add_ticker(path, "XYZ", "leveraged", " 3× gold ", lookup=ok)
    added = load_settings(path).by_symbol("XYZ")
    assert (added.kind, added.tracks) == ("leveraged", "3× gold")


def test_add_escapes_the_yahoo_name(path):
    for symbol, name in (("XYZ", 'Bad "Name"\nInc'), ("ABC", "Back\\slash\tand\x7fdelete")):
        add_ticker(path, symbol, "stock", lookup=lambda s: (60, name))
        added = load_settings(path).by_symbol(symbol)
        assert (added.name, added.news_query, added.aliases) == (name, name, (name,))


def test_edit_keeps_comments_and_research_block(path):
    text = path.read_text(encoding="utf-8")
    text = "# my list\n" + text.replace('[[ticker]]\nsymbol = "DOWNCO"', '# keep me\n[[ticker]]\nsymbol = "DOWNCO"')
    path.write_text(text, encoding="utf-8")
    add_ticker(path, "XYZ", "stock", lookup=ok)
    remove_ticker(path, "UPCO")
    after = path.read_text(encoding="utf-8")
    assert after.startswith(
        '# my list\n[research]\nmodel = "test-model"\ntimeout_minutes = 5\n\n# keep me\n[[ticker]]\nsymbol = "DOWNCO"\n'
    )
    assert after.endswith('tracks = "2× silver"\n\n[[ticker]]\nsymbol = "XYZ"\nname = "Xyz Corp"\n'
                          'kind = "stock"\nnews_query = "Xyz Corp"\naliases = ["Xyz Corp"]\n')
    assert "UPCO" not in after
    settings = load_settings(path)
    assert [t.symbol for t in settings.tickers] == ["DOWNCO", "NEWCO", "LEVX", "XYZ"]
    assert (settings.research_model, settings.research_timeout_minutes) == ("test-model", 5)


def test_remove_last_and_middle_blocks(path):
    remove_ticker(path, "LEVX")
    assert symbols(path) == ["UPCO", "DOWNCO", "NEWCO"]
    remove_ticker(path, "DOWNCO")
    assert symbols(path) == ["UPCO", "NEWCO"]
    assert path.read_text(encoding="utf-8") == (
        '[research]\nmodel = "test-model"\ntimeout_minutes = 5\n\n'
        '[[ticker]]\nsymbol = "UPCO"\nname = "Upco Industries"\nkind = "stock"\naliases = ["Upco"]\n\n'
        '[[ticker]]\nsymbol = "NEWCO"\nname = "Newco Systems"\nkind = "stock"\n'
    )


def test_remove_keeps_trailing_comments(path):
    path.write_text(path.read_text(encoding="utf-8") + '\n# [[ticker]]\n# symbol = "MU"\n', encoding="utf-8")
    remove_ticker(path, "LEVX")
    assert path.read_text(encoding="utf-8").endswith('kind = "stock"\n\n# [[ticker]]\n# symbol = "MU"\n')
    assert symbols(path) == ["UPCO", "DOWNCO", "NEWCO"]


def test_remove_unknown_symbol(path):
    before = path.read_bytes()
    with pytest.raises(KeyError):
        remove_ticker(path, "ZZZZ")
    assert path.read_bytes() == before


def test_remove_needs_a_ticker_block(path):
    path.write_text(
        'ticker = [{symbol = "UPCO", name = "Upco", kind = "stock"}]\n[research]\nmodel = "m"\ntimeout_minutes = 5\n',
        encoding="utf-8",
    )
    before = path.read_bytes()
    with pytest.raises(WatchlistError, match="UPCO"):
        remove_ticker(path, "UPCO")
    assert path.read_bytes() == before


def test_bad_result_leaves_the_file_unchanged(path, monkeypatch):
    real = watchlist_edit.load_settings

    def only_the_watchlist_loads(checked=None):
        if checked != path:  # the edited copy, checked before anything is written
            raise ConfigError("broken by the test")
        return real(checked)

    monkeypatch.setattr(watchlist_edit, "load_settings", only_the_watchlist_loads)
    before = path.read_bytes()
    with pytest.raises(WatchlistError, match="broken by the test"):
        add_ticker(path, "XYZ", "stock", lookup=ok)
    with pytest.raises(WatchlistError, match="broken by the test"):
        remove_ticker(path, "UPCO")
    assert path.read_bytes() == before


def test_a_broken_watchlist_is_not_edited(path):
    path.write_text("not toml [", encoding="utf-8")
    with pytest.raises(WatchlistError, match="^Fix watchlist.toml first"):
        add_ticker(path, "XYZ", "stock", lookup=ok)
    with pytest.raises(WatchlistError, match="^Fix watchlist.toml first"):
        remove_ticker(path, "UPCO")
    assert path.read_text(encoding="utf-8") == "not toml ["


def test_yahoo_lookup_counts_bars_and_reads_the_short_name(monkeypatch):
    asked = []

    class FakeTicker:
        def __init__(self, symbol):
            self.symbol = symbol
            self.history_metadata = {}

        def history(self, **kwargs):
            asked.append((self.symbol, kwargs["period"], kwargs["interval"]))
            self.history_metadata = {"shortName": "Micron Technology, Inc.", "instrumentType": "EQUITY"}
            return pd.DataFrame({"Close": [1.0, math.nan, 3.0]})

    monkeypatch.setattr(watchlist_edit.yf, "Ticker", FakeTicker)
    assert yahoo_lookup("MU") == (2, "Micron Technology, Inc.", "", "EQUITY")
    assert asked == [("MU", "3mo", "1d")]



@pytest.mark.parametrize(("long_name", "tracks"), [
    ("Direxion Daily Semiconductor Bull 3X Shares", "3× Semiconductor"),
    ("Direxion Daily Semiconductor Bear 3X Shares", "3× inverse Semiconductor"),
    ("ProShares UltraPro Short QQQ", "3× inverse QQQ"),
    ("ProShares Ultra Silver", "2× Silver"),
    ("GraniteShares 2x Long NVDA Daily ETF", "2× NVDA"),
])
def test_a_leveraged_fund_is_added_as_leveraged_with_its_tracks_and_full_name(path, long_name, tracks):
    ticker = add_ticker(path, "LEVZ", "stock", lookup=lambda s: (60, long_name[:31], long_name, "ETF"))
    assert (ticker.kind, ticker.tracks, ticker.name) == ("leveraged", tracks, long_name)


def test_plain_funds_and_stocks_are_not_taken_for_leveraged():
    from tracker.watchlist_edit import leverage_of
    for name in ("SPDR Gold Shares", "Invesco QQQ Trust", "iShares Silver Trust", "Apple Inc."):
        assert leverage_of(name) is None, name


def test_an_etf_chosen_as_a_stock_is_added_as_an_etf(path):
    assert add_ticker(path, "ETFZ", "stock", lookup=lambda s: (60, "SPDR Gold Shares", "SPDR Gold Shares", "ETF")).kind == "etf"

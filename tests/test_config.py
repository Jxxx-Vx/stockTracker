import pytest

from tracker.config import ROOT, ConfigError, load_settings, paths

HEADER = '[research]\nmodel="m"\ntimeout_minutes=5\n'


def write(tmp_path, body):
    p = tmp_path / "w.toml"
    p.write_text(HEADER + body, encoding="utf-8")
    return p


def test_loads_project_watchlist():
    s = load_settings(ROOT / "watchlist.toml")
    assert len(s.tickers) == 21
    assert s.research_model == "claude-opus-5-5"
    assert s.research_timeout_minutes == 20
    assert {t.symbol for t in s.tickers if t.kind == "leveraged"} == {"SQQQ", "AGQ", "UGL"}
    assert s.by_symbol("SQQQ").tracks == "3× inverse Nasdaq-100"
    assert not any(t.symbol in {"BTC", "ETH", "BTC-USD", "ETH-USD"} for t in s.tickers)


def test_defaults_news_query_and_aliases_to_name(tmp_path):
    p = write(tmp_path, '[[ticker]]\nsymbol="X"\nname="Xco"\nkind="stock"\n')
    t = load_settings(p).tickers[0]
    assert t.news_query == "Xco" and t.aliases == ("Xco",)


def test_bad_kind_names_the_symbol(tmp_path):
    p = write(tmp_path, '[[ticker]]\nsymbol="X"\nname="Xco"\nkind="crypto"\n')
    with pytest.raises(ConfigError) as err:
        load_settings(p)
    assert "X" in str(err.value) and "kind" in str(err.value)


def test_duplicate_symbol_rejected(tmp_path):
    ticker = '[[ticker]]\nsymbol="X"\nname="Xco"\nkind="stock"\n'
    p = write(tmp_path, ticker + ticker)
    with pytest.raises(ConfigError) as err:
        load_settings(p)
    assert "duplicate" in str(err.value)


def test_paths_respect_stocktracker_home(home):
    assert paths().watchlist == home / "watchlist.toml"
    assert (home / "data").is_dir()

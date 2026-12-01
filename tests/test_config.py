from datetime import date, time

import pytest

from tracker import config
from tracker.config import ROOT, ConfigError, load_settings, paths

HEADER = '[research]\nmodel="m"\ntimeout_minutes=5\n'


def write(tmp_path, body):
    p = tmp_path / "w.toml"
    p.write_text(HEADER + body, encoding="utf-8")
    return p


def test_loads_project_watchlist():
    s = load_settings(ROOT / "watchlist.toml")
    assert len(s.tickers) >= 21  # the watchlist is user-editable from the page
    assert s.research_model == "claude-opus-5-5"
    assert s.research_timeout_minutes == 30
    assert {"SQQQ", "AGQ", "UGL"} <= {t.symbol for t in s.tickers if t.kind == "leveraged"}  # plus any added from the page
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


def test_string_alias_is_one_alias(tmp_path):
    p = write(tmp_path, '[[ticker]]\nsymbol="AAPL"\nname="Apple Inc"\nkind="stock"\naliases="Apple"\n')
    assert load_settings(p).tickers[0].aliases == ("Apple",)


@pytest.mark.parametrize("aliases", ["5", '["Apple", 5]', '{a = "Apple"}'])
def test_aliases_must_be_text(tmp_path, aliases):
    p = write(tmp_path, f'[[ticker]]\nsymbol="AAPL"\nname="Apple"\nkind="stock"\naliases={aliases}\n')
    with pytest.raises(ConfigError, match="AAPL: aliases must be a list of strings"):
        load_settings(p)


def test_single_bracket_ticker_table_is_a_config_error(tmp_path):
    p = write(tmp_path, '[ticker]\nsymbol="X"\nname="Xco"\nkind="stock"\n')
    with pytest.raises(ConfigError, match=r"\[\[ticker\]\]"):
        load_settings(p)


def test_leveraged_needs_tracks(tmp_path):
    p = write(tmp_path, '[[ticker]]\nsymbol="LEVX"\nname="Lev X"\nkind="leveraged"\n')
    with pytest.raises(ConfigError, match="LEVX: tracks is required for leveraged funds"):
        load_settings(p)


def test_account_constants():
    assert (config.ACCOUNT_START_CASH, config.ACCOUNT_RISK_FRACTION, config.ACCOUNT_POSITION_CAP, config.SLIPPAGE) == (
        100_000.0,
        0.15,
        1.00,
        0.0005,
    )
    assert (config.MAX_OPEN_POSITIONS, config.MAX_DAY_POSITIONS) == (10, 3)
    assert (config.MOOD_VIX_CALM_BELOW, config.MOOD_VIX_FEAR_FROM) == (20.0, 25.0)
    assert config.RESEARCH_DEFAULT_TIMEOUT_MINUTES + config.RESEARCH_LOCK_STALE_EXTRA_MINUTES == 40


def test_early_closes_are_trading_days_with_a_1pm_et_close():
    assert config.NYSE_EARLY_CLOSES == {date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26)}
    assert config.NYSE_EARLY_CLOSES.isdisjoint(config.NYSE_HOLIDAYS)
    assert all(d.weekday() < 5 for d in config.NYSE_EARLY_CLOSES)
    assert config.EARLY_CLOSE_ET == time(13, 0)

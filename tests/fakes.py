"""Offline stand-ins for Yahoo and the news feeds, shaped like the real thing."""

from collections.abc import Collection
from datetime import date, datetime, time, timedelta, timezone
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd

from tracker.config import Ticker, paths
from tracker.fetch import refresh
from tracker.market import ET, PT
from tracker.news import Headline

FIELDS = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]
DAILY_BARS = 300
DAILY_VOLUME = 1_000_000
DAILY_SPREAD = 0.02
INTRADAY_SESSIONS = 10
BAR_VOLUME = 5_000
FAKE_NOW = datetime(2026, 11, 19, 5, 45, tzinfo=PT)
FAKE_EARNINGS = {"UPCO": [date(2026, 11, 24)], "DOWNCO": [date(2027, 1, 28)], "NEWCO": [date(2027, 2, 4)]}


def _daily_closes(symbol: str, days: pd.DatetimeIndex) -> pd.Series | None:
    """The symbol's daily closes on `days`; None for a symbol Yahoo does not know."""
    count = len(days)
    if symbol in ("UPCO", "LEVX"):
        closes = 50 * 1.003 ** np.arange(count)
    elif symbol == "DOWNCO":
        closes = np.full(count, 100.0)
        closes[-21:] = np.linspace(100, 75, 22)[1:]
    elif symbol == "DIPCO":  # UPCO's rise, then 15 closes falling 2.5% each and a last close 1% up
        closes = 50 * 1.003 ** np.arange(count)
        closes[-16:-1] = closes[-17] * 0.975 ** np.arange(1, 16)
        closes[-1] = closes[-2] * 1.01
    elif symbol == "NEWCO":
        closes = np.full(count, np.nan)
        closes[-30:] = 80.0
    elif symbol in ("SPY", "QQQ"):
        closes = 100 * 1.001 ** np.arange(count)
    elif symbol == "^VIX":
        closes = np.full(count, 15.0)
    else:
        return None
    return pd.Series(closes, index=days)


def _bars(close: pd.Series, volume: float) -> pd.DataFrame:
    """Yahoo-style bars around a close series; days without a close have no volume either."""
    return pd.DataFrame(
        {
            "Open": close,
            "High": close * (1 + DAILY_SPREAD / 2),
            "Low": close * (1 - DAILY_SPREAD / 2),
            "Close": close,
            "Adj Close": close,
            "Volume": close.notna().astype(float).replace(0.0, np.nan) * volume,
        }
    )[FIELDS]


def _session_bars(day: date, until: time | None = None) -> pd.DatetimeIndex:
    """5-minute bar times from 04:00 to 20:00 ET on one day, cut off before `until` if given."""
    bars = pd.date_range(
        datetime.combine(day, time(4)), datetime.combine(day, time(20)), freq="5min", inclusive="left", tz=ET
    )
    return bars if until is None else bars[bars.time < until]


def _intraday(symbol: str, closes: pd.Series, today: date) -> pd.DataFrame:
    recent = closes.iloc[-INTRADAY_SESSIONS:]
    frames = [_bars(pd.Series(close, index=_session_bars(day.date())), BAR_VOLUME) for day, close in recent.items()]
    surging = symbol == "LEVX"
    today_close = recent.iloc[-1] * (1.04 if surging else 1.0)
    today_bars = _session_bars(today, until=time(8, 45))
    frames.append(_bars(pd.Series(today_close, index=today_bars), BAR_VOLUME * (3 if surging else 1)))
    return pd.concat(frames)


def fake_download(
    symbols: list[str], period: str, interval: str, prepost: bool, *, today: date, omit: Collection[str] = ()
) -> pd.DataFrame:
    """Prices in yfinance's `group_by="ticker"` layout: MultiIndex columns (symbol, field); none for `omit`."""
    days = pd.bdate_range(end=today - timedelta(days=1), periods=DAILY_BARS)
    frames = {}
    for symbol in symbols:
        closes = None if symbol in omit else _daily_closes(symbol, days)
        if closes is None:
            continue
        frames[symbol] = _bars(closes, DAILY_VOLUME) if interval == "1d" else _intraday(symbol, closes, today)
    return pd.concat(frames, axis=1) if frames else pd.DataFrame()


def fake_headlines(t: Ticker, now: datetime = FAKE_NOW) -> list[Headline]:
    """Two headlines naming the ticker, published one and two hours before `now`."""
    name = t.aliases[0]
    published = now.astimezone(timezone.utc)
    return [
        Headline(
            f"{name} shares gain after upbeat forecast",
            "Example Wire",
            f"https://example.com/{t.symbol}/1",
            published - timedelta(hours=1),
            0.5,
        ),
        Headline(
            f"Analysts weigh in on {name}",
            "Example Daily",
            f"https://example.com/{t.symbol}/2",
            published - timedelta(hours=2),
            0.0,
        ),
    ]


def fake_earnings(symbol: str) -> list[date]:
    return list(FAKE_EARNINGS.get(symbol, []))


DIPCO_TOML = """
[[ticker]]
symbol = "DIPCO"
name = "Dipco Devices"
kind = "stock"
aliases = ["Dipco"]
"""


def add_dipco(home: Path) -> None:
    """Append DIPCO, a stock that qualifies as a dip buy at FAKE_NOW, to the home's watchlist."""
    with open(home / "watchlist.toml", "a", encoding="utf-8") as f:
        f.write(DIPCO_TOML)


def make_home_snapshot(home: Path, now: datetime) -> bool:
    """Write a snapshot from the fakes into `home`, which STOCKTRACKER_HOME must point at (the `home` fixture)."""
    assert paths().home == home, "STOCKTRACKER_HOME must point at the home being filled"
    return refresh(
        now=now,
        download=partial(fake_download, today=now.astimezone(ET).date()),
        headlines_for=partial(fake_headlines, now=now),
        earnings_for=fake_earnings,
    )

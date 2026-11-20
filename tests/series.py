"""Synthetic price data for scoring tests."""

from datetime import date, datetime, time

import pandas as pd

from tracker.market import ET


def daily_frame(closes: list[float], start="2025-01-02", volume=1_000_000, spread=0.02) -> pd.DataFrame:
    """A daily frame on business days whose high-low range is `spread` of each close."""
    close = pd.Series(closes, index=pd.bdate_range(start, periods=len(closes)), dtype=float)
    return pd.DataFrame(
        {
            "open": close,
            "high": close * (1 + spread / 2),
            "low": close * (1 - spread / 2),
            "close": close,
            "adj_close": close,
            "volume": volume,
        }
    )


def intraday_frame(
    days: list[date],
    volume_per_bar: float | dict[date, float],
    close=100.0,
    until: dict[date, time] | None = None,
) -> pd.DataFrame:
    """Flat 5-minute OHLC bars from 04:00 to 20:00 ET (192 a day); `until` cuts a day off before that time."""
    until = until or {}
    frames = []
    for day in days:
        bars = pd.date_range(
            datetime.combine(day, time(4)), datetime.combine(day, time(20)), freq="5min", inclusive="left", tz=ET
        )
        if day in until:
            bars = bars[bars.time < until[day]]
        volume = volume_per_bar[day] if isinstance(volume_per_bar, dict) else volume_per_bar
        prices = dict.fromkeys(["open", "high", "low", "close"], float(close))
        frames.append(pd.DataFrame(prices | {"volume": float(volume)}, index=bars))
    return pd.concat(frames)


def session_frame(day: date, closes: list[float], *, start=time(9, 30), volume=1000.0, spread=0.10) -> pd.DataFrame:
    """5-minute OHLC bars from `start` ET, one per close, with high and low `spread / 2` either side of the close."""
    bars = pd.date_range(datetime.combine(day, start), periods=len(closes), freq="5min", tz=ET)
    close = pd.Series(closes, index=bars, dtype=float)
    return pd.DataFrame(
        {"open": close, "high": close + spread / 2, "low": close - spread / 2, "close": close, "volume": float(volume)}
    )

"""Synthetic price data for scoring tests."""

import pandas as pd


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

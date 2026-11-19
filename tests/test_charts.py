from datetime import date, datetime

import pandas as pd

from tests.series import daily_frame, intraday_frame
from tracker.charts import day_chart, trend_chart
from tracker.market import ET

SESSION = date(2026, 11, 19)


def _rows(chart) -> list[dict]:
    spec = chart.to_dict()
    data = spec["data"] if "data" in spec else spec["layer"][0]["data"]  # shared data moves to the top level
    return spec["datasets"][data["name"]]


def test_trend_chart_six_months():
    chart = trend_chart(daily_frame([100.0 + i for i in range(300)]))
    spec = chart.to_dict()
    assert len(_rows(chart)) == 126
    assert [layer["mark"]["type"] for layer in spec["layer"]] == ["line", "line", "line"]


def test_trend_chart_averages_use_the_full_history():
    rows = _rows(trend_chart(daily_frame([100.0 + i for i in range(300)])))
    # The first charted bar is bar 174 (close 274): its averages reach back before the charted window.
    assert rows[0]["close"] == 274.0
    assert rows[0]["ma50"] == 274.0 - 24.5
    assert rows[0]["ma200"] is None  # only 175 bars of history at that point
    assert rows[-1]["ma200"] == 399.0 - 99.5


def test_trend_chart_tooltip_lists_date_close_and_both_averages():
    spec = trend_chart(daily_frame([100.0] * 300)).to_dict()
    assert [t["title"] for t in spec["layer"][0]["encoding"]["tooltip"]] == ["Date", "Close", "50-day", "200-day"]


def test_trend_chart_without_prices_is_none():
    assert trend_chart(daily_frame([])) is None


def test_day_chart_has_prev_close_rule():
    chart = day_chart(intraday_frame([SESSION], 5_000), SESSION, prev_close=98.5)
    spec = chart.to_dict()
    assert len(spec["layer"]) == 2
    rule = spec["layer"][1]
    assert rule["mark"]["type"] == "rule"
    assert rule["encoding"]["y"]["datum"] == 98.5


def test_day_chart_shows_only_the_session_in_pt():
    frame = intraday_frame([date(2026, 11, 18), SESSION], 5_000)
    chart = day_chart(frame, SESSION, prev_close=None)
    assert len(chart.to_dict()["layer"]) == 1
    rows = _rows(chart)
    assert len(rows) == 192
    assert rows[0]["time"] == "2026-11-19T01:00:00"  # 04:00 ET is 1:00 AM PT, as wall-clock time


def test_day_chart_accepts_an_off_grid_live_bar():
    frame = intraday_frame([SESSION], 5_000)
    live = pd.DataFrame(
        {"close": 101.0, "volume": 0.0}, index=pd.DatetimeIndex([datetime(2026, 11, 19, 16, 20, 4, tzinfo=ET)])
    )
    frame = pd.concat([frame[frame.index < live.index[0]], live])
    rows = _rows(day_chart(frame, SESSION, prev_close=100.0))
    assert rows[-1] == {"time": "2026-11-19T13:20:04", "close": 101.0}


def test_day_chart_without_session_bars_is_none():
    assert day_chart(intraday_frame([date(2026, 11, 18)], 5_000), SESSION, prev_close=100.0) is None

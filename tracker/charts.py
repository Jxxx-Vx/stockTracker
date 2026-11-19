"""The two Altair charts: six months of closes with their averages, and one session's 5-minute bars."""

from datetime import date

import altair as alt
import pandas as pd

from tracker.market import PT

BARS_PER_MONTH = 21
CHART_HEIGHT = 220
# One fixed colour per line, in this order, so a line means the same thing on every chart.
TREND_LINES = {"Close": ("close", "#2a78d6"), "50-day": ("ma50", "#eb6834"), "200-day": ("ma200", "#1baf7a")}
PREV_CLOSE_COLOR = "#898781"
PRICE_FORMAT = "$,.2f"
# Invisible points along a line: hovering a bare line only ever reports its first bar.
HOVER_POINTS = alt.OverlayMarkDef(opacity=0, size=80)


def trend_chart(daily: pd.DataFrame, months: int = 6) -> alt.LayerChart | None:
    """Close, 50-day and 200-day lines for the last `months`; None when there are no closes to draw.

    The averages are computed on the full history, so they are complete across the charted window.
    """
    close = daily["close"].dropna()
    if close.empty:
        return None
    data = (
        pd.DataFrame({"close": close, "ma50": close.rolling(50).mean(), "ma200": close.rolling(200).mean()})
        .iloc[-months * BARS_PER_MONTH :]
        .rename_axis("date")
        .reset_index()
    )
    tooltip = [alt.Tooltip("date:T", title="Date", format="%a %b %-d, %Y")] + [
        alt.Tooltip(f"{field}:Q", title=label, format=PRICE_FORMAT) for label, (field, _) in TREND_LINES.items()
    ]
    colors = alt.Scale(domain=list(TREND_LINES), range=[color for _, color in TREND_LINES.values()])
    base = alt.Chart(data).encode(x=alt.X("date:T", title=None), tooltip=tooltip)
    lines = [
        base.transform_calculate(line=f"'{label}'")  # names the line, which is what puts it in the legend
        .mark_line(strokeWidth=2, point=HOVER_POINTS if field == "close" else False)
        .encode(
            y=alt.Y(f"{field}:Q", title=None, scale=alt.Scale(zero=False), axis=alt.Axis(format="$,.0f")),
            color=alt.Color("line:N", scale=colors, legend=alt.Legend(title=None, orient="top")),
        )
        for label, (field, _) in TREND_LINES.items()
    ]
    return alt.layer(*lines).properties(height=CHART_HEIGHT)


def day_chart(intraday: pd.DataFrame, session_date: date, prev_close: float | None) -> alt.LayerChart | None:
    """The session's bars against PT clock time, with a dashed rule at the previous close if it is known.

    None when the session has no bars. Bar times need not sit on the 5-minute grid.
    """
    close = intraday["close"].dropna()
    close = close[close.index.date == session_date]
    if close.empty:
        return None
    # PT wall-clock time without a zone: the browser then shows it as written, whatever zone it is in.
    data = pd.DataFrame({"time": close.index.tz_convert(PT).tz_localize(None), "close": close.to_numpy()})
    price = (
        alt.Chart(data)
        .mark_line(strokeWidth=2, color=TREND_LINES["Close"][1], point=HOVER_POINTS)
        .encode(
            x=alt.X("time:T", title=None, axis=alt.Axis(format="%-I:%M %p")),
            y=alt.Y("close:Q", title=None, scale=alt.Scale(zero=False), axis=alt.Axis(format=PRICE_FORMAT)),
            tooltip=[
                alt.Tooltip("time:T", title="Time (PT)", format="%-I:%M %p"),
                alt.Tooltip("close:Q", title="Price", format=PRICE_FORMAT),
            ],
        )
    )
    layers = [price]
    if prev_close is not None:
        # The rule carries its own one-row data: Streamlit draws nothing for a layer that has none.
        layers.append(
            alt.Chart(pd.DataFrame({"prev_close": [prev_close]}))
            .mark_rule(strokeDash=[4, 4], color=PREV_CLOSE_COLOR)
            .encode(y=alt.datum(prev_close), tooltip=alt.value(f"Previous close ${prev_close:,.2f}"))
        )
    return alt.layer(*layers).properties(height=CHART_HEIGHT)

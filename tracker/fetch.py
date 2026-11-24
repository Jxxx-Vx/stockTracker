"""The one data path: download prices, news and earnings, score them, save the snapshot.

Both the scheduled morning job (`python -m tracker.fetch`) and the app's refresh call `refresh`.
"""

import argparse
import logging
import math
import sys
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yfinance as yf

from tracker.config import (
    BENCHMARKS,
    BREADTH_SYMBOLS,
    DAILY_HISTORY,
    DISCOUNT_PICKS,
    SHORT_PICKS,
    MARKET_BENCHMARK,
    SENTIMENT_WINDOW_HOURS,
    SLOW_REFRESH_SECONDS,
    Settings,
    Ticker,
    load_settings,
    paths,
)
from tracker import fundamentals as fundamentals_source
from tracker.bestbuys import best_picks, month_return, score_best
from tracker.dips import DIP_TAG, dip_picks, score_dips
from tracker.market import (
    ET,
    PT,
    REGULAR_OPEN,
    is_trading_day,
    latest_session_date,
    previous_close_time,
    previous_trading_day,
    session_at,
)
from tracker.mood import benchmark_avg_return, market_mood
from tracker.news import Headline, fetch_headlines, names_ticker
from tracker.plans import (
    Plan,
    actionable_picks,
    choose_plan,
    day_badge,
    day_plan,
    dip_plan,
    discount_plan,
    discount_quality,
    regular_bars,
    trend_plan,
    trend_short_plan,
)
from tracker.regime import volatility_map
from tracker.scoring import TrendResult, day_move, day_picks, score_day, score_trend, trend_picks
from tracker.setups import on_deck
from tracker.snapshot import Loaded, load_snapshot, save_snapshot, write_fetch_status

log = logging.getLogger("tracker.fetch")  # not __name__, which is "__main__" under `python -m`

Downloader = Callable[[list[str], str, str, bool], pd.DataFrame]  # (symbols, period, interval, prepost)

DAILY_COLUMNS = ["open", "high", "low", "close", "adj_close", "volume"]
INTRADAY_COLUMNS = ["open", "high", "low", "close", "volume"]
LOG_FILE = "fetch.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOGGED_PACKAGES = ("tracker", "yfinance")
_file_logging_active = False


class FetchError(Exception):
    """Yahoo gave no usable prices, so there is nothing to build a snapshot from."""


# --- Yahoo ---------------------------------------------------------------------


def yf_download(symbols: list[str], period: str, interval: str, prepost: bool) -> pd.DataFrame:
    return yf.download(
        symbols,
        period=period,
        interval=interval,
        prepost=prepost,
        auto_adjust=False,
        group_by="ticker",
        progress=False,
        threads=True,
    )


def yf_earnings(symbol: str) -> list[date]:
    """The earnings dates on Yahoo's calendar for a stock; empty when there are none or the lookup fails."""
    try:
        dates = yf.Ticker(symbol).calendar["Earnings Date"]
        return [d.date() if isinstance(d, datetime) else d for d in dates]
    except Exception:
        log.warning("%s: earnings lookup failed", symbol, exc_info=True)
        return []


def _symbol_frame(raw: pd.DataFrame, symbol: str, symbols: list[str]) -> pd.DataFrame | None:
    """One symbol's columns from a download, whichever column layout yfinance used."""
    if isinstance(raw.columns, pd.MultiIndex):
        for level in (0, 1):
            if symbol in raw.columns.get_level_values(level):
                return raw.xs(symbol, axis=1, level=level)
        return None
    return raw if symbols == [symbol] else None


def _split(raw: pd.DataFrame, symbols: list[str], columns: list[str]) -> dict[str, pd.DataFrame]:
    """Per-symbol frames holding exactly `columns`; a symbol with no rows or a column missing is left out."""
    frames = {}
    for symbol in symbols:
        frame = _symbol_frame(raw, symbol, symbols)
        if frame is None:
            continue
        frame = frame.rename(columns=lambda name: str(name).lower().replace(" ", "_"))
        if not set(columns) <= set(frame.columns):
            continue
        frame = frame[columns].dropna(how="all")
        if not frame.empty:
            frames[symbol] = frame
    return frames


def split_daily(raw: pd.DataFrame, symbols: list[str]) -> dict[str, pd.DataFrame]:
    """Daily bars per symbol on a tz-naive date index."""
    frames = _split(raw, symbols, DAILY_COLUMNS)
    for symbol, frame in frames.items():
        if frame.index.tz is not None:
            frames[symbol] = frame.tz_localize(None)
    return frames


def split_intraday(raw: pd.DataFrame, symbols: list[str]) -> dict[str, pd.DataFrame]:
    """5-minute OHLC and volume per symbol on an ET-aware index."""
    frames = _split(raw, symbols, INTRADAY_COLUMNS)
    for symbol, frame in frames.items():
        if frame.index.tz is None:
            frame = frame.tz_localize(timezone.utc)
        frames[symbol] = frame.tz_convert(ET)
    return frames


# --- Building the snapshot -----------------------------------------------------


def _long(frames: dict[str, pd.DataFrame], index_name: str) -> pd.DataFrame:
    """The per-symbol frames stacked into one, with the symbol and the index as leading columns."""
    parts = []
    for symbol, frame in frames.items():
        part = frame.rename_axis(index_name).reset_index()
        part.insert(0, "symbol", symbol)
        parts.append(part)
    return pd.concat(parts, ignore_index=True)


def _headline_to_json(headline: Headline) -> dict:
    return asdict(headline) | {"published": headline.published.isoformat()}


def _headline_from_json(raw: dict) -> Headline:
    return Headline(**raw | {"published": datetime.fromisoformat(raw["published"])})


def _headlines(
    tickers: tuple[Ticker, ...], now: datetime, previous_meta: dict, force: bool, headlines_for: Callable
) -> tuple[dict[str, list[Headline]], str]:
    """Headlines per symbol and when they were fetched; reused while under SLOW_REFRESH_SECONDS old."""
    headlines = {}
    fetched_at = now.astimezone(timezone.utc).isoformat()
    cached_at = previous_meta.get("news_fetched_at")
    if not force and cached_at and (now - datetime.fromisoformat(cached_at)).total_seconds() < SLOW_REFRESH_SECONDS:
        fetched_at = cached_at
        headlines = {
            symbol: [_headline_from_json(h) for h in cached] for symbol, cached in previous_meta["headlines"].items()
        }
    return {t.symbol: headlines[t.symbol] if t.symbol in headlines else headlines_for(t) for t in tickers}, fetched_at


def _earnings(
    tickers: tuple[Ticker, ...], today_pt: date, previous_meta: dict, earnings_for: Callable
) -> dict[str, list[date]]:
    """Earnings dates per stock, looked up once per PT date."""
    earnings = {}
    if previous_meta.get("earnings_fetched_on") == today_pt.isoformat():
        earnings = {
            symbol: [date.fromisoformat(d) for d in cached] for symbol, cached in previous_meta["earnings"].items()
        }
    return {
        t.symbol: earnings[t.symbol] if t.symbol in earnings else earnings_for(t.symbol)
        for t in tickers
        if t.kind == "stock"
    }


def _download_roles(watchlist: list[str], extra_symbols: Iterable[str]) -> dict[str, str | None]:
    """Every symbol to download, de-duplicated in order: the watchlist, the benchmarks, then the held symbols.

    Each maps to the label its missing-prices error carries; watchlist symbols have none (they keep their own lines).
    """
    roles: dict[str, str | None] = dict.fromkeys(watchlist)
    for label, group in (("benchmark", BENCHMARKS), ("held position", extra_symbols)):
        for symbol in group:
            roles.setdefault(symbol, label)
    return roles


def _missing_prices(symbol: str, daily: dict, intraday: dict) -> str | None:
    """What Yahoo left out for a symbol: both price series, one of them, or None when both came back."""
    if symbol in daily and symbol in intraday:
        return None
    if symbol in daily:
        return "no intraday prices"
    return "no daily prices" if symbol in intraday else "no prices"


def _plans(rows: Iterable, make: Callable[[Any], Plan], errors: list[str]) -> dict[str, Plan]:
    """`make(row)` for each scored row, by symbol.

    One that raises is logged, becomes an error line and is left out: one bad ticker never fails the snapshot.
    """
    plans = {}
    for row in rows:
        try:
            plans[row.symbol] = make(row)
        except Exception as exc:
            log.exception("%s: no trade plan", row.symbol)
            errors.append(f"{row.symbol}: no trade plan ({type(exc).__name__}: {exc})")
    return plans


def _no_intraday() -> pd.DataFrame:
    """An empty intraday frame, for the day plan of a symbol Yahoo sent no 5-minute bars for (day_plan needs one)."""
    return pd.DataFrame(columns=INTRADAY_COLUMNS, index=pd.DatetimeIndex([], tz=ET), dtype=float)


def _plan_session(now: datetime) -> date:
    """The session a fresh day plan is built from: the latest trading day whose regular session has opened."""
    et = now.astimezone(ET)
    if is_trading_day(et.date()) and et.time() >= REGULAR_OPEN:
        return et.date()
    return previous_trading_day(et.date())


def _dip_plan(r: TrendResult, daily: pd.DataFrame, intraday: pd.DataFrame, now: datetime) -> Plan:
    """A21's dip plan from the plan session's regular-session high and low.

    Without regular bars for that session, today's high is the latest daily bar's and the plan is from that bar's date.
    """
    session = _plan_session(now)
    bars = regular_bars(intraday, session)
    low_10d = math.nan if r.low_10d is None else r.low_10d  # dip_plan then names it as missing
    if not bars.empty:
        day_high, low_10d = float(bars["high"].max()), min(low_10d, float(bars["low"].min()))
    else:
        highs = daily["high"].dropna()
        day_high, session = float(highs.iloc[-1]), highs.index[-1].date()
    plan = dip_plan(r.symbol, day_high=day_high, low_10d=low_10d, atr=r.atr, ma20=r.ma20, drop_high=r.drop_high)
    plan.inputs["session"] = session.isoformat()
    plan.for_next_session = not (session_at(now) == "regular" and session == now.astimezone(ET).date())
    return plan


def _choice(symbol: str, trend: dict, dip: dict, discount: dict, short: dict | None = None) -> dict:
    """The plan that fits the name best (plans.choose_plan) and, when that is a trend "No buy" or "Wait", the
    discount ladder's reason as a note saying what else was weighed."""
    plans = {"trend": trend.get(symbol), "dip": dip.get(symbol), "discount": discount.get(symbol),
             "short": (short or {}).get(symbol)}
    choice = choose_plan(plans)
    other = plans["discount"]
    note = ""
    if choice["style"] == "trend" and plans["trend"].status != "ok" and other is not None:
        note = other.rule
    return choice | {"note": note}


def _need(r: TrendResult) -> dict:
    """How far an on-deck name must rise to clear its 200-day average, and that average."""
    return {"pct": r.ma200 / r.price - 1, "ma200": r.ma200}


def build_snapshot(
    settings: Settings,
    now: datetime,
    previous: Loaded | None,
    *,
    force: bool = False,
    extra_symbols: Iterable[str] = (),
    download: Downloader = yf_download,
    headlines_for: Callable[[Ticker], list[Headline]] = fetch_headlines,
    earnings_for: Callable[[str], list[date]] = yf_earnings,
    fundamentals_for: Callable[[str], dict] | None = None,
) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    """Fetch and score everything: (meta, daily long frame, intraday long frame).

    The market benchmarks and `extra_symbols` (held positions) are downloaded and saved with the watchlist,
    in the same two calls, and the breadth symbols in the daily call; only watchlist tickers are scored and planned.
    Raises FetchError when Yahoo gives no prices, ValueError when `now` is naive. `force` skips the headline cache.
    `fundamentals_for` defaults to fundamentals.yf_fundamentals, looked up when called (tests replace it).
    """
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    tickers = settings.tickers
    watchlist = [t.symbol for t in tickers]
    roles = _download_roles(watchlist, extra_symbols)
    symbols = list(roles)
    previous_meta = previous.meta if previous else {}
    now_utc = now.astimezone(timezone.utc).isoformat()
    today = now.astimezone(ET).date()
    today_pt = now.astimezone(PT).date()
    session_date = latest_session_date(now)

    # The breadth ETFs and VIX tenors ride along in the daily download only: breadth reads daily closes, and a
    # missing one is n/a on the page, never an error line or a failed refresh.
    daily_symbols = symbols + [s for s in BREADTH_SYMBOLS if s not in roles]
    try:
        daily = split_daily(download(daily_symbols, DAILY_HISTORY, "1d", False), daily_symbols)
        intraday = split_intraday(download(symbols, "1mo", "5m", True), symbols)
    except Exception as exc:
        raise FetchError(f"Yahoo didn't respond: {exc}") from exc
    if not any(s in daily for s in watchlist) or not any(s in intraday for s in watchlist):
        raise FetchError("Yahoo didn't respond: no prices came back")  # benchmarks or held symbols alone don't count

    headlines, news_fetched_at = _headlines(tickers, now, previous_meta, force, headlines_for)
    earnings = _earnings(tickers, today_pt, previous_meta, earnings_for)
    fundamentals = fundamentals_source.cached_fundamentals(
        tickers, today_pt, previous_meta, fundamentals_for or fundamentals_source.yf_fundamentals
    )

    sentiment_since = now - timedelta(hours=SENTIMENT_WINDOW_HOURS)
    compounds = {s: [h.compound for h in found if h.published >= sentiment_since] for s, found in headlines.items()}
    catalyst_since = previous_close_time(session_date)
    catalyst_dates = {previous_trading_day(session_date), session_date}
    catalysts = {
        t.symbol: any(h.published >= catalyst_since and names_ticker(h.title, t) for h in headlines[t.symbol])
        or any(d in catalyst_dates for d in earnings.get(t.symbol, []))
        for t in tickers
    }
    next_earnings = {s: min((d for d in dates if d >= today), default=None) for s, dates in earnings.items()}

    if missing_breadth := [s for s in BREADTH_SYMBOLS if s not in daily]:
        log.info("breadth symbols without daily prices (shown as n/a): %s", ", ".join(missing_breadth))
    bench_avg = benchmark_avg_return(daily.get(MARKET_BENCHMARK))
    trend = score_trend(tickers, daily, compounds, next_earnings, today, bench_avg)
    day = score_day(tickers, daily, intraday, catalysts, now)
    errors = [f"{s}: no daily prices from Yahoo" for s in watchlist if s not in daily]
    errors += [f"{s}: no intraday prices from Yahoo" for s in watchlist if s not in intraday]
    errors += [
        f"{s}: {missing} from Yahoo ({label})"
        for s, label in roles.items()
        if label and (missing := _missing_prices(s, daily, intraday))
    ]

    day_rows = {r.symbol: r for r in day}
    kinds = {t.symbol: t.kind for t in tickers}
    best = score_best(
        trend,
        kinds,
        fundamentals,
        prices={s: r.price for s, r in day_rows.items()},
        moves={s: r.move for s, r in day_rows.items()},
        month_returns={s: month_return(daily.get(s)) for s in watchlist},
        bench_move=day_move(daily.get(MARKET_BENCHMARK), intraday.get(MARKET_BENCHMARK), session_date, now),
        bench_1m=month_return(daily.get(MARKET_BENCHMARK)),
    )

    deck = on_deck(trend)
    deck_symbols = {r.symbol for r in deck}
    trend_plans = _plans(
        (r for r in trend if r.status == "ranked" and kinds[r.symbol] != "leveraged"),
        lambda r: trend_plan(
            r.symbol, r.setup, price=r.price, ma50=r.ma50, ma200=r.ma200, atr=r.atr, low_20d=r.low_20d
        ),
        errors,
    )
    no_bars = _no_intraday()
    day_plans = _plans(
        (r for r in day if r.status == "ranked"),
        lambda r: day_plan(r.symbol, intraday.get(r.symbol, no_bars), daily[r.symbol], r.price, r.atr, now),
        errors,
    )
    # A day plan is stale when its bars aren't from the latest session to open; one with no bars has no levels.
    fresh_session = _plan_session(now).isoformat()
    stale = {s: p.inputs.get("session", fresh_session) != fresh_session for s, p in day_plans.items()}
    picks = actionable_picks(day, {s: p for s, p in day_plans.items() if not stale[s]})  # stale levels are never picks

    dips = score_dips(r for r in trend if kinds[r.symbol] != "leveraged")
    dip_symbols = [r.symbol for r in dip_picks(dips)]
    trend_rows = {r.symbol: r for r in trend}
    dip_plans = _plans(
        (trend_rows[s] for s in dip_symbols),
        lambda r: _dip_plan(r, daily[r.symbol], intraday.get(r.symbol, no_bars), now),
        errors,
    )

    planned = [r for r in trend if r.status == "ranked" and kinds[r.symbol] != "leveraged"]
    discount_plans = _plans(
        planned,
        lambda r: discount_plan(
            r.symbol, price=r.price, high_52w=r.high_52w, atr=r.atr, high_all=r.high_all,
            quality=discount_quality(kinds[r.symbol], best.get(r.symbol), fundamentals.get(r.symbol)),
        ),
        errors,
    )
    # Shorts: never a leveraged or inverse fund (they are day longs only); dip and discount plans stay long only.
    short_plans = _plans(
        planned,
        lambda r: trend_short_plan(r.symbol, r.setup, price=r.price, ma50=r.ma50, atr=r.atr, low_20d=r.low_20d),
        errors,
    )
    day_short_plans = _plans(
        (r for r in day if r.status == "ranked" and kinds.get(r.symbol) != "leveraged"),
        lambda r: day_plan(r.symbol, intraday.get(r.symbol, no_bars), daily[r.symbol], r.price, r.atr, now, short=True),
        errors,
    )
    short_stale = {s: p.inputs.get("session", fresh_session) != fresh_session for s, p in day_short_plans.items()}
    day_short_picks = [
        s for s in actionable_picks(day, {s: p for s, p in day_short_plans.items() if not short_stale[s]})
        if s not in picks
    ]
    plan_choice = {
        r.symbol: _choice(r.symbol, trend_plans, dip_plans, discount_plans, short_plans) for r in planned
    }
    totals = {s: (best.get(s) or {}).get("total") for s in plan_choice}
    discount_picks = sorted(
        (s for s, c in plan_choice.items() if c["style"] == "discount"), key=lambda s: -(totals[s] or 0.0)
    )[:DISCOUNT_PICKS]
    scores = {r.symbol: r.total for r in planned}
    short_picks = sorted(
        (s for s, c in plan_choice.items() if c["style"] == "short"), key=lambda s: scores[s] or 0.0
    )[:SHORT_PICKS]  # the weakest names whose best plan is a short

    meta = {
        "fetched_at": now_utc,
        "daily_fetched_at": now_utc,
        "news_fetched_at": news_fetched_at,
        "earnings_fetched_on": today_pt.isoformat(),
        "fundamentals_fetched_on": today_pt.isoformat(),
        "session": session_at(now),
        "session_date": session_date.isoformat(),
        "mood": asdict(market_mood(daily)),
        "volatility": volatility_map(daily, watchlist, session_date),  # ATR(14) % of price and its label, by symbol
        "trend": [
            asdict(r) | {"need": _need(r) if r.symbol in deck_symbols else None, "best": best.get(r.symbol)}
            for r in trend
        ],
        "trend_picks": [r.symbol for r in trend_picks(trend)],  # the Rules account still trades these
        "best_picks": best_picks(best),
        "on_deck": [r.symbol for r in deck],
        "trend_plans": {s: asdict(p) for s, p in trend_plans.items()},
        "day": [asdict(r) for r in day],
        "day_picks": picks,
        "most_in_play": [r.symbol for r in day_picks(day)],
        "day_plans": {s: asdict(p) | {"stale": stale[s]} for s, p in day_plans.items()},
        "day_badges": {r.symbol: day_badge(r, day_plans.get(r.symbol), picks) for r in day if r.status == "ranked"},
        "dip": [asdict(r) | {"tag": DIP_TAG if r.symbol in dip_symbols else ""} for r in dips],
        "dip_picks": dip_symbols,
        "dip_plans": {
            s: asdict(p) | {"stale": p.inputs["session"] != fresh_session} for s, p in dip_plans.items()
        },
        "discount_plans": {s: asdict(p) for s, p in discount_plans.items()},
        "discount_picks": discount_picks,
        "short_plans": {s: asdict(p) for s, p in short_plans.items()},  # trend shorts, by symbol
        "short_picks": short_picks,
        "day_short_plans": {s: asdict(p) | {"stale": short_stale[s]} for s, p in day_short_plans.items()},
        "day_short_picks": day_short_picks,
        "plan_choice": plan_choice,  # each ranked name's best-fitting plan: {"style", "alternates", "note"}
        "headlines": {s: [_headline_to_json(h) for h in found] for s, found in headlines.items()},
        "earnings": {s: [d.isoformat() for d in dates] for s, dates in earnings.items()},
        "fundamentals": fundamentals,
        "errors": errors,
    }
    return meta, _long(daily, "date"), _long(intraday, "ts")


@contextmanager
def _logging_to_file():
    """Send the tracker's and yfinance's log records to logs/fetch.log while the block runs.

    Nested use adds nothing, and a log file that cannot be opened is skipped rather than raised.
    """
    global _file_logging_active
    if _file_logging_active:
        yield
        return
    try:
        handler = logging.FileHandler(paths().logs / LOG_FILE, encoding="utf-8")
    except OSError:
        yield
        return
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    loggers = [logging.getLogger(name) for name in LOGGED_PACKAGES]
    previous_level = loggers[0].level
    loggers[0].setLevel(logging.INFO)
    for logger in loggers:
        logger.addHandler(handler)
    _file_logging_active = True
    try:
        yield
    finally:
        _file_logging_active = False
        for logger in loggers:
            logger.removeHandler(handler)
        loggers[0].setLevel(previous_level)
        handler.close()


def _load_previous(data_dir: Path) -> Loaded | None:
    """The saved snapshot for its caches; one that cannot be read is ignored so the refresh replaces it."""
    try:
        return load_snapshot(data_dir)
    except Exception:
        log.warning("the previous snapshot is unreadable, rebuilding without it", exc_info=True)
        return None


def _record_status(data_dir: Path, ok: bool, message: str, now: datetime) -> None:
    """Write the fetch status; failing to write it is logged, never raised."""
    try:
        write_fetch_status(data_dir, ok, message, now)
    except Exception:
        log.exception("could not write the fetch status (ok=%s, message=%s)", ok, message)


def refresh(settings: Settings | None = None, now: datetime | None = None, force: bool = False, **deps) -> bool:
    """Build and save a new snapshot; returns whether one was saved. Never raises.

    On failure the old snapshot stays, the reason goes in the fetch status and the traceback in logs/fetch.log.
    `deps` are build_snapshot's injectable fetchers.
    """
    now = now or datetime.now(timezone.utc)
    try:
        data_dir = paths().data
    except Exception:
        log.exception("refresh failed: the data folder is unavailable")
        return False
    with _logging_to_file():
        try:
            settings = settings or load_settings()
            meta, daily, intraday = build_snapshot(settings, now, _load_previous(data_dir), force=force, **deps)
            save_snapshot(data_dir, meta, daily, intraday)
        except Exception as exc:
            log.exception("refresh failed, keeping the previous snapshot")
            if isinstance(exc, FetchError):
                message = str(exc)
            else:
                message = f"Refresh failed ({type(exc).__name__}: {exc}); see logs/{LOG_FILE}"
            _record_status(data_dir, False, message, now)
            return False
        _record_status(data_dir, True, "ok", now)
        log.info("snapshot saved: %d tickers, errors: %s", len(settings.tickers), meta["errors"] or "none")
        return True


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    """The scheduled job: refresh once, unless the market is closed all day (`--force` overrides)."""
    parser = argparse.ArgumentParser(description="Fetch prices and news and save a fresh snapshot.")
    parser.add_argument("--force", action="store_true", help="fetch even on a non-trading day, skipping the news cache")
    args = parser.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    with _logging_to_file():
        if not args.force and not is_trading_day(now.astimezone(ET).date()):
            log.info("not a trading day, skipping the fetch")
            return 0
        saved = refresh(now=now, force=args.force)
    print("Snapshot saved." if saved else f"Fetch failed; see logs/{LOG_FILE}.")
    return 0 if saved else 1


if __name__ == "__main__":
    sys.exit(main())

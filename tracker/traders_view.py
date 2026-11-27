"""The Traders tab's JSON (GET /api/traders, /api/traders/<id>, /api/traders/compare): every number is worked out
here, from accounts.db, personas.toml and the snapshot's latest prices; the page only lays them out.

The leaderboard carries each trader's return over three periods, so the page can switch between them without
asking again: "today" from the equity at the last point before this session, "week" from the last point before
this week's Monday, "all" from the $100,000 start. Ranks follow each period's return. Rank movement compares the
since-start rank with the one kept at the previous session's close (trader_ranks). The Sharpe-like ratio is
the mean of the daily returns (from each session's last equity point) over their standard deviation, × √252,
n/a with fewer than TRADER_SHARPE_MIN_DAYS of them; the profit factor is gross wins over gross losses, n/a without
a loss. Groups (by strategy, risk band, universe and regime-awareness) are summed up per period; the scoreboard is
the strategy grouping, with the regime grouping beside it to compare regime-aware traders against the others.
Persona names and bios are hand-editable text: the page escapes them.
"""

import math
import sqlite3
import statistics
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from sqlite3 import Connection

from tracker.accounts import PERSONA_PREFIX, _max_drawdown, account_view, position_value
from tracker.config import (
    ACCOUNT_START_CASH,
    EQUITY_GAP_MINUTES,
    MARKET_BENCHMARK,
    TRADER_CROWD_SHOWN,
    TRADER_RISK_BANDS,
    TRADER_SHARPE_MIN_DAYS,
)
from tracker.market import ET, REGULAR_OPEN, is_trading_day, previous_trading_day, regular_minutes_between
from tracker.personas import STRATEGY_LABELS, Persona, load_personas, pct_words, rules_text

PERIODS = ("today", "week", "all")
PERIOD_LABELS = {"today": "Today", "week": "This week", "all": "Since start"}
GROUP_BYS = ("strategy", "risk", "universe", "regime")
UNIVERSE_LABELS = {"all": "Whole watchlist", "no_leveraged": "No leveraged", "tech": "Tech only",
                   "leveraged_only": "Leveraged only"}
REGIME_LABELS = {"aware": "Regime-aware", "plain": "Not regime-aware"}  # a row's regime key: aware or plain
NOTE = "100 rule-based traders, no Claude: each trades its own $100,000 on the plans, by its own rules."


def risk_band(risk_fraction: float) -> str:
    """The TRADER_RISK_BANDS key a risk fraction falls in."""
    for key, _label, op, limit in TRADER_RISK_BANDS:
        if risk_fraction < limit or (op == "<=" and risk_fraction == limit):
            return key
    return TRADER_RISK_BANDS[-1][0]


def risk_bands() -> list[dict]:
    """The bands as the page lists them: "Cautious <1%", "Moderate 1–5%", …"""
    out, low = [], None
    for key, label, op, limit in TRADER_RISK_BANDS:
        if low is None:
            words = f"<{pct_words(limit)}"
        elif math.isinf(limit):
            words = f">{pct_words(low)}"
        else:
            words = f"{pct_words(low)}–{pct_words(limit)}"
        out.append({"key": key, "label": label, "range": words})
        low = limit
    return out


def session_of(now: datetime) -> date:
    """The session the leaderboard's "today" means: today once the regular session has opened, else the last."""
    et = now.astimezone(ET)
    if is_trading_day(et.date()) and et.time() >= REGULAR_OPEN:
        return et.date()
    return previous_trading_day(et.date())


# --- Reading accounts.db in bulk ------------------------------------------------------------------


def _like() -> tuple[str]:
    return (f"{PERSONA_PREFIX}%",)


def _load(conn: Connection | None) -> dict:
    """Every persona account's rows, grouped by account: one query per table."""
    data = {"accounts": {}, "equity": defaultdict(list), "open": defaultdict(list), "closed": defaultdict(list),
            "ranks": defaultdict(dict)}
    if conn is None:
        return data
    for row in conn.execute("SELECT name, cash, started_at FROM accounts WHERE name LIKE ?", _like()):
        data["accounts"][row["name"]] = row
    for row in conn.execute(
        "SELECT account, ts, equity, qqq FROM equity WHERE account LIKE ? ORDER BY account, ts, rowid", _like()
    ):
        data["equity"][row["account"]].append((datetime.fromisoformat(row["ts"]).astimezone(ET), row["equity"],
                                               row["qqq"]))
    columns = "account, symbol, style, side, shares, entry_price, entry_at, exit_at, pnl, status"
    try:
        rows = conn.execute(f"SELECT {columns} FROM positions WHERE account LIKE ? ORDER BY id", _like()).fetchall()
    except sqlite3.OperationalError:  # a database from before shorting, opened read-only: every position is long
        rows = conn.execute(
            f"SELECT {columns.replace('side, ', chr(39) + 'long' + chr(39) + ' AS side, ')} FROM positions "
            "WHERE account LIKE ? ORDER BY id", _like()
        ).fetchall()
    for row in rows:
        data["open" if row["status"] == "open" else "closed"][row["account"]].append(row)
    try:
        for row in conn.execute("SELECT session, account, rank FROM trader_ranks WHERE account LIKE ?", _like()):
            data["ranks"][row["session"]][row["account"]] = row["rank"]
    except sqlite3.OperationalError:  # a database from before the table existed, opened read-only
        pass
    return data


# --- One trader's numbers ----------------------------------------------------------------------------


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def base_before(points: list[tuple], day: date) -> float | None:
    """The last equity before `day` (ET), else the first point (a trader that started on or after it)."""
    before = [value for t, value, _ in points if t.date() < day]
    if before:
        return before[-1]
    return points[0][1] if points else None


def daily_closes(points: list[tuple], equity: float | None = None) -> list[float]:
    """Each session's last equity point, oldest first; `equity` (the live value) stands in for the last day's."""
    by_day: dict[date, float] = {}
    for t, value, _ in points:
        by_day[t.date()] = value
    closes = list(by_day.values())
    if equity is not None and closes:
        closes[-1] = equity
    return closes


def sharpe(closes: list[float]) -> float | None:
    """Mean daily return over its standard deviation × √252; None with fewer than TRADER_SHARPE_MIN_DAYS daily
    returns or none of them different."""
    returns = [b / a - 1 for a, b in zip(closes, closes[1:]) if a > 0]
    if len(returns) < TRADER_SHARPE_MIN_DAYS:
        return None
    spread = statistics.stdev(returns)
    if spread == 0:
        return None
    return statistics.fmean(returns) / spread * math.sqrt(252)


def profit_factor(pnls: Iterable[float]) -> float | None:
    """Gross wins ÷ gross losses; None without a losing trade."""
    pnls = list(pnls)
    losses = -sum(p for p in pnls if p < 0)
    if losses <= 0:
        return None
    return sum(p for p in pnls if p > 0) / losses


def win_streak(closed: list) -> int:
    """Winning trades in a row, counting back from the latest exit."""
    streak = 0
    for trade in sorted(closed, key=lambda t: (t["exit_at"] or "", ), reverse=True):
        if (trade["pnl"] or 0) > 0:
            streak += 1
        else:
            break
    return streak


def _on(iso: str | None, day: date) -> bool:
    return iso is not None and datetime.fromisoformat(iso).astimezone(ET).date() == day


def trader_row(p: Persona, data: dict, prices: dict, session: date, now: datetime | None = None) -> dict:
    """One trader's leaderboard row, before ranks; `now` dates a short's borrow fee (the real clock when None)."""
    account = p.account
    started = account in data["accounts"]
    points = data["equity"].get(account, [])
    held = data["open"].get(account, [])
    closed = data["closed"].get(account, [])
    cash = data["accounts"][account]["cash"] if started else ACCOUNT_START_CASH
    equity = cash + sum(position_value(r, _number(prices.get(r["symbol"])) or r["entry_price"], now) for r in held)
    row = {
        "id": p.id, "name": p.name, "bio": p.bio, "strategy": p.strategy, "strategies": list(p.strategies),
        "label": p.label, "risk_fraction": p.risk_fraction, "risk_band": risk_band(p.risk_fraction),
        "universe": p.universe, "regime_aware": p.regime_aware, "regime": "aware" if p.regime_aware else "plain",
        "started": started, "value": equity,
        "started_on": datetime.fromisoformat(data["accounts"][account]["started_at"]).astimezone(ET).date()
        if started else None,
    }
    monday = session - timedelta(days=session.weekday())
    bases = {"today": base_before(points, session), "week": base_before(points, monday),
             "all": ACCOUNT_START_CASH}
    row["ret"] = {k: (equity / b - 1 if started and b else None) for k, b in bases.items()}
    row["change_today"] = equity - bases["today"] if started and bases["today"] else None
    quotes = [q for _, _, q in points if q is not None]
    qqq = _number(prices.get(MARKET_BENCHMARK)) or (quotes[-1] if quotes else None)
    row["vs_qqq"] = row["ret"]["all"] - (qqq / quotes[0] - 1) if started and quotes and qqq else None
    pnls = [t["pnl"] or 0.0 for t in closed]
    wins = [x for x in pnls if x > 0]
    row["trades"] = len(pnls)
    row["win_rate"] = len(wins) / len(pnls) if pnls else None
    row["max_drawdown"] = _max_drawdown([v for _, v, _ in points] + [equity]) if started else None
    row["sharpe"] = sharpe(daily_closes(points, equity)) if started else None
    row["profit_factor"] = profit_factor(pnls)
    row["streak"] = win_streak(closed)
    row["trades_today"] = sum(_on(r["entry_at"], session) for r in held + closed) + sum(
        _on(r["exit_at"], session) for r in closed)
    row["holding"] = len(held)
    row["held"] = sorted({r["symbol"] for r in held})
    row["bought_today"] = sorted({r["symbol"] for r in held + closed if _on(r["entry_at"], session)})
    best = max(closed, key=lambda t: t["pnl"] or 0.0, default=None)
    row["best_trade"] = ({"symbol": best["symbol"], "pnl": best["pnl"]}
                         if best is not None and (best["pnl"] or 0) > 0 else None)
    row["can_short"] = p.can_short
    row["shorts_held"] = sorted({r["symbol"] for r in held if _side(r) == "short"})
    row["sides"] = side_split(closed)
    return row


def _side(row) -> str:
    return row["side"] if "side" in row.keys() and row["side"] == "short" else "long"


def side_split(closed: list) -> dict:
    """Closed trades split long and short: each side's trades, wins, win rate and summed P&L."""
    out = {}
    for side in ("long", "short"):
        pnls = [t["pnl"] or 0.0 for t in closed if _side(t) == side]
        wins = sum(x > 0 for x in pnls)
        out[side] = {"trades": len(pnls), "wins": wins, "win_rate": wins / len(pnls) if pnls else None,
                     "pnl": sum(pnls)}
    return out


def _sum_sides(rows: list[dict]) -> dict:
    """A group's long and short trades together: trades, win rate and summed P&L per side."""
    out = {}
    for side in ("long", "short"):
        trades = sum(r["sides"][side]["trades"] for r in rows)
        wins = sum(r["sides"][side]["wins"] for r in rows)
        out[side] = {"trades": trades, "win_rate": wins / trades if trades else None,
                     "pnl": sum(r["sides"][side]["pnl"] for r in rows)}
    return out


# --- Ranks, groups, highlights and the crowd -------------------------------------------------------


def rank(rows: list[dict], period: str) -> dict[str, int]:
    """1 = the best return over the period; ties and traders with no return yet go by name, last."""
    order = sorted(rows, key=lambda r: (r["ret"][period] is None, -(r["ret"][period] or 0.0), r["name"]))
    return {r["id"]: i for i, r in enumerate(order, start=1)}


def rank_moves(rows: list[dict], ranks: dict[str, dict[str, int]], session: date) -> dict[str, int | None]:
    """Each trader's since-start rank against the one kept at the last session close before `session`:
    positive is up. None without such a close or a rank there."""
    earlier = sorted(s for s in ranks if s < session.isoformat())
    if not earlier:
        return {r["id"]: None for r in rows}
    before = ranks[earlier[-1]]
    out = {}
    for r in rows:
        previous = before.get(f"{PERSONA_PREFIX}{r['id']}")
        out[r["id"]] = None if previous is None else previous - r["rank"]["all"]
    return out


def _member(row: dict, period: str) -> dict:
    return {"id": row["id"], "name": row["name"], "ret": row["ret"][period]}


def summarize(rows: list[dict], period: str) -> dict:
    """A group's count, average and median return, share in profit, and best and worst member over a period."""
    scored = [r for r in rows if r["ret"][period] is not None]
    returns = [r["ret"][period] for r in scored]
    best = max(scored, key=lambda r: r["ret"][period], default=None)
    worst = min(scored, key=lambda r: r["ret"][period], default=None)
    return {
        "count": len(rows),
        "avg": statistics.fmean(returns) if returns else None,
        "median": statistics.median(returns) if returns else None,
        "in_profit": sum(x > 0 for x in returns) / len(returns) if returns else None,
        "best": _member(best, period) if best else None,
        "worst": _member(worst, period) if worst else None,
        "ids": [r["id"] for r in rows],
    }


def _group_key(row: dict, by: str) -> str:
    return {"strategy": row["strategy"], "risk": row["risk_band"], "universe": row["universe"],
            "regime": row["regime"]}[by]


def _group_labels(by: str) -> dict[str, str]:
    if by == "strategy":
        return dict(STRATEGY_LABELS)
    if by == "risk":
        return {b["key"]: f"{b['label']} {b['range']}" for b in risk_bands()}
    if by == "regime":
        return dict(REGIME_LABELS)
    return dict(UNIVERSE_LABELS)


def groups(rows: list[dict], by: str, period: str) -> list[dict]:
    """The traders grouped by strategy, risk band, universe or regime-awareness, each summed up over the period, in a
    fixed order."""
    labels = _group_labels(by)
    members = defaultdict(list)
    for r in rows:
        members[_group_key(r, by)].append(r)
    return [{"key": key, "label": label} | summarize(members[key], period) | {"sides": _sum_sides(members[key])}
            for key, label in labels.items() if members.get(key)]


def highlights(rows: list[dict]) -> dict:
    """Best (up) and worst (down) today, the biggest winning trade, the longest current win streak, the most
    active today; each None when nobody qualifies."""
    best = max((r for r in rows if (r["ret"]["today"] or 0) > 0), key=lambda r: r["ret"]["today"], default=None)
    worst = min((r for r in rows if (r["ret"]["today"] or 0) < 0), key=lambda r: r["ret"]["today"], default=None)
    big = max((r for r in rows if r["best_trade"]), key=lambda r: r["best_trade"]["pnl"], default=None)
    streak = max((r for r in rows if r["streak"] > 0), key=lambda r: r["streak"], default=None)
    active = max((r for r in rows if r["trades_today"] > 0), key=lambda r: r["trades_today"], default=None)
    who = lambda r: {"id": r["id"], "name": r["name"]}  # noqa: E731
    return {
        "best_today": who(best) | {"ret": best["ret"]["today"]} if best else None,
        "worst_today": who(worst) | {"ret": worst["ret"]["today"]} if worst else None,
        "biggest_win": who(big) | big["best_trade"] if big else None,
        "streak": who(streak) | {"streak": streak["streak"]} if streak else None,
        "most_active": who(active) | {"trades": active["trades_today"]} if active else None,
    }


def crowd(rows: list[dict], shown: int = TRADER_CROWD_SHOWN) -> list[dict]:
    """Tickers by how many traders hold them now, with how many bought them this session."""
    holders, buyers = defaultdict(list), defaultdict(int)
    for r in rows:
        for symbol in r["held"]:
            holders[symbol].append(r["id"])
        for symbol in r["bought_today"]:
            buyers[symbol] += 1
    symbols = sorted(set(holders) | set(buyers), key=lambda s: (-len(holders[s]), -buyers[s], s))
    return [{"symbol": s, "held_by": len(holders[s]), "bought_today": buyers[s], "holders": holders[s]}
            for s in symbols[:shown]]


def leaderboard(conn: Connection | None, personas: list[Persona], prices: dict, now: datetime) -> dict:
    """The /api/traders body (before strict JSON): rows with every period's return and rank, rank movement, the
    groups and scoreboard per period, highlights and the crowd."""
    data = _load(conn)
    session = session_of(now)
    rows = [trader_row(p, data, prices, session, now) for p in personas]
    for period in PERIODS:
        ranks = rank(rows, period)
        for r in rows:
            r.setdefault("rank", {})[period] = ranks[r["id"]]
    moves = rank_moves(rows, data["ranks"], session)
    for r in rows:
        r["rank_move"] = moves[r["id"]]
    return {
        "session": session,
        "rows": rows,
        "groups": {period: {by: groups(rows, by, period) for by in GROUP_BYS} for period in PERIODS},
        "highlights": highlights(rows),
        "crowd": crowd(rows),
        "periods": [{"key": k, "label": PERIOD_LABELS[k]} for k in PERIODS],
        "risk_bands": risk_bands(),
        "strategies": [{"key": k, "label": v} for k, v in STRATEGY_LABELS.items()
                       if any(r["strategy"] == k for r in rows)],
        "universes": [{"key": k, "label": v} for k, v in UNIVERSE_LABELS.items()],
        "regimes": [{"key": k, "label": v} for k, v in REGIME_LABELS.items()],
        "started": any(r["started"] for r in rows),
        "shorters": sum(r["can_short"] for r in rows),
        "sides": _sum_sides(rows),  # every trader's trades split long and short
    }


# --- Equity series for the charts ------------------------------------------------------------------


def series(conn: Connection | None, keys: dict[str, str]) -> list[dict]:
    """Equity over time for the accounts in `keys` (account → the key each point uses), with QQQ rebased to
    ACCOUNT_START_CASH at its first quote and `gap_before` where the PC was off, as the Accounts chart wants it."""
    if conn is None or not keys:
        return []
    marks = ", ".join("?" * len(keys))
    points: dict[str, dict] = {}
    for row in conn.execute(
        f"SELECT account, ts, equity, qqq FROM equity WHERE account IN ({marks}) ORDER BY ts, rowid", list(keys)
    ):
        point = points.setdefault(row["ts"], {"t": row["ts"], "qqq": None} | {k: None for k in keys.values()})
        point[keys[row["account"]]] = row["equity"]
        if row["qqq"] is not None:
            point["qqq"] = row["qqq"]
    out = list(points.values())
    base = next((p["qqq"] for p in out if p["qqq"] is not None), None)
    previous = None
    for point in out:
        if point["qqq"] is not None:
            point["qqq"] = point["qqq"] / base * ACCOUNT_START_CASH
        moment = datetime.fromisoformat(point["t"])
        point["gap_before"] = previous is not None and regular_minutes_between(previous, moment) > EQUITY_GAP_MINUTES
        previous = moment
    return out


def detail(conn: Connection | None, persona: Persona, board: dict, prices: dict, now: datetime | None = None) -> dict:
    """One trader's pane: who it is, its rules in words, its leaderboard row, its equity with QQQ, its rank at each
    session close, and its account as the Accounts tab shows one (positions, orders, trades, decision logs)."""
    row = next(r for r in board["rows"] if r["id"] == persona.id)
    view = account_view(conn, persona.account, prices, now) if conn is not None and row["started"] else None
    history = []
    if conn is not None:
        try:
            history = [{"session": r["session"], "rank": r["rank"]} for r in conn.execute(
                "SELECT session, rank FROM trader_ranks WHERE account = ? ORDER BY session", (persona.account,))]
        except sqlite3.OperationalError:
            history = []
    return {
        "id": persona.id,
        "name": persona.name,
        "bio": persona.bio,
        "label": persona.label,
        "regime_aware": persona.regime_aware,
        "can_short": persona.can_short,
        "rules": rules_text(persona),
        "row": row,
        "equity": series(conn, {persona.account: "trader"}) if row["started"] else [],
        "rank_history": history,
        "account": view,
        "of": len(board["rows"]),
    }


def load(path=None) -> tuple[list[Persona], list[str]]:
    return load_personas(path)


# --- The payloads, read from the files -----------------------------------------------------------


def _context(now: datetime):
    """The personas (and why any were skipped), the latest prices and a read-only connection's rows."""
    from tracker.dashboard import _accounts_db
    from tracker.simulate import market_view
    from tracker.snapshot import load_snapshot
    from tracker.config import paths

    personas, errors = load_personas()
    loaded = load_snapshot(paths().data)
    prices = market_view(loaded, now).prices if loaded else {}
    return personas, errors, prices, _accounts_db


def traders_payload(now: datetime) -> dict:
    """GET /api/traders: the leaderboard and everything around it. A database that can't be read leaves every
    trader unstarted and says why in `error`; skipped personas.toml entries are listed in `errors`."""
    from tracker.dashboard import _strict

    personas, errors, prices, accounts_db = _context(now)
    error = None
    try:
        with accounts_db() as conn:
            board = leaderboard(conn, personas, prices, now)
    except sqlite3.Error as exc:
        error = f"The accounts database can't be read: {exc}"
        board = leaderboard(None, personas, prices, now)
    return _strict(board | {"errors": errors, "error": error, "note": NOTE, "total": len(personas)})


def trader_payload(ident: str, now: datetime) -> dict | None:
    """GET /api/traders/<id>: one trader's pane; None for an id personas.toml doesn't hold."""
    from tracker.dashboard import _strict

    personas, _errors, prices, accounts_db = _context(now)
    persona = next((p for p in personas if p.id == ident), None)
    if persona is None:
        return None
    with accounts_db() as conn:
        board = leaderboard(conn, personas, prices, now)
        return _strict(detail(conn, persona, board, prices, now))


def compare_payload(ids: list[str], now: datetime) -> dict | None:
    """GET /api/traders/compare?ids=a,b: the traders' equity on one time axis, with QQQ; None when an id is
    unknown."""
    from tracker.dashboard import _strict

    personas, _errors, _prices, accounts_db = _context(now)
    by_id = {p.id: p for p in personas}
    if any(i not in by_id for i in ids):
        return None
    with accounts_db() as conn:
        rows = series(conn, {by_id[i].account: i for i in ids})
    return _strict({"traders": [{"id": i, "name": by_id[i].name} for i in ids], "equity": rows})

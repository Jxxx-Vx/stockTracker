"""The Traders tab's numbers (tracker.traders_view) and its API: period returns and ranks, rank movement, the
Sharpe-like ratio, profit factor, drawdown, win streaks, groups and the scoreboard, highlights, the crowd, the
detail pane, compare, the position tracker's fields and the routes' strict JSON and checks."""

import json
import math
from datetime import date, datetime

import pytest

from tests.test_server import Served, strict
from tests.test_simulate import pt
from tracker import traders_view as tv
from tracker.accounts import account_view, connect, start_account
from tracker.config import paths
from tracker.market import ET
from tracker.personas import parse_persona

BASE = dict(
    id="a", name="Amy", bio="Bio <b>bold</b>.", strategy="trend", risk_fraction=0.005, max_position_pct=1.0,
    max_positions=3, stop_mult=1.0, target="plan", max_hold_days="none", sit_out_risk_off=False, universe="all",
    top_n=3,
)
NOW = pt(10, 0, 25)  # Wed Nov 25, 2026, in the regular session


def persona(**over):
    return parse_persona(BASE | over)


@pytest.fixture
def conn(tmp_path, home):
    connection = connect(paths().data / "accounts.db")
    yield connection
    connection.close()


def start(conn, p, at, qqq=100.0):
    start_account(conn, p.account, at, qqq, position_cap=p.max_position_pct, max_positions=p.max_positions)


def point(conn, p, at, equity, qqq=100.0):
    conn.execute("INSERT INTO equity (account, ts, equity, cash, qqq) VALUES (?, ?, ?, ?, ?)",
                 (p.account, at.astimezone(ET).isoformat(), equity, equity, qqq))
    conn.commit()


def set_cash(conn, p, cash):
    conn.execute("UPDATE accounts SET cash = ? WHERE name = ?", (cash, p.account))
    conn.commit()


def trade(conn, p, symbol, pnl, entered, exited=None, shares=10, entry=100.0):
    stamp = lambda t: None if t is None else t.astimezone(ET).isoformat()  # noqa: E731
    conn.execute(
        "INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, stop, initial_stop, status, "
        "exit_price, exit_at, pnl) VALUES (?, ?, 'trend', ?, ?, ?, 90, 90, ?, ?, ?, ?)",
        (p.account, symbol, shares, entry, stamp(entered), "open" if exited is None else "closed",
         None if exited is None else entry + pnl / shares, stamp(exited), None if exited is None else pnl),
    )
    conn.commit()


# --- Pure pieces ---------------------------------------------------------------------------------------


def test_risk_bands_come_from_config_with_their_edges():
    assert [tv.risk_band(r) for r in (0.005, 0.0099, 0.01, 0.049, 0.05, 0.10, 0.1001, 0.15)] == [
        "cautious", "cautious", "moderate", "moderate", "aggressive", "aggressive", "reckless", "reckless"]
    assert [b["range"] for b in tv.risk_bands()] == ["<1%", "1%–5%", "5%–10%", ">10%"]


def test_sharpe_needs_five_daily_returns_and_some_spread():
    assert tv.sharpe([100, 101, 102, 103, 104]) is None  # four returns
    assert tv.sharpe([100] * 7) is None  # no spread
    closes = [100, 101, 100, 102, 101, 103]
    returns = [b / a - 1 for a, b in zip(closes, closes[1:])]
    mean = sum(returns) / 5
    sd = math.sqrt(sum((r - mean) ** 2 for r in returns) / 4)
    assert tv.sharpe(closes) == pytest.approx(mean / sd * math.sqrt(252))


def test_profit_factor_is_gross_wins_over_gross_losses():
    assert tv.profit_factor([300, -100, 200, -50]) == pytest.approx(500 / 150)
    assert tv.profit_factor([300, 200]) is None
    assert tv.profit_factor([]) is None
    assert tv.profit_factor([-10]) == 0


def test_daily_closes_take_each_sessions_last_point_and_the_live_value():
    pts = [(pt(7, 0, 23).astimezone(ET), 100.0, None), (pt(12, 0, 23).astimezone(ET), 101.0, None),
           (pt(7, 0, 24).astimezone(ET), 99.0, None)]
    assert tv.daily_closes(pts) == [101.0, 99.0]
    assert tv.daily_closes(pts, 98.0) == [101.0, 98.0]


def test_base_before_is_the_last_point_before_the_day_or_the_first():
    pts = [(pt(7, 0, 23).astimezone(ET), 100.0, None), (pt(12, 0, 24).astimezone(ET), 102.0, None),
           (pt(7, 0, 25).astimezone(ET), 103.0, None)]
    assert tv.base_before(pts, date(2026, 11, 25)) == 102.0
    assert tv.base_before(pts, date(2026, 11, 20)) == 100.0
    assert tv.base_before([], date(2026, 11, 20)) is None


# --- The leaderboard -------------------------------------------------------------------------------------


def board_setup(conn):
    """Amy started last Thursday; up 2% by Friday's close, 5% by Tuesday's close, now 4% (cash $104,000).
    Bo started Tuesday and is flat on cash but holds AAPL bought today. Cy never started."""
    a = persona()
    b = persona(id="b", name="Bo", strategy="dip", risk_fraction=0.06, universe="no_leveraged")
    c = persona(id="c", name="Cy", strategy="day", risk_fraction=0.12)
    start(conn, a, pt(13, 0, 19), qqq=100.0)
    point(conn, a, pt(12, 59, 20), 102_000.0, qqq=101.0)
    point(conn, a, pt(12, 59, 24), 105_000.0, qqq=102.0)
    set_cash(conn, a, 104_000.0)
    for pnl, day in ((500, 20), (-200, 23), (300, 24), (700, 25)):
        trade(conn, a, "MSFT", pnl, pt(7, 0, day - 1 if day != 23 else 20), pt(9, 0, day))
    start(conn, b, pt(7, 0, 24), qqq=102.0)
    set_cash(conn, b, 99_000.0)
    trade(conn, b, "AAPL", 0, pt(8, 0, 25), shares=10, entry=100.0)
    return a, b, c


def test_period_returns_ranks_and_today(conn):
    personas = board_setup(conn)
    board = tv.leaderboard(conn, list(personas), {"AAPL": 110.0, "QQQ": 103.0}, NOW)
    rows = {r["id"]: r for r in board["rows"]}
    a, b, c = rows["a"], rows["b"], rows["c"]
    assert a["value"] == 104_000.0 and b["value"] == 99_000.0 + 1_100.0
    assert a["ret"]["all"] == pytest.approx(0.04)
    assert a["ret"]["today"] == pytest.approx(104 / 105 - 1)  # from Tuesday's close
    assert a["ret"]["week"] == pytest.approx(104 / 102 - 1)  # from Friday's close, before Monday the 23rd
    assert a["change_today"] == pytest.approx(-1_000.0)
    assert b["ret"]["today"] == pytest.approx(100_100 / 100_000 - 1)  # it started Tuesday: before today, its start
    assert b["ret"]["week"] == pytest.approx(0.001)  # started this week: its start
    assert c["started"] is False and c["ret"] == {"today": None, "week": None, "all": None}
    assert (a["rank"]["all"], b["rank"]["all"], c["rank"]["all"]) == (1, 2, 3)
    assert (a["rank"]["today"], b["rank"]["today"]) == (2, 1)
    assert a["vs_qqq"] == pytest.approx(0.04 - 0.03)


def test_trade_stats_streak_drawdown_and_activity(conn):
    personas = board_setup(conn)
    board = tv.leaderboard(conn, list(personas), {"AAPL": 110.0}, NOW)
    a, b = board["rows"][0], board["rows"][1]
    assert (a["trades"], a["win_rate"]) == (4, 0.75)
    assert a["profit_factor"] == pytest.approx(1500 / 200)
    assert a["streak"] == 2
    assert a["max_drawdown"] == pytest.approx(104 / 105 - 1)
    assert a["sharpe"] is None  # three sessions only
    assert a["trades_today"] == 1 and b["trades_today"] == 1
    assert (b["holding"], b["held"], b["bought_today"]) == (1, ["AAPL"], ["AAPL"])
    assert a["best_trade"] == {"symbol": "MSFT", "pnl": 700.0}


def test_rank_movement_against_the_previous_session_close(conn):
    a, b, c = board_setup(conn)
    conn.executemany("INSERT INTO trader_ranks (session, account, rank, total_return) VALUES (?, ?, ?, 0)",
                     [("2026-11-23", a.account, 1), ("2026-11-24", a.account, 3), ("2026-11-24", b.account, 1),
                      ("2026-11-25", a.account, 2)])  # today's own close doesn't count yet
    conn.commit()
    rows = {r["id"]: r for r in tv.leaderboard(conn, [a, b, c], {"AAPL": 110.0}, NOW)["rows"]}
    assert (rows["a"]["rank_move"], rows["b"]["rank_move"], rows["c"]["rank_move"]) == (2, -1, None)


def test_groups_and_the_scoreboard(conn):
    personas = board_setup(conn)
    board = tv.leaderboard(conn, list(personas), {"AAPL": 110.0}, NOW)
    by_strategy = {g["key"]: g for g in board["groups"]["all"]["strategy"]}
    assert set(by_strategy) == {"trend", "dip", "day"}
    assert by_strategy["day"]["count"] == 1 and by_strategy["day"]["avg"] is None
    risk = {g["key"]: g for g in board["groups"]["all"]["risk"]}
    assert risk["cautious"]["ids"] == ["a"] and risk["aggressive"]["ids"] == ["b"] and risk["reckless"]["ids"] == ["c"]
    assert risk["cautious"]["label"] == "Cautious <1%"
    rows = [r for r in board["rows"] if r["started"]]
    summary = tv.summarize(rows, "all")
    assert summary["avg"] == pytest.approx((0.04 + 0.001) / 2)
    assert summary["median"] == pytest.approx((0.04 + 0.001) / 2)
    assert summary["in_profit"] == 1.0
    assert (summary["best"]["id"], summary["worst"]["id"]) == ("a", "b")
    universe = {g["key"] for g in board["groups"]["week"]["universe"]}
    assert universe == {"all", "no_leveraged"}


def test_the_regime_grouping_compares_regime_aware_traders_with_the_others(conn):
    a, b, c = board_setup(conn)
    b = parse_persona(BASE | {"id": "b", "name": "Bo", "strategy": "dip", "risk_fraction": 0.06,
                              "universe": "no_leveraged", "regime_aware": True})
    board = tv.leaderboard(conn, [a, b, c], {"AAPL": 110.0}, NOW)
    rows = {r["id"]: r for r in board["rows"]}
    assert (rows["a"]["regime_aware"], rows["a"]["regime"]) == (False, "plain")
    assert (rows["b"]["regime_aware"], rows["b"]["regime"]) == (True, "aware")
    regime = board["groups"]["all"]["regime"]
    assert [(g["key"], g["label"], g["ids"]) for g in regime] == [
        ("aware", "Regime-aware", ["b"]), ("plain", "Not regime-aware", ["a", "c"]),
    ]
    assert regime[0]["avg"] == pytest.approx(0.001) and regime[1]["avg"] == pytest.approx(0.04)
    assert board["regimes"] == [{"key": "aware", "label": "Regime-aware"}, {"key": "plain", "label": "Not regime-aware"}]
    detail = tv.detail(conn, b, board, {"AAPL": 110.0}, NOW)
    assert detail["regime_aware"] is True and detail["rules"][-1].startswith("Regime-aware: ")
    assert detail["account"]["heat"]["cap_fraction"] == 0.30


def test_highlights_and_crowd(conn):
    personas = board_setup(conn)
    board = tv.leaderboard(conn, list(personas), {"AAPL": 110.0}, NOW)
    h = board["highlights"]
    assert (h["best_today"]["id"], h["worst_today"]["id"]) == ("b", "a")
    assert h["biggest_win"] == {"id": "a", "name": "Amy", "symbol": "MSFT", "pnl": 700.0}
    assert h["streak"] == {"id": "a", "name": "Amy", "streak": 2}
    assert h["most_active"]["trades"] == 1
    assert board["crowd"] == [{"symbol": "AAPL", "held_by": 1, "bought_today": 1, "holders": ["b"]}]


def test_crowd_counts_holders_and_buyers():
    rows = [{"id": "x", "held": ["A", "B"], "bought_today": ["B"]}, {"id": "y", "held": ["A"], "bought_today": ["C"]}]
    assert tv.crowd(rows) == [
        {"symbol": "A", "held_by": 2, "bought_today": 0, "holders": ["x", "y"]},
        {"symbol": "B", "held_by": 1, "bought_today": 1, "holders": ["x"]},
        {"symbol": "C", "held_by": 0, "bought_today": 1, "holders": []},
    ]


def test_session_of():
    assert tv.session_of(pt(10, 0, 25)) == date(2026, 11, 25)
    assert tv.session_of(pt(5, 0, 25)) == date(2026, 11, 24)  # before the open
    assert tv.session_of(pt(10, 0, 28)) == date(2026, 11, 27)  # Saturday


# --- The position tracker's fields ---------------------------------------------------------------------


def test_open_positions_carry_the_trackers_numbers(conn):
    a, _, _ = board_setup(conn)
    conn.execute("INSERT INTO positions (account, symbol, style, shares, entry_price, entry_at, stop, initial_stop, "
                 "target, status) VALUES (?, 'NVDA', 'day', 5, 100, ?, 96, 95, 110, 'open')",
                 (a.account, pt(7, 0, 25).astimezone(ET).isoformat()))
    conn.commit()
    view = account_view(conn, a.account, {"NVDA": 102.0}, pt(8, 30, 25))
    pos = next(p for p in view["positions"] if p["symbol"] == "NVDA")
    assert pos["r_multiple"] == pytest.approx(2 / 5)
    assert pos["to_stop"] == pytest.approx(6 / 102) and pos["to_target"] == pytest.approx(8 / 102)
    assert pos["two_r"] is None and pos["held"] == "1h 30m"
    conn.execute("UPDATE positions SET target = NULL WHERE symbol = 'NVDA'")
    conn.commit()
    pos = next(p for p in account_view(conn, a.account, {"NVDA": 102.0}, pt(8, 30, 25))["positions"]
               if p["symbol"] == "NVDA")
    assert pos["two_r"] == 108.0 and pos["to_target"] is None


# --- The routes -------------------------------------------------------------------------------------------


def write_file(home, entries):
    from tests.test_traders import write_personas

    write_personas(home / "personas.toml", entries)


def test_api_traders_is_strict_json_with_errors_listed(conn, home):
    board_setup(conn)
    write_file(home, [BASE, BASE | {"id": "b", "name": "Bo", "strategy": "dip", "risk_fraction": 0.06,
                                    "universe": "no_leveraged"}, BASE | {"id": "bad", "risk_fraction": 9}])
    served = Served(clock=lambda: NOW)
    body = strict(served.get("/api/traders"))
    assert [r["id"] for r in body["rows"]] == ["a", "b"] and body["total"] == 2
    assert body["errors"] == ["persona bad: risk_fraction must be from 0.005 to 0.15, got 9; skipped"]
    assert set(body["groups"]) == {"today", "week", "all"} and body["highlights"]["biggest_win"]["pnl"] == 700.0
    assert body["rows"][0]["bio"] == "Bio <b>bold</b>."  # raw text: the page escapes it


def test_api_trader_detail(conn, home):
    board_setup(conn)
    write_file(home, [BASE])
    served = Served(clock=lambda: NOW)
    body = strict(served.get("/api/traders/a"))
    assert body["name"] == "Amy" and body["rules"][0].startswith("Buys the top 3 trend picks")
    assert body["row"]["rank"]["all"] == 1 and body["account"]["name"] == "persona:a"
    assert [p["trader"] for p in body["equity"]] == [100_000.0, 102_000.0, 105_000.0]
    assert body["equity"][0]["qqq"] == 100_000.0 and body["equity"][-1]["qqq"] == pytest.approx(102_000.0)
    assert served.get("/api/traders/zz").status_code == 404
    assert served.get("/api/traders/Bad!").status_code == 400


def test_api_compare(conn, home):
    board_setup(conn)
    write_file(home, [BASE, BASE | {"id": "b", "name": "Bo", "risk_fraction": 0.06}])
    served = Served(clock=lambda: NOW)
    body = strict(served.get("/api/traders/compare?ids=a,b"))
    assert body["traders"] == [{"id": "a", "name": "Amy"}, {"id": "b", "name": "Bo"}]
    assert {"a", "b", "qqq", "gap_before", "t"} <= set(body["equity"][0])
    for bad in ("ids=a", "ids=a,a", "ids=a,b,c,d,e", "ids=a,B!"):
        assert served.get(f"/api/traders/compare?{bad}").status_code == 400
    assert served.get("/api/traders/compare?ids=a,zz").status_code == 404


def test_api_traders_without_personas_or_database(home):
    served = Served(clock=lambda: NOW)
    body = strict(served.get("/api/traders"))
    assert body["rows"] == [] and body["started"] is False and body["error"] is None
    write_file(home, [BASE])
    (home / "data" / "accounts.db").write_bytes(b"not a database" * 100)
    body = strict(Served(clock=lambda: NOW).get("/api/traders"))
    assert body["rows"][0]["started"] is False and body["error"].startswith("The accounts database can't be read")


def test_shorts_on_the_board_value_split_and_filter(conn):
    p = persona(id="bear", name="Bear", strategy="short_trend")
    start(conn, p, pt(7, 0, 24))
    set_cash(conn, p, 90_000.0)  # $10,000 set aside as the reserve of 100 XYZ shorted at $100
    conn.execute(
        "INSERT INTO positions (account, symbol, style, side, shares, entry_price, entry_at, stop, initial_stop, "
        "status) VALUES (?, 'XYZ', 'trend', 'short', 100, 100.0, ?, 110, 110, 'open')",
        (p.account, pt(7, 0, 25).astimezone(ET).isoformat()))
    conn.execute(
        "INSERT INTO positions (account, symbol, style, side, shares, entry_price, entry_at, stop, initial_stop, "
        "status, exit_price, exit_at, pnl) VALUES (?, 'ABC', 'trend', 'short', 10, 50.0, ?, 55, 55, 'closed', 45, ?, 50)",
        (p.account, pt(7, 0, 24).astimezone(ET).isoformat(), pt(9, 0, 24).astimezone(ET).isoformat()))
    conn.commit()
    board = tv.leaderboard(conn, [p, persona()], {"XYZ": 90.0}, NOW)
    row = next(r for r in board["rows"] if r["id"] == "bear")
    assert row["can_short"] and row["shorts_held"] == ["XYZ"]
    assert row["value"] == pytest.approx(90_000 + 10_000 + 1_000)  # the short gained $10 a share
    assert row["sides"]["short"] == {"trades": 1, "wins": 1, "win_rate": 1.0, "pnl": 50.0}
    assert board["shorters"] == 1 and board["sides"]["short"]["trades"] == 1
    group = next(g for g in board["groups"]["all"]["strategy"] if g["key"] == "short_trend")
    assert group["label"] == "Short trend" and group["sides"]["short"]["pnl"] == 50.0

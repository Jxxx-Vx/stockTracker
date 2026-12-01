"""The local server (addendum A4): routes, the security checks, the dashboard cache, errors and the demo home."""

import json
import logging
import os
import socket
from datetime import timedelta

import pytest
from flask import Flask

import server
import tracker.dashboard as payloads
from tests import demo_home
from tests.fakes import FAKE_NOW, make_home_snapshot
from tracker import loop, startup
from tracker.accounts import DB_FILE, connect, ensure_started
from tracker.config import load_settings
from tracker.dashboard import accounts_payload, dashboard, news, ticker_detail
from tracker.research import LOCK_FILE
from tracker.snapshot import SNAPSHOT_FILE

BASE = "http://127.0.0.1:8501"
H = {"X-StockTracker": "1"}
EVIL = {"Origin": "https://evil.example"}
CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)
CYCLE = {"ran": True, "saved": True, "message": "ok"}
TICKERS = {"UPCO", "DOWNCO", "NEWCO", "LEVX"}


def ok(symbol):
    return 60, "Xyz Corp"


def none(symbol):
    return 0, ""


def strict(response):
    """The response's JSON body, which must be strict JSON: no NaN or infinity, which the browser can't parse."""
    assert response.is_json

    def refuse(constant):
        raise AssertionError(f"not strict JSON: {constant}")

    return json.loads(response.data, parse_constant=refuse)


class Served:
    """create_app's test client with fakes for the cycle and the research launch, which record their calls."""

    def __init__(self, **overrides):
        self.cycles = []
        self.launches = []
        app = server.create_app(run_cycle=self._cycle, launch_research=self._launch, **{"lookup": ok, **overrides})
        self.client = app.test_client()

    def _cycle(self, **kwargs):
        self.cycles.append(kwargs)
        return dict(CYCLE)

    def _launch(self):
        self.launches.append(True)

    def get(self, path, base=BASE, **kwargs):
        return self.client.get(path, base_url=base, **kwargs)

    def post(self, path, headers=H, base=BASE, **kwargs):
        return self.client.post(path, base_url=base, headers=headers, **kwargs)

    def delete(self, path, headers=H, base=BASE, **kwargs):
        return self.client.delete(path, base_url=base, headers=headers, **kwargs)


@pytest.fixture
def snap(home):
    """The home with a snapshot of the fakes taken at FAKE_NOW."""
    assert make_home_snapshot(home, FAKE_NOW)
    return home


# --- Routes ---------------------------------------------------------------------------


def test_page_and_static_are_served(home):
    served = Served()
    page = served.get("/")
    assert page.status_code == 200 and page.mimetype == "text/html"
    static = served.get("/static/index.html")
    assert static.status_code == 200 and static.data == page.data
    assert served.get("/static/../server.py").status_code == 404


def test_every_get_endpoint_answers(snap):
    served = Served(clock=lambda: FAKE_NOW)
    for path in (
        "/api/dashboard", "/api/ticker/UPCO", "/api/news", "/api/news?symbol=UPCO", "/api/accounts",
        "/api/research/status",
    ):
        response = served.get(path)
        assert response.status_code == 200, path
        strict(response)
    assert served.get("/api/dashboard").json["mood"]["mood"] == "Risk-on"
    assert served.get("/api/ticker/UPCO").json["symbol"] == "UPCO"
    assert served.get("/api/news?symbol=UPCO").json["symbol"] == "UPCO"
    assert served.get("/api/news").json["symbol"] is None
    assert served.get("/api/accounts").json["accounts"] == []
    status = served.get("/api/research/status").json
    assert status["is_running"] is False and status["state"] is None


def test_refresh_runs_one_forced_cycle(home):
    served = Served()
    response = served.post("/api/refresh")
    assert response.status_code == 200 and strict(response) == CYCLE
    assert served.cycles == [{"force": True, "wait": True}]


def test_research_starts_once(home):
    served = Served()
    response = served.post("/api/research")
    assert response.status_code == 202 and strict(response) == {"started": True}
    assert served.launches == [True]
    (home / "data" / LOCK_FILE).write_text("held", encoding="utf-8")  # a run holds a fresh lock
    response = served.post("/api/research")
    assert response.status_code == 409 and strict(response) == {"error": "Research is already running"}
    assert served.launches == [True]
    assert served.get("/api/research/status").json["is_running"] is True


def test_add_and_remove_ticker(home):
    served = Served()
    response = served.post("/api/watchlist", json={"symbol": "xyz", "kind": "stock"})
    assert response.status_code == 201 and strict(response) == {"added": "XYZ"}
    assert load_settings().by_symbol("XYZ").name == "Xyz Corp"
    assert served.cycles == [{"force": True, "wait": True}]

    response = served.delete("/api/watchlist/XYZ")
    assert response.status_code == 200 and strict(response) == {"removed": "XYZ"}
    assert "XYZ" not in [t.symbol for t in load_settings().tickers]
    assert served.cycles[-1] == {"wait": True}

    response = served.delete("/api/watchlist/XYZ")
    assert response.status_code == 404 and strict(response) == {"error": "XYZ is not on the watchlist"}
    assert len(served.cycles) == 2


def test_add_ticker_errors_are_400_with_the_message(home):
    watchlist = home / "watchlist.toml"
    before = watchlist.read_bytes()
    served = Served(lookup=none)
    for body, message in (
        ({"symbol": "xyz", "kind": "stock"}, "Yahoo has no data for XYZ"),
        ({"symbol": "LEV", "kind": "leveraged"}, "Yahoo has no data for LEV"),  # tracks is asked only after Yahoo
        ({"symbol": "UPCO", "kind": "stock", "tracks": ""}, "UPCO is already on the watchlist"),
        ({"symbol": 7, "kind": "stock"}, "Enter a ticker symbol, such as MU"),
        ({"symbol": "XYZ"}, "Kind must be stock, etf or leveraged"),
    ):
        response = served.post("/api/watchlist", json=body)
        assert response.status_code == 400 and strict(response) == {"error": message}, body
    for raw in ({"data": "not json", "content_type": "text/plain"}, {"json": ["XYZ", "stock"]}):
        response = served.post("/api/watchlist", **raw)
        assert response.status_code == 400 and strict(response) == {"error": server.BODY_HELP}
    assert served.cycles == []
    assert watchlist.read_bytes() == before


# --- Security ---------------------------------------------------------------------------


@pytest.mark.parametrize("base", ["http://evil.example:8501", "http://127.0.0.1:9999", "http://127.0.0.1"])
def test_wrong_host_is_rejected(home, base):
    served = Served()
    for response in (
        served.get("/", base=base),
        served.get("/api/dashboard", base=base),
        served.post("/api/refresh", base=base),
        served.delete("/api/watchlist/UPCO", base=base),
    ):
        assert response.status_code == 403 and strict(response) == {"error": server.WRONG_HOST}
    assert served.cycles == []
    assert "UPCO" in [t.symbol for t in load_settings().tickers]


def test_localhost_host_is_accepted(home):
    served = Served()
    base = "http://localhost:8501"
    assert served.get("/", base=base).status_code == 200
    assert served.get("/api/research/status", base=base).status_code == 200
    response = served.post("/api/refresh", base=base, headers={**H, "Origin": "http://localhost:8501"})
    assert response.status_code == 200 and len(served.cycles) == 1


def test_post_without_the_custom_header_is_rejected(home):
    served = Served()
    for headers in ({}, {"X-StockTracker": "0"}, {"X-StockTracker": ""}):
        for path in ("/api/refresh", "/api/research"):
            response = served.post(path, headers=headers)
            assert response.status_code == 403 and strict(response) == {"error": server.HEADER_MISSING}
        response = served.post("/api/watchlist", headers=headers, json={"symbol": "XYZ", "kind": "stock"})
        assert response.status_code == 403
    assert served.cycles == [] and served.launches == []
    assert "XYZ" not in [t.symbol for t in load_settings().tickers]


def test_foreign_origin_is_rejected(home):
    served = Served()
    for origin in ("https://evil.example", "null", "https://127.0.0.1:8501", "http://127.0.0.1:8501.evil.example"):
        response = served.post("/api/refresh", headers={**H, "Origin": origin})
        assert response.status_code == 403 and strict(response) == {"error": server.FOREIGN_ORIGIN}, origin
    assert served.cycles == []
    for headers in ({**H, "Origin": "http://localhost:8501"}, {**H, "Origin": "http://127.0.0.1:8501"}, H):
        assert served.post("/api/refresh", headers=headers).status_code == 200
    assert len(served.cycles) == 3


def test_delete_needs_the_header_too(home):
    watchlist = home / "watchlist.toml"
    before = watchlist.read_bytes()
    served = Served()
    response = served.delete("/api/watchlist/UPCO", headers={})
    assert response.status_code == 403 and strict(response) == {"error": server.HEADER_MISSING}
    response = served.delete("/api/watchlist/UPCO", headers={**H, **EVIL})
    assert response.status_code == 403 and strict(response) == {"error": server.FOREIGN_ORIGIN}
    assert watchlist.read_bytes() == before and served.cycles == []


def test_no_cors_headers_are_sent(home):
    served = Served()
    preflight = {**EVIL, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "X-StockTracker"}
    responses = [
        served.get("/", headers=EVIL),
        served.get("/api/research/status", headers=EVIL),
        served.post("/api/refresh"),
        served.post("/api/refresh", headers={**H, **EVIL}),
        served.get("/api/dashboard", base="http://evil.example:8501", headers=EVIL),
        served.client.options("/api/refresh", base_url=BASE, headers=preflight),
        served.client.options("/api/watchlist/UPCO", base_url=BASE, headers=preflight),
    ]
    for response in responses:
        assert [name for name in response.headers.keys() if name.lower().startswith("access-control-")] == []
    assert len(served.cycles) == 1  # only the plain POST; a preflight runs nothing


def test_security_headers(home):
    served = Served()
    for response in (
        served.get("/"),
        served.get("/api/research/status"),
        served.get("/api/dashboard", base="http://evil.example:8501"),
    ):
        assert response.headers["Content-Security-Policy"] == CSP
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Referrer-Policy"] == "no-referrer"
    assert served.get("/api/research/status").headers["Cache-Control"] == "no-store"
    assert served.get("/api/dashboard", base="http://evil.example:8501").headers["Cache-Control"] == "no-store"


def test_symbol_input_is_validated(home):
    watchlist = home / "watchlist.toml"
    before = watchlist.read_bytes()
    served = Served()
    bad = [served.get(f"/api/ticker/{symbol}") for symbol in ("a$b", "upco", "TOOLONGSYMBOL", "1ABC", "UPCO%0A")]
    bad += [served.get("/api/news", query_string={"symbol": symbol}) for symbol in ("<script>", "upco", "")]
    bad += [served.delete(f"/api/watchlist/{symbol}") for symbol in ("a$b", "upco")]
    for response in bad:
        assert response.status_code == 400 and strict(response) == {"error": "bad symbol"}, response.request.url
    response = served.get("/api/ticker/ZZZZ")
    assert response.status_code == 404 and strict(response) == {"error": "unknown symbol"}
    for path in ("/api/ticker/..%2Fx", "/api/ticker/..%2F..%2Fwatchlist.toml", "/api/ticker/%2E%2E"):
        assert served.get(path).status_code in (400, 404), path
    assert served.delete("/api/watchlist/..%2Fwatchlist.toml").status_code in (400, 404)
    assert watchlist.read_bytes() == before and served.cycles == []


# --- Caching and errors -----------------------------------------------------------------


def test_dashboard_is_cached_until_a_file_changes(snap, monkeypatch):
    builds = []
    real = payloads.dashboard
    monkeypatch.setattr(payloads, "dashboard", lambda now: builds.append(now) or real(now))
    clock = [FAKE_NOW]
    served = Served(clock=lambda: clock[0])

    def fetch():
        response = served.get("/api/dashboard")
        assert response.status_code == 200
        return strict(response)

    first = fetch()
    assert fetch() == first and len(builds) == 1

    snapshot = snap / "data" / SNAPSHOT_FILE
    later = FAKE_NOW.timestamp() + 60
    os.utime(snapshot, (later, later))
    fetch()
    assert len(builds) == 2

    clock[0] = FAKE_NOW + timedelta(seconds=59)  # the same minute
    fetch()
    assert len(builds) == 2
    clock[0] = FAKE_NOW + timedelta(seconds=60)  # the next minute: the session, banner and ages move on
    assert fetch()["now"] == clock[0].isoformat()
    assert len(builds) == 3

    # accounts.db runs in WAL mode: a commit lands in accounts.db-wal and leaves the main file alone.
    conn = connect()
    try:
        fetch()
        assert len(builds) == 4  # the database appeared
        db = snap / "data" / DB_FILE
        main_file = (db.stat().st_mtime_ns, db.stat().st_size)
        assert ensure_started(conn, FAKE_NOW)
        assert (db.stat().st_mtime_ns, db.stat().st_size) == main_file
        assert fetch()["accounts"] != [] and len(builds) == 5
    finally:
        conn.close()


def test_sparklines_are_reused_until_the_snapshot_changes(snap, monkeypatch):
    sparked = []
    real = payloads._spark
    monkeypatch.setattr(payloads, "_spark", lambda loaded, symbol: sparked.append(symbol) or real(loaded, symbol))
    clock = [FAKE_NOW]
    served = Served(clock=lambda: clock[0])
    first = served.get("/api/dashboard").json
    assert sorted(sparked) == sorted(TICKERS)

    clock[0] = FAKE_NOW + timedelta(minutes=1)  # built again for the new minute, with the same sparklines
    second = served.get("/api/dashboard").json
    assert second["now"] != first["now"] and second["sparks"] == first["sparks"]
    assert len(sparked) == len(TICKERS)

    later = FAKE_NOW.timestamp() + 60
    os.utime(snap / "data" / SNAPSHOT_FILE, (later, later))  # a new snapshot
    served.get("/api/dashboard")
    assert len(sparked) == 2 * len(TICKERS)


def test_errors_are_json_not_tracebacks(home, monkeypatch):
    def boom(now):
        raise RuntimeError("boom")

    monkeypatch.setattr(payloads, "dashboard", boom)
    served = Served()
    response = served.get("/api/dashboard")
    assert response.status_code == 500 and strict(response) == {"error": "RuntimeError: boom"}
    assert b"Traceback" not in response.data
    logged = (home / "logs" / "server.log").read_text(encoding="utf-8")
    assert "GET /api/dashboard failed" in logged and "RuntimeError: boom" in logged and "Traceback" in logged

    (home / "data" / DB_FILE).write_bytes(b"not a database" * 100)  # a corrupt accounts.db: the tab says so
    response = served.get("/api/accounts")
    assert response.status_code == 200 and strict(response)["accounts"] == []
    assert strict(response)["error"].startswith("The accounts database can't be read: ")

    missing = served.get("/api/nothing-here")
    assert missing.status_code == 404 and strict(missing) == {"error": "Not Found"}
    wrong_method = served.get("/api/refresh")
    assert wrong_method.status_code == 405 and strict(wrong_method) == {"error": "Method Not Allowed"}
    assert "POST" in wrong_method.headers["Allow"]


# --- Starting the server ----------------------------------------------------------------


def test_main_binds_the_local_port_and_starts_the_loop(home, monkeypatch):
    started, served, startups = [], [], []
    monkeypatch.setattr(loop, "start", lambda: started.append(True))
    monkeypatch.setattr(startup, "start", lambda **kwargs: startups.append(kwargs))
    monkeypatch.setattr(Flask, "run", lambda self, **kwargs: served.append(kwargs))
    monkeypatch.setattr(server, "port_is_free", lambda host, port: True)
    Served()
    assert started == [] and startups == []  # making the app never starts the loop or startup: only main does
    assert server.main([]) == 0
    assert started == [True]
    assert startups == [{"browser": True, "catch_up_research": True}]
    assert served == [{"host": "127.0.0.1", "port": 8501, "threaded": True, "debug": False, "use_reloader": False}]
    assert server.main(["--no-loop", "--no-browser"]) == 0
    assert started == [True] and len(served) == 2 and served[1] == served[0]
    assert startups[1] == {"browser": False, "catch_up_research": False}
    assert server.main(["--no-loop"]) == 0
    assert startups[2] == {"browser": True, "catch_up_research": False}
    logged = (home / "logs" / "server.log").read_text(encoding="utf-8")
    assert "http://127.0.0.1:8501, market loop on" in logged and "market loop off" in logged


def test_main_keeps_request_lines_out_of_the_console_log(home, monkeypatch):
    werkzeug = logging.getLogger("werkzeug")
    before, levels = werkzeug.level, []
    monkeypatch.setattr(loop, "start", lambda: None)
    monkeypatch.setattr(startup, "start", lambda **kwargs: None)
    monkeypatch.setattr(Flask, "run", lambda self, **kwargs: levels.append(werkzeug.level))
    monkeypatch.setattr(server, "port_is_free", lambda host, port: True)
    werkzeug.setLevel(logging.INFO)  # as Werkzeug sets it for its request lines
    try:
        assert server.main(["--no-loop", "--no-browser"]) == 0
    finally:
        werkzeug.setLevel(before)
    assert levels == [logging.WARNING]


def test_main_exits_when_the_port_is_taken(home, monkeypatch, capsys):
    started = []
    monkeypatch.setattr(loop, "start", lambda: started.append(True))
    monkeypatch.setattr(startup, "start", lambda **kwargs: started.append(kwargs))
    monkeypatch.setattr(Flask, "run", lambda self, **kwargs: pytest.fail("the server must not start"))
    monkeypatch.setattr(server, "port_is_free", lambda host, port: False)
    assert server.main([]) == 1
    assert capsys.readouterr().err.strip() == "Port 8501 is already in use; is the tracker already running?"
    assert started == []


@pytest.mark.parametrize("shared", [False, True])
def test_port_check_sees_a_listening_socket(shared):
    with socket.socket() as taken:
        if shared:  # as Werkzeug's server binds: on Windows, a plain second bind would succeed beside it
            taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert server.port_is_free("127.0.0.1", port) is False
    assert server.port_is_free("127.0.0.1", port) is True


# --- The demo home ----------------------------------------------------------------------


def test_demo_home_carries_hostile_text(tmp_path, monkeypatch):
    demo_home.build(tmp_path)
    monkeypatch.setenv("STOCKTRACKER_HOME", str(tmp_path))
    markdown = dashboard(FAKE_NOW)["analysis"]["markdown"]
    assert "<script>alert(1)</script>" in markdown and "[click](javascript:alert(1))" in markdown
    assert "<img src=x onerror=alert(1)>" in ticker_detail("UPCO", FAKE_NOW)["notes"]["trend"]

    rows = news(None, FAKE_NOW)["rows"]
    titles = [row["title"] for row in rows]
    assert "<img src=x onerror=alert(1)> Upco soars" in titles
    assert not any(row["url"].startswith("javascript:") for row in rows)
    assert [row["url"] for row in rows if row["title"] == demo_home.JAVASCRIPT_TITLE] == [""]

    payload = accounts_payload(FAKE_NOW)
    assert [account["name"] for account in payload["accounts"]] == ["rules", "claude"]
    for account in payload["accounts"]:
        assert account["positions"] and account["orders"] and account["trades"] and account["rejected"]
    reasons = [p["entry_reason"] for account in payload["accounts"] for p in account["positions"]]
    assert "<b>bold</b> reason" in reasons
    equity = payload["equity"]
    assert 35 <= len(equity) <= 45 and len({point["t"][:10] for point in equity}) == 2
    assert sum(point["gap_before"] for point in equity) == 1

    panel = dashboard(FAKE_NOW)["dip_panel"]  # a dip buy with a valid plan and one that is a skip (A21)
    assert [(row["symbol"], row["status"], row["tag"]) for row in panel] == [
        ("DOWNCO", "ok", "against the trend"), ("UPCO", "skip", "against the trend"),
    ]
    detail = ticker_detail("DOWNCO", FAKE_NOW)
    assert detail["dip_plan"]["status"] == "ok" and detail["dip_breakdown"]["qualifies"]
    assert all(check["ok"] for check in detail["dip_breakdown"]["checks"])

    with pytest.raises(FileExistsError):  # never over a home that holds anything, such as the real one
        demo_home.build(tmp_path)


# --- Auto switches: /api/settings -----------------------------------------------------------------------------


def _flags(body):
    return {key: body[key] for key in ("auto_research", "auto_refresh")}


def test_settings_default_to_on_and_save_partially(home):
    served = Served()
    response = served.get("/api/settings")
    assert response.status_code == 200 and _flags(strict(response)) == {"auto_research": True, "auto_refresh": True}
    response = served.post("/api/settings", json={"auto_refresh": False})
    assert response.status_code == 200 and _flags(strict(response)) == {"auto_research": True, "auto_refresh": False}
    assert _flags(served.get("/api/settings").json) == {"auto_research": True, "auto_refresh": False}
    response = served.post("/api/settings", json={"auto_research": False, "auto_refresh": True})
    assert _flags(strict(response)) == {"auto_research": False, "auto_refresh": True}
    saved = json.loads((home / "data" / "settings.json").read_text(encoding="utf-8"))
    assert saved == {"auto_research": False, "auto_refresh": True, "wake_for_market": False}
    assert served.cycles == [] and served.launches == []


@pytest.mark.parametrize(
    "body",
    [
        "", "true", "[]", "{}", '{"auto_research": 1}', '{"auto_refresh": "false"}', '{"auto_research": null}',
        '{"other": true}', '{"auto_research": true, "extra": false}', "not json",
    ],
)
def test_settings_input_is_validated(home, body):
    served = Served()
    response = served.post("/api/settings", data=body, content_type="application/json")
    assert response.status_code == 400 and "error" in strict(response)
    assert not (home / "data" / "settings.json").exists()


def test_settings_go_through_the_security_checks(home):
    served = Served()
    body = {"auto_research": False}
    response = served.post("/api/settings", headers={}, json=body)
    assert response.status_code == 403 and strict(response) == {"error": server.HEADER_MISSING}
    response = served.post("/api/settings", headers={**H, **EVIL}, json=body)
    assert response.status_code == 403 and strict(response) == {"error": server.FOREIGN_ORIGIN}
    response = served.post("/api/settings", base="http://evil.example:8501", json=body)
    assert response.status_code == 403 and strict(response) == {"error": server.WRONG_HOST}
    assert served.get("/api/settings", base="http://evil.example:8501").status_code == 403
    assert not (home / "data" / "settings.json").exists()


def test_dashboard_shows_the_switches_and_follows_a_change(home):
    served = Served(clock=lambda: FAKE_NOW)
    assert _flags(served.get("/api/dashboard").json["settings"]) == {"auto_research": True, "auto_refresh": True}
    served.post("/api/settings", json={"auto_refresh": False})
    assert _flags(served.get("/api/dashboard").json["settings"]) == {"auto_research": True, "auto_refresh": False}


def test_refresh_now_still_runs_with_auto_refresh_off(home):
    served = Served()
    served.post("/api/settings", json={"auto_refresh": False})
    assert served.post("/api/refresh").status_code == 200
    assert served.cycles == [{"force": True, "wait": True}]


def test_settings_carry_the_research_model(home):
    served = Served()
    assert served.get("/api/settings").json["research_model"] == load_settings().research_model
    response = served.post("/api/settings", json={"research_model": "claude-haiku-5-5"})
    assert response.status_code == 200 and strict(response)["research_model"] == "claude-haiku-5-5"
    assert served.get("/api/settings").json["research_model"] == "claude-haiku-5-5"
    models = served.get("/api/settings").json["models"]
    assert [m["id"] for m in models] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]


@pytest.mark.parametrize("model", ["two words", "-x", "", 5, None, "claude-opus-5-5 --x"])
def test_settings_reject_unknown_models(home, model):
    served = Served()
    response = served.post("/api/settings", json={"research_model": model})
    assert response.status_code == 400 and "error" in strict(response)
    assert not (home / "data" / "settings.json").exists()

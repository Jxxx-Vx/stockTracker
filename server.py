"""The stock tracker's local web server (addendum A4): the page, its JSON API and the market loop.

    python server.py [--no-loop] [--no-browser]

At start it opens the page in the default browser once it answers, and with the market loop on it catches up a
missed morning research run (tracker.startup).

It listens on 127.0.0.1:8501 only. It changes state (refreshes, research runs, the watchlist), so a website
open in the same browser must not be able to drive it:
- every request's Host must be 127.0.0.1:8501 or localhost:8501, which defeats DNS rebinding;
- POST and DELETE must carry `X-StockTracker: 1`, which a cross-site form can't send and a cross-site fetch can
  only send after a CORS preflight, which fails because no Access-Control-* header is ever sent;
- POST and DELETE with an Origin other than the page's own are refused.
Every API answer is JSON, errors included: never a traceback or Flask's debug page. Server errors are logged to
logs/server.log.
"""

import argparse
import json
import logging
import re
import socket
import sys
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, Response, request
from werkzeug.exceptions import HTTPException

import tracker.dashboard as payloads
from tracker import accounts, journal, loop, personas, research, settings, startup, traders_view, wake, watchlist_edit
from tracker.config import REQUEST_HEADER, SERVER_HOST, SERVER_PORT, Paths, paths
from tracker.snapshot import FETCH_STATUS_FILE, SNAPSHOT_FILE

log = logging.getLogger("tracker.server")  # under "tracker", so loop.server_logging() sends it to logs/server.log

WEB = Path(__file__).resolve().parent / "web"
ALLOWED_HOSTS = (f"{SERVER_HOST}:{SERVER_PORT}", f"localhost:{SERVER_PORT}")
ALLOWED_ORIGINS = tuple(f"http://{host}" for host in ALLOWED_HOSTS)
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")  # every other method needs the header and a local origin
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)
WRONG_HOST = f"This server only answers at http://{ALLOWED_HOSTS[0]} or http://{ALLOWED_HOSTS[1]}"
HEADER_MISSING = f"Missing the {REQUEST_HEADER}: 1 header"
FOREIGN_ORIGIN = "Requests from other websites are refused"
BAD_SYMBOL = "bad symbol"
BODY_HELP = "Send a JSON object with symbol, kind and tracks"
PORT_IN_USE = f"Port {SERVER_PORT} is already in use; is the tracker already running?"
# What /api/dashboard is built from, under the data folder. accounts.db runs in WAL mode, where a commit lands in
# accounts.db-wal and the main file changes only at a checkpoint, so both count.
DASHBOARD_DATA_FILES = (
    SNAPSHOT_FILE,
    FETCH_STATUS_FILE,
    research.STATUS_FILE,
    research.LOCK_FILE,
    accounts.DB_FILE,
    f"{accounts.DB_FILE}-wal",
    research.EVENTS_FILE,
    settings.SETTINGS_FILE,
)

_SYMBOL = re.compile(watchlist_edit.SYMBOL_PATTERN)
BAD_TRADER = "bad trader id"
BAD_JOURNAL_ID = "bad journal entry id"
COMPARE_HELP = "Compare takes 2 to 4 different trader ids: ?ids=a,b"
COMPARE_MIN, COMPARE_MAX = 2, 4
# What /api/traders is built from: the personas, the accounts database and the snapshot's prices.
TRADERS_DATA_FILES = (accounts.DB_FILE, f"{accounts.DB_FILE}-wal", SNAPSHOT_FILE)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _dumps(body) -> str:
    """Strict JSON: NaN or infinity would break the browser's parser, so they raise here (the answer is a 500)."""
    return json.dumps(body, allow_nan=False, ensure_ascii=False)


def _json(body, status: int = 200) -> Response:
    return Response(_dumps(body), status=status, mimetype="application/json")


def _error(message: str, status: int) -> Response:
    return _json({"error": message}, status)


def _refusal() -> str | None:
    """Why the security checks refuse this request (A4), or None when they let it through."""
    if request.headers.get("Host") not in ALLOWED_HOSTS:
        return WRONG_HOST
    if request.method in SAFE_METHODS:
        return None
    if request.headers.get(REQUEST_HEADER) != "1":
        return HEADER_MISSING
    origin = request.headers.get("Origin")
    if origin is not None and origin not in ALLOWED_ORIGINS:
        return FOREIGN_ORIGIN
    return None


def _is_symbol(text: str) -> bool:
    return _SYMBOL.fullmatch(text) is not None


def _text(body: dict, key: str) -> str:
    """A string field of a JSON body; anything else counts as not given."""
    value = body.get(key)
    return value if isinstance(value, str) else ""


def _dashboard_files(p: Paths) -> list[Path]:
    return [p.watchlist, p.events, p.analysis, *(p.data / name for name in DASHBOARD_DATA_FILES)]


def _traders_files(p: Paths) -> list[Path]:
    return [p.home / personas.FILE, *(p.data / name for name in TRADERS_DATA_FILES)]


class _TradersCache:
    """The /api/traders body, built again only when personas.toml, the accounts or the snapshot change, or the
    minute turns (its "today" and week boundaries move with the clock)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._key: tuple | None = None
        self._body = ""

    def body(self, now: datetime) -> str:
        stamps = payloads.file_stamps(_traders_files(paths()))
        key = (stamps, now.replace(second=0, microsecond=0))
        with self._lock:
            if key != self._key:
                self._body = _dumps(traders_view.traders_payload(now))
                self._key = key
            return self._body


class _DashboardCache:
    """The /api/dashboard body, built again only when one of the files it comes from changes or the minute turns,
    which keeps its time-dependent parts (the session, the banner, ages, is_running) at most a minute old."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._key: tuple | None = None
        self._body = ""

    def body(self, now: datetime) -> str:
        stamps = payloads.file_stamps(_dashboard_files(paths()))  # before the build, so it is never older
        key = (stamps, now.replace(second=0, microsecond=0))
        with self._lock:
            if key != self._key:
                self._body = _dumps(payloads.dashboard(now))
                self._key = key
            return self._body


def create_app(
    *,
    run_cycle: Callable[..., dict] = loop.cycle,
    launch_research: Callable[[], None] = research.launch_background,
    lookup: Callable[[str], tuple[int, str]] = watchlist_edit.yahoo_lookup,
    clock: Callable[[], datetime] = _utc_now,
) -> Flask:
    """The Flask app: the page from web/, the API and the security checks. It never starts the market loop:
    only `main` does, so a test's app can't leave a loop running against the real project folder."""
    app = Flask(__name__, static_folder=str(WEB), static_url_path="/static")
    cache = _DashboardCache()
    traders_cache = _TradersCache()

    @app.before_request
    def check_request():
        refusal = _refusal()
        return None if refusal is None else _error(refusal, 403)

    @app.after_request
    def add_security_headers(response: Response) -> Response:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException) -> Response:
        response = exc.get_response()  # keeps headers such as a 405's Allow
        response.set_data(_dumps({"error": exc.name}))
        response.mimetype = "application/json"
        return response

    @app.errorhandler(Exception)
    def server_error(exc: Exception) -> Response:
        with loop.server_logging():
            log.error("%s %s failed", request.method, request.path, exc_info=exc)
        return _error(f"{type(exc).__name__}: {exc}", 500)

    @app.get("/")
    def page():
        return app.send_static_file("index.html")

    @app.get("/api/dashboard")
    def dashboard():
        return Response(cache.body(clock()), mimetype="application/json")

    @app.get("/api/ticker/<symbol>")
    def ticker(symbol: str):
        if not _is_symbol(symbol):
            return _error(BAD_SYMBOL, 400)
        detail = payloads.ticker_detail(symbol, clock())
        return _error("unknown symbol", 404) if detail is None else _json(detail)

    @app.get("/api/news")
    def news():
        symbol = request.args.get("symbol")
        if symbol is not None and not _is_symbol(symbol):
            return _error(BAD_SYMBOL, 400)
        return _json(payloads.news(symbol, clock()))

    @app.get("/api/accounts")
    def accounts_tab():
        return _json(payloads.accounts_payload(clock()))

    @app.get("/api/traders")
    def traders():
        return Response(traders_cache.body(clock()), mimetype="application/json")

    @app.get("/api/traders/compare")
    def compare_traders():
        ids = [part for part in (request.args.get("ids") or "").split(",") if part]
        if not (COMPARE_MIN <= len(ids) <= COMPARE_MAX) or len(set(ids)) != len(ids):
            return _error(COMPARE_HELP, 400)
        if not all(personas.ID_PATTERN.fullmatch(i) for i in ids):
            return _error(BAD_TRADER, 400)
        body = traders_view.compare_payload(ids, clock())
        return _error("unknown trader", 404) if body is None else _json(body)

    @app.get("/api/traders/<ident>")
    def trader(ident: str):
        if personas.ID_PATTERN.fullmatch(ident) is None:
            return _error(BAD_TRADER, 400)
        body = traders_view.trader_payload(ident, clock())
        return _error("unknown trader", 404) if body is None else _json(body)

    @app.get("/api/journal")
    def journal_list():
        return _json(journal.list_payload(paths().data))

    @app.get("/api/journal/ticker/<symbol>")
    def journal_ticker(symbol: str):
        if not _is_symbol(symbol):
            return _error(BAD_SYMBOL, 400)
        return _json(journal.ticker_payload(paths().data, symbol))

    @app.get("/api/journal/<ident>")
    def journal_entry(ident: str):
        if journal.ID_PATTERN.fullmatch(ident) is None:
            return _error(BAD_JOURNAL_ID, 400)
        entry = journal.entry_payload(paths().data, ident)
        return _error("unknown journal entry", 404) if entry is None else _json(entry)

    @app.post("/api/refresh")
    def refresh():
        return _json(run_cycle(force=True, wait=True))  # waits for a running cycle, never overlaps it

    @app.post("/api/research")
    def start_research():
        if research.is_running(paths().data, clock()):
            return _error("Research is already running", 409)
        launch_research()
        return _json({"started": True}, 202)

    @app.get("/api/research/status")
    def research_status():
        data = paths().data
        return _json(research.read_status(data) | {"is_running": research.is_running(data, clock())})

    @app.get("/api/settings")
    def get_settings():
        return _json(payloads.settings_payload())

    @app.post("/api/settings")
    def change_settings():
        body = request.get_json(silent=True)
        problem = settings.validate(body)
        if problem is not None:
            return _error(problem, 400)
        settings.save(body)
        with loop.server_logging():
            log.info("settings changed: %s", _dumps(body))
        if "wake_for_market" in body:
            ok, message = wake.sync_task(body["wake_for_market"])
            with loop.server_logging():
                log.info("wake: %s", message)
            if not ok:
                if body["wake_for_market"]:
                    settings.save({"wake_for_market": False})
                return _error(message, 500)
        return _json(payloads.settings_payload())

    @app.post("/api/watchlist")
    def add_ticker():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _error(BODY_HELP, 400)
        try:
            added = watchlist_edit.add_ticker(
                paths().watchlist, _text(body, "symbol"), _text(body, "kind"), _text(body, "tracks"), lookup=lookup
            )
        except watchlist_edit.WatchlistError as exc:
            return _error(str(exc), 400)
        run_cycle(force=True, wait=True)
        return _json({"added": added.symbol}, 201)

    @app.delete("/api/watchlist/<symbol>")
    def remove_ticker(symbol: str):
        if not _is_symbol(symbol):
            return _error(BAD_SYMBOL, 400)
        try:
            watchlist_edit.remove_ticker(paths().watchlist, symbol)
        except KeyError:
            return _error(f"{symbol} is not on the watchlist", 404)
        except watchlist_edit.WatchlistError as exc:
            return _error(str(exc), 400)
        run_cycle(wait=True)
        return _json({"removed": symbol})

    return app


def port_is_free(host: str, port: int) -> bool:
    """Whether nothing is bound to host:port.

    On Windows the probe asks for the port exclusively: Werkzeug's server allows address sharing, so a plain
    bind would succeed beside a tracker that is already running.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:  # elsewhere, connections left in TIME_WAIT by the last run don't count as in use
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve the stock tracker's page and run its market loop.")
    parser.add_argument(
        "--no-loop", action="store_true", help="serve the page without the market loop or the research catch-up"
    )
    parser.add_argument("--no-browser", action="store_true", help="don't open the page in the browser")
    args = parser.parse_args(argv)
    if not port_is_free(SERVER_HOST, SERVER_PORT):
        print(PORT_IN_USE, file=sys.stderr)
        return 1
    app = create_app()
    if not args.no_loop:
        loop.start()
    with loop.server_logging():
        log.info("server: http://%s, market loop %s", ALLOWED_HOSTS[0], "off" if args.no_loop else "on")
    startup.start(browser=not args.no_browser, catch_up_research=not args.no_loop)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # no line per request in server-console.log
    app.run(host=SERVER_HOST, port=SERVER_PORT, threaded=True, debug=False, use_reloader=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())

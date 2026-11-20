"""The research journal (tracker/journal.py): every research run kept for good with its analysis, leans, orders and
mood; the backfill from the logs (scripts/backfill_journal.py); and its read-only API."""

import importlib.util
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import server
from tests.conftest import FIXTURES
from tests.fakes import make_home_snapshot
from tracker import journal, research
from tracker.accounts import DB_FILE, connect
from tracker.config import paths
from tracker.market import ET, PT
from tracker.research import run_research
from tracker.snapshot import load_snapshot

NOW = datetime(2026, 11, 19, 5, 45, tzinfo=PT)
GOOD = (FIXTURES / "analysis_good.md").read_text(encoding="utf-8")
OLD = "## Big picture\n\nThe old analysis.\n"
OK_STDOUT = '{"total_cost_usd": 1.23, "is_error": false, "result": "ok"}'
ORDERS = json.dumps([
    {"symbol": "UPCO", "action": "buy", "style": "trend", "order": "market", "stop": 1, "expires": "gtc",
     "reason": "r"},
    {"symbol": "NOPE", "action": "buy"},
])
BASE = "http://127.0.0.1:8501"
H = {"X-StockTracker": "1"}
SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


@pytest.fixture
def home(home):
    """The test home with the research settings the run expects and an analysis already in place."""
    watchlist = home / "watchlist.toml"
    text = watchlist.read_text(encoding="utf-8").replace('model = "test-model"', 'model = "claude-opus-5-5"')
    watchlist.write_text(text.replace("timeout_minutes = 5", "timeout_minutes = 20"), encoding="utf-8")
    (home / "analysis.md").write_text(OLD, encoding="utf-8")
    return home


@pytest.fixture(autouse=True)
def no_refresh(monkeypatch):
    monkeypatch.setitem(research.run_research.__kwdefaults__, "refresh", lambda **kwargs: False)


def now():
    return NOW


def writing_runner(analysis, orders=None, result=(0, OK_STDOUT, "")):
    def runner(cmd, prompt, cwd, timeout_s):
        (cwd / "data" / "analysis.next.md").write_text(analysis, encoding="utf-8")
        if orders is not None:
            (cwd / "data" / "orders.next.json").write_text(orders, encoding="utf-8")
        return result

    return runner


def journal_files(home):
    folder = home / "data" / journal.JOURNAL_DIR
    return sorted(folder.iterdir()) if folder.exists() else []


def only_entry(home):
    files = journal_files(home)
    assert len(files) == 1, files
    return json.loads(files[0].read_text(encoding="utf-8"))


def analysis_with(leans: dict[str, str], big="Stocks fell hard today. More to come.") -> str:
    """A small analysis whose ticker notes state the given "My entry" lines."""
    notes = "\n\n".join(f"### {symbol}\n\n**Verdict**\n\nFair.\n\n**My entry**\n\n{line}" for symbol, line in leans.items())
    return f"## Big picture\n\n*Written today.*\n\n{big}\n\n## Day-trade notes for today\n\nNone.\n\n## Ticker notes\n\n{notes}\n"


def status_for(started: datetime, state="done", **more) -> dict:
    return {
        "state": state, "started_at": started.isoformat(), "finished_at": (started + timedelta(minutes=11)).isoformat(),
        "duration_seconds": 660, "model": "claude-opus-5-5", "cost_usd": 3.07, "message": "analysis updated",
        "log": f"C:\\logs\\research-{started:%Y%m%d-%H%M}.log",
        "orders": {"state": "applied", "message": "0 orders accepted, 0 dropped", "accepted": 0, "dropped": []},
    } | more


# --- Reading Claude's analysis ----------------------------------------------------------------------------------


def test_headline_is_the_first_sentence_of_the_big_picture_not_the_written_line():
    text = ("## Big picture\n\n*Written Friday, November 20, 2026, about 12:40 PM PT.*\n\n"
            "The sell-off got **much** worse in the [afternoon](https://example.com). The S&P fell 3.5%.\n\n"
            "## Stories behind the news\n")
    assert journal.headline(text) == "The sell-off got much worse in the afternoon."
    assert journal.headline(GOOD) == "Chip stocks steadied on Thursday, November 19, 2026 after a rough month."
    assert journal.headline("No headings at all. Second sentence.") == "No headings at all."
    assert journal.headline("") == ""
    assert len(journal.headline("## Big picture\n\n" + "word " * 200)) <= journal.HEADLINE_MAX_CHARS


@pytest.mark.parametrize(("entry", "verdict", "lean"), [
    ("Agree with the rule plan: a pullback to the 50-day at about $985.85, stop $964.88.", "", "Buy"),
    ("I agree with the rule plan: a limit at the 50-day, stop just under it.", "", "Buy"),
    ("Buy at $120 with a stop at $112.", "", "Buy"),
    ("Already held: 289 shares from $345.78, stop $336.00. Keep the stop.", "", "Hold"),
    ("No buy. It becomes a candidate on a close above $634.17 (the rule level).", "", "No buy"),
    ("I agree with the app's skip on the dip plan (reward versus risk 1.24).", "", "No buy"),
    ("No trend buy; it becomes a candidate on a close above $205.35 (the rule level).", "", "No buy"),
    ("Buy only on a close above $60.80, as the rule says.", "", "Wait"),
    ("Agree with the rule: a candidate only on a close above $155.51.", "", "Wait"),
    ("Sell at the open; the thesis broke.", "", "Sell"),
    ("", "Stay away until a new finance chief is named.", "No buy"),
    ("", "Resilience 28 says the market isn't ready. Wait.", "Wait"),
    ("", "", None),
    ("Something unrelated.", "Fair.", None),
])
def test_lean_is_read_from_my_entry_then_the_verdict(entry, verdict, lean):
    assert journal.lean(entry, verdict) == lean


def test_ticker_notes_are_parsed_with_their_lean_verdict_and_entry():
    notes = {n["symbol"]: n for n in journal.parse_notes(GOOD)}
    assert list(notes) == ["UPCO", "DOWNCO", "LEVX"]
    assert notes["UPCO"]["lean"] == "Buy" and notes["UPCO"]["verdict"] == "Buy on a pullback."
    assert notes["UPCO"]["entry"].startswith("I agree with the rule plan")
    assert "**Case for**" in notes["UPCO"]["trend"]
    assert notes["DOWNCO"]["lean"] == "No buy"
    assert notes["LEVX"]["lean"] is None and notes["LEVX"]["trend"] is None and "Silver" in notes["LEVX"]["day"]


def test_mood_comes_from_the_snapshot_or_the_prompt_line():
    meta = {"mood": {"mood": "Risk-off", "line": "Market: Risk-off · VIX 35.2 ▲", "breadth": {"label": "Weak"}}}
    assert journal.mood_of(meta) == {"mood": "Risk-off", "line": "Market: Risk-off · VIX 35.2 ▲", "breadth": "Weak"}
    assert journal.mood_of({"mood": {"mood": "Unknown", "line": "Market: no data"}}) is None
    assert journal.mood_of(None) is None
    assert journal.mood_from_line("Market: Mixed (narrow rally) · S&P …")["mood"] == "Mixed"
    assert journal.mood_from_line("Market session: after") is None


# --- Storing: atomic, never overwritten -------------------------------------------------------------------------


def test_entries_are_never_overwritten(tmp_path):
    entry = journal.build_entry(status_for(NOW), analysis=GOOD)
    first = journal.save_entry(tmp_path, entry)
    before = first.read_bytes()
    second = journal.save_entry(tmp_path, entry | {"message": "another run in the same second"})
    assert first.name == "20261119-054500.json" and second.name == "20261119-054500-2.json"
    assert first.read_bytes() == before
    assert json.loads(second.read_text(encoding="utf-8"))["id"] == "20261119-054500-2"
    assert journal.save_entry(tmp_path, entry, skip_existing=True) is None
    assert {p.name for p in (tmp_path / "journal").iterdir()} == {first.name, second.name}  # no temp files left


def test_an_entry_that_cannot_be_written_leaves_nothing_behind(tmp_path):
    entry = journal.build_entry(status_for(NOW), analysis=GOOD) | {"bad": object()}
    with pytest.raises(TypeError):
        journal.save_entry(tmp_path, entry)
    assert list((tmp_path / "journal").iterdir()) == []


def test_unreadable_files_are_skipped(tmp_path):
    journal.save_entry(tmp_path, journal.build_entry(status_for(NOW), analysis=GOOD))
    (tmp_path / "journal" / "20261118-010101.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "journal" / "notes.json").write_text("[]", encoding="utf-8")
    assert [e["id"] for e in journal.load_entries(tmp_path)] == ["20261119-054500"]


# --- The research run keeps every run ---------------------------------------------------------------------------


def test_a_finished_run_is_kept_with_its_analysis_notes_orders_and_mood(home):
    assert make_home_snapshot(home, NOW)
    meta = load_snapshot(paths().data).meta

    st = run_research(runner=writing_runner(GOOD, orders=ORDERS), claude_path="claude", now=now, session="manual")

    assert st["state"] == "done"
    entry = only_entry(home)
    assert entry["id"] == "20261119-054500" and entry["state"] == "done" and entry["source"] == "run"
    assert (entry["started_at"], entry["finished_at"]) == (st["started_at"], st["finished_at"])
    assert (entry["model"], entry["cost_usd"], entry["duration_seconds"]) == ("claude-opus-5-5", 1.23, 0)
    assert entry["session"] == "manual" and entry["log"] == Path(st["log"]).name
    assert entry["analysis"] == GOOD == (home / "analysis.md").read_text(encoding="utf-8")
    assert entry["headline"].startswith("Chip stocks steadied")
    assert [(n["symbol"], n["lean"]) for n in entry["notes"]] == [("UPCO", "Buy"), ("DOWNCO", "No buy"), ("LEVX", None)]
    orders = entry["orders"]
    assert (orders["state"], orders["accepted"], orders["dropped_count"]) == ("applied", 1, 1)
    assert [o["symbol"] for o in orders["handed"]] == ["UPCO"] and orders["dropped"][0]["reason"] == "unknown symbol"
    assert entry["mood"] == journal.mood_of(meta) and entry["mood"]["mood"]


def test_a_failed_run_gets_a_short_entry_with_its_message(home):
    st = run_research(runner=writing_runner(GOOD.replace("## Ticker notes\n", "")), claude_path="claude", now=now)

    assert st["state"] == "failed"
    entry = only_entry(home)
    assert entry["state"] == "failed" and entry["message"] == st["message"] and "missing heading" in entry["message"]
    assert entry["analysis"] is None and entry["notes"] == [] and entry["headline"] is None
    assert entry["orders"]["message"] == "no orders file was written; previous orders kept"


def test_a_run_that_cannot_reach_claude_is_kept_as_failed(home):
    st = run_research(runner=writing_runner(GOOD, result=(1, "", "boom")), claude_path="claude", now=now)
    assert st["state"] == "failed" and only_entry(home)["message"] == st["message"]


def test_the_run_goes_on_when_the_journal_cannot_be_written(home, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(journal, "save_entry", broken)
    st = run_research(runner=writing_runner(GOOD), claude_path="claude", now=now)

    assert st["state"] == "done" and research.read_status(home / "data") == st
    assert "===== journal error =====" in Path(st["log"]).read_text(encoding="utf-8")
    assert "disk full" in Path(st["log"]).read_text(encoding="utf-8")
    assert not (home / "data" / research.LOCK_FILE).exists()


def test_a_run_turned_away_by_the_lock_is_not_kept(home):
    research.acquire_lock(paths().data / research.LOCK_FILE, NOW)
    st = run_research(runner=writing_runner(GOOD), claude_path="claude", now=now)
    assert st["state"] == "running" and journal_files(home) == []


def test_the_session_reaches_the_run(home, monkeypatch):
    seen = []
    monkeypatch.setattr(research, "run_research", lambda **kwargs: seen.append(kwargs) or {"state": "done", "message": ""})
    research.main(["--session", "catch-up"])
    research.main([])
    assert [kwargs["session"] for kwargs in seen] == ["catch-up", "manual"]
    started = []
    monkeypatch.setattr(research.subprocess, "Popen", lambda cmd, **kwargs: started.append(cmd))
    research.launch_background(session="catch-up")
    assert started[0][1:] == ["-m", "tracker.research", "--session", "catch-up"]


# --- What the page reads ----------------------------------------------------------------------------------------


def _three_runs(data: Path) -> None:
    runs = [
        (NOW, {"AAA": "No buy. Not yet.", "BBB": "Buy at $10.", "CCC": "Buy only on a close above $5."}),
        (NOW + timedelta(hours=5), None),  # failed
        (NOW + timedelta(hours=8), {"AAA": "Buy at $12.", "BBB": "Buy at $10.", "DDD": "Avoid it."}),
    ]
    for started, leans in runs:
        if leans is None:
            status = status_for(started, state="failed", message="timed out after 20 min")
            journal.save_entry(data, journal.build_entry(status, analysis=None))
        else:
            journal.save_entry(data, journal.build_entry(status_for(started), analysis=analysis_with(leans),
                                                         mood={"mood": "Risk-off", "line": "Market: Risk-off", "breadth": None}))


def test_list_payload_summarises_each_run_newest_first(tmp_path):
    _three_runs(tmp_path)
    body = journal.list_payload(tmp_path)
    assert [e["id"] for e in body["entries"]] == ["20261119-134500", "20261119-104500", "20261119-054500"]
    newest, failed, oldest = body["entries"]
    assert newest["headline"] == "Stocks fell hard today." and newest["model_label"] == "Opus 5.5"
    assert newest["tickers"] == [{"symbol": "AAA", "lean": "Buy"}, {"symbol": "BBB", "lean": "Buy"},
                                 {"symbol": "DDD", "lean": "No buy"}]
    assert newest["changes"] == {"changed": 1, "new": 1, "dropped": 1, "total": 3}  # compared with the last finished run
    assert newest["mood"]["mood"] == "Risk-off" and newest["day"] == "2026-11-19"
    assert newest["orders"] == {"accepted": 0, "dropped": 0, "state": "applied"}
    assert failed["state"] == "failed" and failed["message"] == "timed out after 20 min" and failed["tickers"] == []
    assert oldest["changes"] is None
    assert body["count"] == 3 and body["total_cost_usd"] == 9.21
    assert body["tickers"] == [{"symbol": s, "runs": n} for s, n in (("AAA", 2), ("BBB", 2), ("CCC", 1), ("DDD", 1))]


def test_entry_payload_says_what_changed_since_the_previous_finished_run(tmp_path):
    _three_runs(tmp_path)
    entry = journal.entry_payload(tmp_path, "20261119-134500")
    assert entry["analysis"].startswith("## Big picture") and entry["big_picture"] == "Stocks fell hard today. More to come."
    assert entry["previous"]["id"] == "20261119-054500"
    assert (entry["older_id"], entry["newer_id"]) == ("20261119-104500", None)
    assert entry["changes"] == [
        {"symbol": "AAA", "before": "No buy", "after": "Buy", "kind": "changed"},
        {"symbol": "BBB", "before": "Buy", "after": "Buy", "kind": "same"},
        {"symbol": "DDD", "before": None, "after": "No buy", "kind": "new"},
        {"symbol": "CCC", "before": "Wait", "after": None, "kind": "dropped"},
    ]
    assert entry["change_counts"] == {"changed": 1, "new": 1, "dropped": 1, "total": 3}
    assert journal.entry_payload(tmp_path, "20261119-054500")["changes"] == []
    assert journal.entry_payload(tmp_path, "20991231-000000") is None


def test_ticker_payload_follows_one_ticker_across_runs(tmp_path):
    _three_runs(tmp_path)
    body = journal.ticker_payload(tmp_path, "AAA")
    assert [(r["id"], r["lean"], r["before"], r["kind"]) for r in body["rows"]] == [
        ("20261119-134500", "Buy", "No buy", "changed"),
        ("20261119-054500", "No buy", None, "first"),
    ]
    assert body["rows"][0]["entry"] == "Buy at $12." and body["rows"][0]["verdict"] == "Fair."
    assert journal.ticker_payload(tmp_path, "ZZZ") == {"symbol": "ZZZ", "rows": []}


# --- The API: read-only, behind the same checks as every route -------------------------------------------------


def _client():
    app = server.create_app(run_cycle=lambda **kwargs: {}, launch_research=lambda: None)
    return app.test_client()


def strict(response):
    def refuse(constant):
        raise AssertionError(f"not strict JSON: {constant}")

    return json.loads(response.data, parse_constant=refuse)


def test_journal_endpoints(home):
    _three_runs(home / "data")
    client = _client()
    listed = client.get("/api/journal", base_url=BASE)
    assert listed.status_code == 200 and len(strict(listed)["entries"]) == 3
    one = client.get("/api/journal/20261119-134500", base_url=BASE)
    assert one.status_code == 200 and strict(one)["id"] == "20261119-134500"
    assert client.get("/api/journal/20261119-134500", base_url=BASE).headers["Cache-Control"] == "no-store"
    assert strict(client.get("/api/journal/ticker/AAA", base_url=BASE))["rows"][0]["lean"] == "Buy"
    assert client.get("/api/journal/20991231-000000", base_url=BASE).status_code == 404
    for bad in ("..%2Fsettings", "latest", "20261119-1345", "20261119-134500.json"):
        response = client.get(f"/api/journal/{bad}", base_url=BASE)
        assert response.status_code in (400, 404) and "error" in strict(response), bad
    assert client.get("/api/journal/latest", base_url=BASE).status_code == 400
    assert client.get("/api/journal/ticker/bad$", base_url=BASE).status_code == 400


def test_an_empty_journal_answers(home):
    body = strict(_client().get("/api/journal", base_url=BASE))
    assert body["entries"] == [] and body["count"] == 0 and body["total_cost_usd"] is None


def test_journal_goes_through_the_security_checks(home):
    _three_runs(home / "data")
    client = _client()
    for base in ("http://evil.example:8501", "http://127.0.0.1:9999"):
        for path in ("/api/journal", "/api/journal/20261119-134500", "/api/journal/ticker/AAA"):
            response = client.get(path, base_url=base)
            assert response.status_code == 403 and strict(response) == {"error": server.WRONG_HOST}
    refused = client.post("/api/journal", base_url=BASE)
    assert refused.status_code == 403 and strict(refused) == {"error": server.HEADER_MISSING}
    foreign = client.post("/api/journal", base_url=BASE, headers={**H, "Origin": "https://evil.example"})
    assert foreign.status_code == 403 and strict(foreign) == {"error": server.FOREIGN_ORIGIN}
    assert client.post("/api/journal", base_url=BASE, headers=H).status_code == 405  # read-only
    assert client.delete("/api/journal/20261119-134500", base_url=BASE, headers=H).status_code == 405
    answer = client.get("/api/journal", base_url=BASE, headers={"Origin": "https://evil.example"})
    assert [name for name in answer.headers.keys() if name.lower().startswith("access-control-")] == []
    assert len(journal_files(home)) == 3


# --- Backfill from the logs ---------------------------------------------------------------------------------------


def _backfill():
    spec = importlib.util.spec_from_file_location("backfill_journal", SCRIPTS / "backfill_journal.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_log(logs: Path, started: datetime, status: dict | None, previous: str | None, mood_line: str = "") -> None:
    quoted = previous if previous is not None else "(none yet: this is the first analysis)"
    text = (f"===== prompt =====\nIt is now then.\n\n<snapshot>\n{mood_line or 'Market session: after'}\nTrend picks: AAA\n"
            f"</snapshot>\n\n<previous_analysis>\n{quoted}\n</previous_analysis>\n\n"
            f"===== claude --model claude-opus-5-5: exit code 0 =====\nstdout:\n{{}}\n\n")
    if status is not None:
        text += f"===== result =====\n{json.dumps(status, indent=1)}\n\n"
    (logs / f"research-{started:%Y%m%d-%H%M}.log").write_text(text, encoding="utf-8")


def _logged_home(home: Path) -> dict:
    """Three real-looking runs: A finished, B failed, C finished and current; plus a skipped log."""
    logs, data = home / "logs", home / "data"
    logs.mkdir(exist_ok=True)
    data.mkdir(exist_ok=True)
    a, b, c = NOW, NOW + timedelta(hours=4), NOW + timedelta(hours=6)
    text_a = analysis_with({"AAA": "Buy at $10."}, big="Run A said this.")
    text_c = analysis_with({"AAA": "Avoid it."}, big="Run C said this.")
    orders_a = {"state": "applied", "message": "1 order accepted, 0 dropped", "accepted": 1, "dropped": []}
    _write_log(logs, a, status_for(a, orders=orders_a), None)
    _write_log(logs, b, status_for(b, state="failed", message="claude failed (exit code 1): boom"), text_a,
               mood_line="Market: Risk-off · S&P below 50- & 200-day · VIX 28.4 ▲")
    _write_log(logs, c, status_for(c), text_a, mood_line="Market: Mixed · S&P above 200-day · VIX 21.0 ▼")
    (logs / "research-20261119-0610.log").write_text("===== skipped =====\nauto research is off\n", encoding="utf-8")
    (logs / "server.log").write_text(
        f"{c:%Y-%m-%d %H:%M:%S},123 INFO tracker.startup: catch-up research: launched: no research run has finished\n",
        encoding="utf-8")
    (home / "analysis.md").write_text(text_c, encoding="utf-8")
    (data / research.STATUS_FILE).write_text(json.dumps(status_for(c)), encoding="utf-8")
    conn = connect(data / DB_FILE)
    conn.execute(
        "INSERT INTO orders (account, symbol, side, style, type, price, stop, expires, status, reason, source, "
        "created_at) VALUES ('claude', 'AAA', 'buy', 'trend', 'limit', 10, 9, 'gtc', 'open', 'the reason', ?, ?)",
        (f"research {a.astimezone(ET).isoformat(timespec='seconds')}", a.isoformat()),
    )
    conn.commit()
    conn.close()
    return {"a": text_a, "c": text_c}


def test_backfill_rebuilds_runs_from_the_logs_and_is_idempotent(home, capsys):
    texts = _logged_home(home)
    backfill = _backfill()

    assert backfill.main(["--dry-run"]) == 0 and journal_files(home) == []
    assert backfill.main([]) == 0
    entries = {e["id"]: e for e in journal.load_entries(home / "data")}
    a, b, c = (entries[i] for i in ("20261119-054500", "20261119-094500", "20261119-114500"))
    assert a["state"] == "done" and a["analysis"] == texts["a"].strip() and a["source"] == "backfill"
    assert a["orders"]["accepted"] == 1 and a["orders"]["handed"] == [
        {"symbol": "AAA", "action": "buy", "style": "trend", "order": "limit", "price": 10.0, "stop": 9.0,
         "target": None, "expires": "gtc", "reason": "the reason"}]
    assert a["mood"] is None and a["session"] is None  # its prompt has no mood line; nothing says what started it
    assert b["state"] == "failed" and b["message"] == "claude failed (exit code 1): boom" and b["analysis"] is None
    assert b["mood"]["mood"] == "Risk-off"
    assert c["analysis"] == texts["c"] and c["notes"][0]["lean"] == "No buy" and c["session"] == "catch-up"
    assert c["mood"]["mood"] == "Mixed" and c["orders"]["handed"] == []

    files = [p.read_bytes() for p in journal_files(home)]
    assert backfill.main([]) == 0
    assert [p.read_bytes() for p in journal_files(home)] == files  # nothing duplicated or rewritten
    assert "0 added, 3 already in the journal, 0 left out" in capsys.readouterr().out


def test_backfill_skips_a_run_the_live_journal_already_has(home):
    _logged_home(home)
    latest = json.loads((home / "data" / research.STATUS_FILE).read_text(encoding="utf-8"))
    journal.save_entry(home / "data", journal.build_entry(latest, analysis="## Big picture\n\nLive entry.\n"))
    _backfill().main([])
    entries = journal.load_entries(home / "data")
    assert len(entries) == 3 and entries[0]["headline"] == "Live entry." and entries[0]["source"] == "run"


def test_backfill_without_logs_keeps_only_the_current_analysis(home):
    data = home / "data"
    data.mkdir(exist_ok=True)
    started = NOW + timedelta(hours=7)
    (data / research.STATUS_FILE).write_text(json.dumps(status_for(started)), encoding="utf-8")
    (home / "analysis.md").write_text(GOOD, encoding="utf-8")
    _backfill().main([])
    entry = only_entry(home)
    assert entry["analysis"] == GOOD and entry["started_at"] == started.isoformat() and entry["cost_usd"] == 3.07


def test_backfill_never_invents_an_analysis_it_cannot_find(home, capsys):
    logs = home / "logs"
    logs.mkdir()
    _write_log(logs, NOW, status_for(NOW), None)  # finished, but no later log and no status naming it
    _backfill().main([])
    assert journal_files(home) == []
    assert "left out: research-20261119-0545.log: finished, but its analysis isn't" in capsys.readouterr().out


def test_backfill_reads_the_database_without_writing_it(home):
    _logged_home(home)
    db = home / "data" / DB_FILE
    before = sqlite3.connect(db).execute("SELECT COUNT(*) FROM orders").fetchone()
    _backfill().main([])
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM orders").fetchone() == before

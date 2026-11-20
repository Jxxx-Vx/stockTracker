import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from tests.series import daily_frame, intraday_frame
from tracker import snapshot
from tracker.market import PT
from tracker.snapshot import (
    atomic_write_text,
    load_snapshot,
    read_fetch_status,
    replace_with_retry,
    save_snapshot,
    write_fetch_status,
)

NOW = datetime(2026, 11, 19, 5, 45, tzinfo=PT)
DAILY_COLUMNS = ["open", "high", "low", "close", "adj_close", "volume"]
INTRADAY_COLUMNS = ["open", "high", "low", "close", "volume"]


def _long_frames():
    daily = daily_frame([100.0, 101.0, 102.0]).rename_axis("date").reset_index()
    daily.insert(0, "symbol", "UPCO")
    intraday = intraday_frame([NOW.date()], 5_000).rename_axis("ts").reset_index()
    intraday.insert(0, "symbol", "UPCO")
    return daily, intraday


def test_snapshot_roundtrip_preserves_et(tmp_path):
    meta = {"fetched_at": "2026-11-19T13:45:00+00:00", "session_date": "2026-11-19", "trend_picks": ["UPCO"]}
    daily, intraday = _long_frames()

    save_snapshot(tmp_path, meta, daily, intraday)
    loaded = load_snapshot(tmp_path)

    assert loaded.meta == meta
    assert str(loaded.intraday["ts"].dt.tz) == "America/New_York"
    assert loaded.intraday["ts"].tolist() == intraday["ts"].tolist()
    kept = ["symbol", *INTRADAY_COLUMNS]
    assert loaded.intraday[kept].equals(intraday[kept])
    pd.testing.assert_frame_equal(loaded.daily, daily, check_dtype=False, check_freq=False)


def test_loaded_frames_meet_the_scoring_contracts(tmp_path):
    daily, intraday = _long_frames()
    save_snapshot(tmp_path, {}, daily, intraday)
    loaded = load_snapshot(tmp_path)

    upco_daily = loaded.daily_for("UPCO")
    assert list(upco_daily.columns) == DAILY_COLUMNS
    assert isinstance(upco_daily.index, pd.DatetimeIndex) and upco_daily.index.tz is None
    assert upco_daily["close"].tolist() == [100.0, 101.0, 102.0]

    upco_intraday = loaded.intraday_for("UPCO")
    assert list(upco_intraday.columns) == INTRADAY_COLUMNS
    assert str(upco_intraday.index.tz) == "America/New_York"
    assert len(upco_intraday) == 192

    assert loaded.daily_for("OTHER").empty and loaded.intraday_for("OTHER").empty


def test_load_snapshot_is_none_when_nothing_saved(tmp_path):
    assert load_snapshot(tmp_path) is None


def test_atomic_write_replaces_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "file.txt"
    atomic_write_text(target, "first")
    atomic_write_text(target, "second")
    assert target.read_text(encoding="utf-8") == "second"
    assert [p.name for p in tmp_path.iterdir()] == ["file.txt"]


def test_fetch_status_keeps_last_success_across_a_failure(tmp_path):
    assert read_fetch_status(tmp_path) == {"last_attempt": None, "last_success": None, "ok": None, "message": None}

    write_fetch_status(tmp_path, True, "ok", NOW)
    later = NOW + timedelta(minutes=5)
    write_fetch_status(tmp_path, False, "Yahoo didn't respond: timeout", later)

    assert read_fetch_status(tmp_path) == {
        "last_attempt": later.astimezone(timezone.utc).isoformat(),
        "last_success": NOW.astimezone(timezone.utc).isoformat(),
        "ok": False,
        "message": "Yahoo didn't respond: timeout",
    }


def _flaky_replace(monkeypatch, failures):
    """os.replace that raises PermissionError `failures` times, as Windows does while another process has the
    file open, then works; sleeps are recorded instead of slept."""
    real_replace, calls, sleeps = os.replace, [], []

    def replace(src, dst):
        calls.append(Path(dst).name)
        if len(calls) <= failures:
            raise PermissionError(5, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(snapshot.os, "replace", replace)
    monkeypatch.setattr(snapshot.time, "sleep", sleeps.append)
    return calls, sleeps


def test_replace_with_retry_outlasts_a_brief_permission_error(tmp_path, monkeypatch):
    calls, sleeps = _flaky_replace(monkeypatch, failures=2)
    (tmp_path / "a.txt").write_text("new", encoding="utf-8")
    (tmp_path / "b.txt").write_text("old", encoding="utf-8")
    replace_with_retry(tmp_path / "a.txt", tmp_path / "b.txt")
    assert (tmp_path / "b.txt").read_text(encoding="utf-8") == "new"
    assert len(calls) == 3 and len(sleeps) == 2 and all(0.1 <= s <= 0.3 for s in sleeps)


def test_replace_with_retry_gives_up_after_five_attempts(tmp_path, monkeypatch):
    calls, sleeps = _flaky_replace(monkeypatch, failures=99)
    (tmp_path / "a.txt").write_text("new", encoding="utf-8")
    with pytest.raises(PermissionError):
        replace_with_retry(tmp_path / "a.txt", tmp_path / "b.txt")
    assert len(calls) == 5 and len(sleeps) == 4


def test_atomic_write_retries_the_swap(tmp_path, monkeypatch):
    _flaky_replace(monkeypatch, failures=1)
    atomic_write_text(tmp_path / "status.json", "{}")
    assert (tmp_path / "status.json").read_text(encoding="utf-8") == "{}"
    assert [p.name for p in tmp_path.iterdir()] == ["status.json"]

"""The snapshot on disk: scores and news in snapshot.json, prices in two parquet files."""

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from tracker.config import REPLACE_RETRY_DELAYS_SECONDS
from tracker.market import ET

SNAPSHOT_FILE = "snapshot.json"
DAILY_FILE = "daily.parquet"
INTRADAY_FILE = "intraday.parquet"
FETCH_STATUS_FILE = "fetch_status.json"


def replace_with_retry(src: Path, dst: Path) -> None:
    """os.replace, tried again after a short wait while Windows refuses it with PermissionError, as it does
    while another process has either file open; the last PermissionError is raised."""
    for delay in (*REPLACE_RETRY_DELAYS_SECONDS, None):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def _atomic_write(path: Path, write: Callable[[Path], None]) -> None:
    """Write to a temp file beside `path`, then swap it in, so readers never see a partial file."""
    path = Path(path)
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        write(temp)
        replace_with_retry(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def atomic_write_text(path: Path, text: str) -> None:
    _atomic_write(path, lambda temp: temp.write_text(text, encoding="utf-8"))


def atomic_write_parquet(path: Path, df: pd.DataFrame) -> None:
    _atomic_write(path, lambda temp: df.to_parquet(temp, index=False))


@dataclass
class Loaded:
    meta: dict
    daily: pd.DataFrame  # long: symbol, date, open, high, low, close, adj_close, volume
    intraday: pd.DataFrame  # long: symbol, ts (ET-aware), open, high, low, close, volume

    def daily_for(self, symbol: str) -> pd.DataFrame:
        """One symbol's daily bars on a tz-naive date index, as the scorers expect."""
        return self.daily[self.daily["symbol"] == symbol].drop(columns="symbol").set_index("date")

    def intraday_for(self, symbol: str) -> pd.DataFrame:
        """One symbol's 5-minute bars on an ET-aware index, as the scorers expect."""
        return self.intraday[self.intraday["symbol"] == symbol].drop(columns="symbol").set_index("ts")


def save_snapshot(data_dir: Path, meta: dict, daily_long: pd.DataFrame, intraday_long: pd.DataFrame) -> None:
    """Write the prices first and the JSON last, so a new snapshot.json always has its prices on disk."""
    data_dir = Path(data_dir)
    atomic_write_parquet(data_dir / DAILY_FILE, daily_long)
    atomic_write_parquet(data_dir / INTRADAY_FILE, intraday_long)
    atomic_write_text(data_dir / SNAPSHOT_FILE, json.dumps(meta, indent=1))


def load_snapshot(data_dir: Path) -> Loaded | None:
    """The saved snapshot, or None when there is not a complete one."""
    data_dir = Path(data_dir)
    files = [data_dir / name for name in (SNAPSHOT_FILE, DAILY_FILE, INTRADAY_FILE)]
    if not all(f.exists() for f in files):
        return None
    meta = json.loads(files[0].read_text(encoding="utf-8"))
    daily = pd.read_parquet(files[1])
    intraday = pd.read_parquet(files[2])
    intraday["ts"] = intraday["ts"].dt.tz_convert(ET)
    return Loaded(meta, daily, intraday)


def read_fetch_status(data_dir: Path) -> dict:
    """When fetching was last tried and last worked; every value is None before the first attempt."""
    status = {"last_attempt": None, "last_success": None, "ok": None, "message": None}
    path = Path(data_dir) / FETCH_STATUS_FILE
    if path.exists():
        status |= json.loads(path.read_text(encoding="utf-8"))
    return status


def write_fetch_status(data_dir: Path, ok: bool, message: str, now: datetime) -> None:
    """Record an attempt at `now`; a failure keeps the time of the last success."""
    stamp = now.astimezone(timezone.utc).isoformat()
    status = {
        "last_attempt": stamp,
        "last_success": stamp if ok else read_fetch_status(data_dir)["last_success"],
        "ok": ok,
        "message": message,
    }
    atomic_write_text(Path(data_dir) / FETCH_STATUS_FILE, json.dumps(status, indent=1))

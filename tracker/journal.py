"""The research journal: one entry per research run, kept for good, for the Journal tab.

analysis.md is rewritten by every run, so after each run (tracker.research) the whole analysis is copied here
with what the run was: its times, model, cost, session (morning, catch-up or manual), the market mood, Claude's
per-ticker notes with the lean each note's "My entry" states, and the orders it handed over. A failed run gets a
short entry with its message.

Storage: one JSON file per run under data/journal/, named by the run's PT start time (20261120-123814.json). An
entry is written to a temp file and then hard-linked into place, which fails when the name is taken: an entry
appears whole or not at all, and is never overwritten. The research run never writes accounts.db (the loop is its
only writer), so the journal lives beside it rather than in it.

The page reads it through `list_payload`, `entry_payload` and `ticker_payload`; every lean, headline and change
is worked out here, the page only shows them.
"""

import contextlib
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

from tracker import providers
from tracker.market import PT
from tracker.notes import ticker_notes

JOURNAL_DIR = "journal"
ID_PATTERN = re.compile(r"\d{8}-\d{6}(?:-\d{1,3})?")
SESSIONS = ("morning", "catch-up", "manual")
STATES = ("done", "failed")
BIG_PICTURE = "## Big picture"
HEADLINE_MAX_CHARS = 220
MAX_SUFFIX = 99  # entries started in the same second: 20261120-123814-2 … -99

# The lean a note's "My entry" states, first match wins. Checked on its first sentence, in lower case, with a
# leading "I " dropped. Later rules only see what the earlier ones let through ("Buy only on a close above" is
# a Wait, not a Buy).
LEAN_RULES = (
    ("Sell", re.compile(r"^(sell|exit|trim|take (some )?profits?|close (it|the position))\b")),
    ("Hold", re.compile(r"^(already held|hold\b|keep (it|holding|the stop)|still held)")),
    ("No buy", re.compile(r"^(no (trend |new |day )?buy|no entry|no trade|avoid|skip|stay (away|out)|pass\b|don'?t buy|do not buy)"
                          r"|\bagree with the app'?s skip\b")),
    ("Wait", re.compile(r"\bonly (on|if|after)\b|\bcandidate\b|^wait\b|\bnot yet\b")),
    ("Buy", re.compile(r"^(buy|add|agree with the rule|go with the rule|take the rule)")),
)
# When "My entry" says nothing these rules read, the verdict's last sentence may.
VERDICT_RULES = (
    ("No buy", re.compile(r"\b(avoid|stay away|falling knife|no buy)\b")),
    ("Wait", re.compile(r"\b(wait|not yet|show me)\b")),
    ("Buy", re.compile(r"^buy\b")),
)
LEANS = ("Buy", "Hold", "Wait", "No buy", "Sell")

_LABEL = r"\*\*{name}:?\*\*:?"
_NEXT_LABEL = re.compile(r"\n\s*\*\*[A-Z][^*\n]{0,40}\*\*")
_LINK = re.compile(r"\[([^\]\n]+)\]\([^)\s]*\)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'(*A-Z0-9$])")
_LABELS = {name: re.compile(_LABEL.format(name=name), re.IGNORECASE) for name in ("Verdict", "My entry")}

_cache_lock = threading.Lock()
_cache: dict = {"key": None, "entries": []}


# --- Building an entry ---------------------------------------------------------------------------------------


def entry_id(started: datetime) -> str:
    """The entry's name: the run's start in PT to the second, "20261120-123814"."""
    return started.astimezone(PT).strftime("%Y%m%d-%H%M%S")


def plain(markdown: str) -> str:
    """Markdown as one line of plain text: links become their text, emphasis marks and line breaks go."""
    text = _LINK.sub(r"\1", markdown or "")
    text = re.sub(r"[*_`]+", "", text)
    return " ".join(text.split())


def first_sentence(text: str, limit: int = HEADLINE_MAX_CHARS) -> str:
    """The first sentence of plain text, cut to `limit` characters with an ellipsis."""
    sentence = _SENTENCE_END.split(text.strip(), maxsplit=1)[0] if text.strip() else ""
    return sentence if len(sentence) <= limit else sentence[: limit - 1].rstrip() + "…"


def _paragraphs(lines: list[str]) -> list[str]:
    return [block.strip() for block in re.split(r"\n\s*\n", "\n".join(lines)) if block.strip()]


def _is_aside(block: str) -> bool:
    """A paragraph wholly in italics (the "*Written Friday …*" line), or a heading."""
    return block.startswith("#") or bool(re.fullmatch(r"([*_]).+\1", block, re.DOTALL))


def big_picture(analysis: str) -> str:
    """The analysis's first paragraph under "## Big picture" that isn't an aside, else its first paragraph."""
    lines = (analysis or "").splitlines()
    stripped = [line.strip() for line in lines]
    blocks: list[str] = []
    if BIG_PICTURE in stripped:
        start = stripped.index(BIG_PICTURE) + 1
        end = next((i for i in range(start, len(lines)) if stripped[i].startswith("## ")), len(lines))
        blocks = _paragraphs(lines[start:end])
    for block in [*blocks, *_paragraphs(lines)]:
        if not _is_aside(block):
            return block
    return ""


def headline(analysis: str) -> str:
    """The run's headline: the first sentence of its Big picture, as plain text."""
    return first_sentence(plain(big_picture(analysis)))


def labelled(note: str | None, name: str) -> str:
    """The text after a note's **Name** label (inline or on its own line), up to the next label."""
    found = _LABELS[name].search(note or "")
    if found is None:
        return ""
    rest = note[found.end():]
    following = _NEXT_LABEL.search(rest)
    return (rest[: following.start()] if following else rest).strip()


def lean(entry: str, verdict: str = "") -> str | None:
    """The lean a note states: Buy, Hold, Wait, No buy or Sell; None when its words don't say."""
    said = first_sentence(plain(entry), limit=10_000).lower()
    said = re.sub(r"^i\s+", "", said)
    for name, rule in LEAN_RULES:
        if said and rule.search(said):
            return name
    sentences = _SENTENCE_END.split(plain(verdict).strip()) if verdict.strip() else []
    last = sentences[-1].lower() if sentences else ""
    for name, rule in VERDICT_RULES:
        if last and rule.search(last):
            return name
    return None


def parse_notes(analysis: str) -> list[dict]:
    """Each ticker's notes in the analysis: symbol, lean, verdict and entry (Markdown), and the trend and day
    notes as written."""
    rows = []
    for symbol, note in ticker_notes(analysis or "").items():
        verdict = labelled(note["trend"], "Verdict")
        entry = labelled(note["trend"], "My entry")
        rows.append({
            "symbol": symbol,
            "lean": lean(entry, verdict),
            "verdict": verdict,
            "entry": entry,
            "trend": note["trend"],
            "day": note["day"],
        })
    return rows


def mood_of(meta: dict | None) -> dict | None:
    """The market mood a snapshot held: the word, the header line and the breadth label; None without one."""
    mood = (meta or {}).get("mood") or {}
    if not mood.get("mood") or mood["mood"] == "Unknown":
        return None
    return {"mood": mood["mood"], "line": mood.get("line"), "breadth": (mood.get("breadth") or {}).get("label")}


def mood_from_line(line: str | None) -> dict | None:
    """The mood as a research prompt's first snapshot line has it, "Market: Risk-off · …"; None for any other."""
    found = re.match(r"Market: (Risk-on|Risk-off|Mixed)\b", (line or "").strip())
    return {"mood": found.group(1), "line": line.strip(), "breadth": None} if found else None


def build_entry(
    status: dict, *, analysis: str | None, handed: list[dict] | None = None, mood: dict | None = None,
    session: str | None = None, source: str = "run",
) -> dict:
    """A journal entry from a run's final status (tracker.research), the analysis it promoted (None for a failed
    run), the orders it handed over, the mood and the session."""
    orders = status.get("orders") or {}
    dropped = orders.get("dropped") or []
    done = status.get("state") == "done" and bool(analysis)
    started = datetime.fromisoformat(status["started_at"])
    return {
        "id": entry_id(started),
        "state": "done" if done else "failed",
        "source": source,
        "started_at": status.get("started_at"),
        "finished_at": status.get("finished_at"),
        "duration_seconds": status.get("duration_seconds"),
        "provider": status.get("provider"),
        "model": status.get("model"),
        "cost_usd": status.get("cost_usd"),
        "session": session if session in SESSIONS else None,
        "message": status.get("message"),
        "log": Path(status["log"]).name if status.get("log") else None,
        "mood": mood,
        "headline": headline(analysis) if done else None,
        "analysis": analysis if done else None,
        "notes": parse_notes(analysis) if done else [],
        "orders": {
            "state": orders.get("state"),
            "message": orders.get("message") or "",
            "accepted": orders.get("accepted") or 0,
            "dropped_count": _dropped_count(dropped),
            "dropped": dropped,
            "handed": handed or [],
        },
    }


def _dropped_count(dropped: list[dict]) -> int:
    """How many entries were dropped; the status folds those past the entry limit into one "N more" entry."""
    count = 0
    for drop in dropped:
        more = re.match(r"([\d,]+) more entries dropped", str(drop.get("reason") or "")) if drop.get("entry") is None else None
        count += int(more.group(1).replace(",", "")) if more else 1
    return count


# --- Storing ---------------------------------------------------------------------------------------------------


def journal_dir(data_dir: Path) -> Path:
    return Path(data_dir) / JOURNAL_DIR


def _place(temp: Path, path: Path) -> bool:
    """Put `temp` at `path` unless something is there already; True when it was placed."""
    try:
        os.link(temp, path)
        return True
    except FileExistsError:
        return False
    except OSError:  # a file system without hard links: a rename, which Windows refuses over an existing file
        if path.exists():
            return False
        try:
            os.rename(temp, path)
            return True
        except FileExistsError:
            return False


def save_entry(data_dir: Path, entry: dict, *, skip_existing: bool = False) -> Path | None:
    """Write an entry under data/journal/, never over another. When its name is taken it gets the next free
    suffix ("-2", "-3" …), or with `skip_existing` it isn't written at all (None)."""
    folder = journal_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    base = entry["id"]
    for n in range(1, MAX_SUFFIX + 1):
        name = base if n == 1 else f"{base}-{n}"
        path = folder / f"{name}.json"
        if path.exists():
            if skip_existing:
                return None
            continue
        temp = folder / f".{name}.{os.getpid()}.tmp"
        try:
            temp.write_text(json.dumps(entry | {"id": name}, indent=1, ensure_ascii=False), encoding="utf-8")
            if _place(temp, path):
                return path
        finally:
            with contextlib.suppress(OSError):
                temp.unlink()
        if skip_existing:
            return None
    raise FileExistsError(f"no free journal name for {base}")


def load_entries(data_dir: Path) -> list[dict]:
    """Every readable entry, newest first. A file that isn't a JSON entry is skipped. Kept in memory until a file
    is added, removed or changed."""
    folder = journal_dir(data_dir)
    try:
        files = sorted(folder.glob("*.json"))
        key = (str(folder), tuple((f.name, f.stat().st_mtime_ns, f.stat().st_size) for f in files))
    except OSError:
        return []
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["entries"]
    entries = []
    for path in files:
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(entry, dict) and entry.get("started_at") and ID_PATTERN.fullmatch(str(entry.get("id"))):
            entries.append(entry)
    entries.sort(key=lambda e: (_moment(e["started_at"]), e["id"]), reverse=True)
    with _cache_lock:
        _cache["key"], _cache["entries"] = key, entries
    return entries


def _moment(stamp: str) -> datetime:
    try:
        return datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=PT)


def has_run(data_dir: Path, started_at: str) -> bool:
    """Whether the journal holds an entry for the run that started at `started_at`."""
    moment = _moment(started_at)
    return any(_moment(entry["started_at"]) == moment for entry in load_entries(data_dir))


# --- What the page reads -------------------------------------------------------------------------------------


def model_label(model: str | None) -> str | None:
    """"Opus 5.5" for a suggested model id (any provider's), else the id as it is."""
    return providers.model_label(model)


def _leans(entry: dict) -> dict[str, str | None]:
    return {note["symbol"]: note.get("lean") for note in entry.get("notes") or []}


def _previous_done(entries: list[dict], index: int) -> dict | None:
    """The newest finished run older than entries[index] (entries are newest first)."""
    return next((e for e in entries[index + 1:] if e.get("state") == "done"), None)


def changes(entry: dict, previous: dict | None) -> list[dict]:
    """How each ticker's lean moved since the previous finished run: new, dropped, changed or same, in the
    entry's order and then the dropped ones."""
    if previous is None or entry.get("state") != "done":
        return []
    now, before = _leans(entry), _leans(previous)
    rows = []
    for symbol, after in now.items():
        if symbol not in before:
            kind = "new"
        elif before[symbol] != after:
            kind = "changed"
        else:
            kind = "same"
        rows.append({"symbol": symbol, "before": before.get(symbol), "after": after, "kind": kind})
    rows += [{"symbol": s, "before": lean_, "after": None, "kind": "dropped"} for s, lean_ in before.items() if s not in now]
    return rows


def change_counts(rows: list[dict]) -> dict:
    """How many tickers' leans changed, are new and were dropped, and those three together."""
    counts = {kind: sum(1 for row in rows if row["kind"] == kind) for kind in ("changed", "new", "dropped")}
    return counts | {"total": sum(counts.values())}


def _summary(entry: dict, previous: dict | None) -> dict:
    orders = entry.get("orders") or {}
    return {
        "id": entry["id"],
        "state": entry.get("state"),
        "source": entry.get("source"),
        "started_at": entry.get("started_at"),
        "finished_at": entry.get("finished_at"),
        "day": _moment(entry["started_at"]).astimezone(PT).date().isoformat(),
        "duration_seconds": entry.get("duration_seconds"),
        "model": entry.get("model"),
        "model_label": model_label(entry.get("model")),
        "provider_label": providers.provider_label(entry.get("provider")),
        "cost_usd": entry.get("cost_usd"),
        "session": entry.get("session"),
        "message": entry.get("message"),
        "mood": entry.get("mood"),
        "headline": entry.get("headline"),
        "tickers": [{"symbol": n["symbol"], "lean": n.get("lean")} for n in entry.get("notes") or []],
        "orders": {"accepted": orders.get("accepted") or 0, "dropped": orders.get("dropped_count") or 0,
                   "state": orders.get("state")},
        "changes": change_counts(changes(entry, previous)) if previous else None,
    }


def list_payload(data_dir: Path) -> dict:
    """The timeline: every entry's summary, newest first, the tickers any run wrote about (with how many runs
    did), the number of runs and their total cost."""
    entries = load_entries(data_dir)
    summaries = [_summary(entry, _previous_done(entries, i)) for i, entry in enumerate(entries)]
    counts: dict[str, int] = {}
    for entry in entries:
        for note in entry.get("notes") or []:
            counts[note["symbol"]] = counts.get(note["symbol"], 0) + 1
    costs = [e["cost_usd"] for e in entries if isinstance(e.get("cost_usd"), (int, float))]
    return {
        "entries": summaries,
        "tickers": [{"symbol": s, "runs": counts[s]} for s in sorted(counts)],
        "count": len(entries),
        "total_cost_usd": round(sum(costs), 2) if costs else None,
        "leans": list(LEANS),
    }


def entry_payload(data_dir: Path, ident: str) -> dict | None:
    """One entry in full, with its Big picture, how each lean moved since the previous finished run, and the ids
    of the runs before and after it; None when there is no such entry."""
    entries = load_entries(data_dir)
    index = next((i for i, entry in enumerate(entries) if entry["id"] == ident), None)
    if index is None:
        return None
    entry = entries[index]
    previous = _previous_done(entries, index)
    rows = changes(entry, previous)
    return entry | {
        "model_label": model_label(entry.get("model")),
        "provider_label": providers.provider_label(entry.get("provider")),
        "big_picture": big_picture(entry.get("analysis") or ""),
        "previous": None if previous is None else {"id": previous["id"], "started_at": previous["started_at"]},
        "older_id": entries[index + 1]["id"] if index + 1 < len(entries) else None,
        "newer_id": entries[index - 1]["id"] if index > 0 else None,
        "changes": rows,
        "change_counts": change_counts(rows),
    }


def ticker_payload(data_dir: Path, symbol: str) -> dict:
    """Claude's takes on one ticker across runs, newest first: each run's lean, verdict, entry and day note, and
    how the lean moved from the previous run that wrote about it."""
    rows = []
    for entry in load_entries(data_dir):
        note = next((n for n in entry.get("notes") or [] if n["symbol"] == symbol), None)
        if note is None:
            continue
        rows.append({
            "id": entry["id"],
            "started_at": entry["started_at"],
            "model_label": model_label(entry.get("model")),
            "provider_label": providers.provider_label(entry.get("provider")),
            "mood": entry.get("mood"),
            "lean": note.get("lean"),
            "verdict": note.get("verdict") or "",
            "entry": note.get("entry") or "",
            "day": note.get("day"),
            "trend": note.get("trend"),
            "before": None,
            "kind": "first",
        })
    for newer, older in zip(rows, rows[1:]):
        newer["before"] = older["lean"]
        newer["kind"] = "changed" if older["lean"] != newer["lean"] else "same"
    return {"symbol": symbol, "rows": rows}


"""API keys for the research providers: read from the environment, or from a gitignored `.env` in the repo root.

Only the names in KEY_NAMES are ever read. A variable set in the environment wins over the same name in `.env`.
The values stay in this process: nothing here logs them, and no payload, status or settings file carries them.

The `.env` format is the common subset: `NAME=value` per line, `#` comments, an optional `export ` prefix, and
values optionally in single or double quotes. Anything else on a line is ignored.
"""

import os
import re
from collections.abc import Mapping
from pathlib import Path

from tracker.config import ROOT

ENV_FILE = ROOT / ".env"
KEY_NAMES = (
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_COMPAT_BASE_URL",
    "OPENAI_COMPAT_API_KEY",
)
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_env(text: str) -> dict[str, str]:
    """`NAME=value` pairs from .env text; quotes around a value are removed, an unquoted ` #` starts a comment."""
    found = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _LINE.match(line)
        if not match:
            continue
        name, value = match.groups()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        found[name] = value
    return found


def load_keys(environ: Mapping[str, str] | None = None, path: Path | None = None) -> dict[str, str]:
    """The known keys that are set and non-empty: the environment's, else the .env file's."""
    environ = os.environ if environ is None else environ
    path = ENV_FILE if path is None else path
    try:
        from_file = parse_env(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError):
        from_file = {}
    keys = {}
    for name in KEY_NAMES:
        value = (environ.get(name) or from_file.get(name) or "").strip()
        if value:
            keys[name] = value
    return keys

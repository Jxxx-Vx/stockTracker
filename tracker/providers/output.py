"""What an API provider is told about its access, and how its one reply becomes the three output files.

API models get no file or tool access beyond the provider's own web search: they reply once, with the three
outputs in delimited sections, and the app writes the .next files itself. The reply is untrusted text: it is
only ever cut into sections and written to the three fixed file names, then checked as a CLI run's files are.
"""

import re

ANALYSIS = "ANALYSIS_MD"
EVENTS = "EVENTS_TOML"
ORDERS = "ORDERS_JSON"
SUMMARY = "SUMMARY"
END = "END"
SECTIONS = (ANALYSIS, EVENTS, ORDERS, SUMMARY)
# One section's most characters; a reply this long is a model gone wrong, not research.
SECTION_MAX_CHARS = 2_000_000
_MARKER = re.compile(r"^[ \t]*<<<([A-Z_]+)>>>[ \t]*$", re.MULTILINE)
_FENCE = re.compile(r"\A```[A-Za-z0-9_-]*[ \t]*\n(.*?)\n?```[ \t]*\Z", re.DOTALL)

# The paragraph of research.md that says what the run can do ({{ACCESS}}): the CLI's, then the API providers'.
CLI_ACCESS = (
    "You can search the web, fetch pages and read files in this folder. You can write exactly three files: "
    "`data/analysis.next.md`, `data/events_research.next.toml` and `data/orders.next.json`. Write nothing else and "
    "run no commands: anything else is blocked and wastes the run."
)
CLI_FILES = (
    "`watchlist.toml` in this folder lists every ticker with its company name and, for leveraged funds, what the "
    "fund tracks. Read it first. `events.toml` is my hand-kept calendar; read it so you know which dates I already "
    "have."
)
WEB_ACCESS = "You can search the web."
NO_WEB_ACCESS = (
    "You have no web search on this run, so work only from the data, headlines and links below. Say near the top "
    "of \"Big picture\" that this analysis was written without a web search, and mark anything you could not check "
    "as unverified. Where the instructions below say to search, use what the headlines and the previous analysis "
    "tell you instead."
)
API_ACCESS = (
    "You cannot read or write files and you run no commands. Where this prompt says to write a file, put that "
    "file's complete content in the matching section of your reply instead, as the end of this prompt describes."
)


def api_files(watchlist_text: str, events_text: str) -> str:
    """The two files a CLI run reads for itself, given inline to an API model."""
    return "\n".join([
        "My watchlist (`watchlist.toml`) lists every ticker with its company name and, for leveraged funds, what the "
        "fund tracks:",
        "",
        "<watchlist>",
        watchlist_text.strip() or "(empty)",
        "</watchlist>",
        "",
        "My hand-kept calendar (`events.toml`), so you know which dates I already have:",
        "",
        "<my_events>",
        events_text.strip() or "(empty)",
        "</my_events>",
    ])


def api_access(web_search: bool) -> str:
    return f"{WEB_ACCESS if web_search else NO_WEB_ACCESS} {API_ACCESS}"


REPLY_FORMAT = f"""

## How to reply (this run has no file access)

Reply with exactly these sections, each marker on a line of its own, in this order, and nothing before the first:

<<<{ANALYSIS}>>>
(the complete content of `data/analysis.next.md`: Markdown starting with "## Big picture")
<<<{EVENTS}>>>
(the complete content of `data/events_research.next.toml`)
<<<{ORDERS}>>>
(the complete content of `data/orders.next.json`: a JSON list)
<<<{SUMMARY}>>>
(the one short closing paragraph)
<<<{END}>>>

Put no code fences around a section and no other text between them."""


def _clean(text: str) -> str:
    text = text.strip("\n").strip()
    fenced = _FENCE.match(text)
    return (fenced.group(1) if fenced else text).strip() + "\n"


def split_reply(text: str) -> dict[str, str]:
    """The reply's sections by name (only the known ones, each at most SECTION_MAX_CHARS); a section the reply
    leaves out, or leaves empty, is missing. The first copy of a repeated marker wins."""
    found: dict[str, str] = {}
    marks = list(_MARKER.finditer(text or ""))
    for mark, following in zip(marks, [*marks[1:], None]):
        name = mark.group(1)
        if name not in SECTIONS or name in found:
            continue
        body = text[mark.end(): following.start() if following else len(text)]
        cleaned = _clean(body)
        if cleaned.strip() and len(cleaned) <= SECTION_MAX_CHARS:
            found[name] = cleaned
    return found

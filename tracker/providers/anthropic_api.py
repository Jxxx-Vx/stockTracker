"""Anthropic: the Messages API with the server-side web search tool (Claude without the CLI).

A long search can pause the turn (stop_reason "pause_turn"); the run then sends the conversation back so the
model carries on, up to MAX_CONTINUATIONS times (tracker.providers.run_api).
"""

from tracker.providers.http import Reply, Request, number

URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
MAX_TOKENS = 32_000
MAX_SEARCHES = 40
MAX_CONTINUATIONS = 5
# The web search with dynamic filtering runs on these model families; other models get the basic tool.
DYNAMIC_SEARCH_PREFIXES = (
    "claude-opus-5", "claude-opus-4-6", "claude-opus-4-7", "claude-opus-4-8", "claude-sonnet-5", "claude-sonnet-4-6",
    "claude-fable", "claude-mythos",
)


def search_tool(model: str) -> dict:
    kind = "web_search_20260209" if model.startswith(DYNAMIC_SEARCH_PREFIXES) else "web_search_20250305"
    return {"type": kind, "name": "web_search", "max_uses": MAX_SEARCHES}


def build_request(prompt: str, model: str, keys: dict, messages: list | None = None) -> Request:
    return Request(
        url=URL,
        headers={
            "x-api-key": keys["ANTHROPIC_API_KEY"],
            "anthropic-version": API_VERSION,
            "Content-Type": "application/json",
        },
        body={
            "model": model,
            "max_tokens": MAX_TOKENS,
            "tools": [search_tool(model)],
            "messages": messages or [{"role": "user", "content": prompt}],
        },
    )


def parse_response(data: dict) -> Reply:
    content = [block for block in data.get("content") or [] if isinstance(block, dict)]
    usage = data.get("usage") or {}
    reason = data.get("stop_reason")
    return Reply(
        text="".join(str(block.get("text") or "") for block in content if block.get("type") == "text"),
        input_tokens=number(usage.get("input_tokens")) + number(usage.get("cache_creation_input_tokens")),
        output_tokens=number(usage.get("output_tokens")),
        cached_input_tokens=number(usage.get("cache_read_input_tokens")),
        web_searches=number((usage.get("server_tool_use") or {}).get("web_search_requests")),
        finished=reason in (None, "end_turn", "stop_sequence"),
        note={"max_tokens": "the reply hit the token limit", "refusal": "the model declined"}.get(reason, ""),
        extra={"stop_reason": reason, "content": content},
    )

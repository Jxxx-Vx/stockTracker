"""OpenAI: the Responses API with its built-in web search tool.

Checked against https://developers.openai.com/api/docs/guides/tools-web-search (tool type "web_search").
"""

from tracker.providers.http import ProviderError, Reply, Request, number

URL = "https://api.openai.com/v1/responses"
MAX_OUTPUT_TOKENS = 64_000


def build_request(prompt: str, model: str, keys: dict) -> Request:
    return Request(
        url=URL,
        headers={"Authorization": f"Bearer {keys['OPENAI_API_KEY']}", "Content-Type": "application/json"},
        body={
            "model": model,
            "input": prompt,
            "tools": [{"type": "web_search"}],
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "store": False,
        },
    )


def parse_response(data: dict) -> Reply:
    if data.get("error"):
        error = data["error"]
        raise ProviderError(str(error.get("message") if isinstance(error, dict) else error)[:240])
    texts, searches = [], 0
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "web_search_call":
            searches += 1
        elif item.get("type") == "message":
            texts += [
                str(part.get("text") or "") for part in item.get("content") or []
                if isinstance(part, dict) and part.get("type") == "output_text"
            ]
    usage = data.get("usage") or {}
    status = data.get("status")
    done = status in (None, "completed")
    reason = (data.get("incomplete_details") or {}).get("reason")
    return Reply(
        text="".join(texts),
        input_tokens=number(usage.get("input_tokens")),
        output_tokens=number(usage.get("output_tokens")),
        cached_input_tokens=number((usage.get("input_tokens_details") or {}).get("cached_tokens")),
        web_searches=searches,
        finished=done,
        note="" if done else f"the reply was cut short ({reason or status})",
    )

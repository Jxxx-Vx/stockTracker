"""Google Gemini: generateContent with Google Search grounding (the `google_search` tool).

Checked against the Gemini API's Google Search grounding and generateContent docs.
"""

from urllib.parse import quote

from tracker.providers.http import ProviderError, Reply, Request, number

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_OUTPUT_TOKENS = 65_536


def build_request(prompt: str, model: str, keys: dict) -> Request:
    return Request(
        url=URL.format(model=quote(model, safe="-._")),
        # The key goes in a header, not the ?key= query string, so it is never part of a URL.
        headers={"x-goog-api-key": keys["GEMINI_API_KEY"], "Content-Type": "application/json"},
        body={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"maxOutputTokens": MAX_OUTPUT_TOKENS},
        },
    )


def parse_response(data: dict) -> Reply:
    candidates = data.get("candidates") or []
    if not candidates or not isinstance(candidates[0], dict):
        blocked = (data.get("promptFeedback") or {}).get("blockReason")
        raise ProviderError(f"no answer{f' (blocked: {blocked})' if blocked else ''}")
    candidate = candidates[0]
    parts = (candidate.get("content") or {}).get("parts") or []
    # Thought summaries (part.thought true) are not the answer.
    text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and not p.get("thought"))
    usage = data.get("usageMetadata") or {}
    queries = (candidate.get("groundingMetadata") or {}).get("webSearchQueries") or []
    reason = candidate.get("finishReason")
    done = reason in (None, "STOP")
    return Reply(
        text=text,
        input_tokens=number(usage.get("promptTokenCount")),
        # Thinking tokens are billed as output.
        output_tokens=number(usage.get("candidatesTokenCount")) + number(usage.get("thoughtsTokenCount")),
        cached_input_tokens=number(usage.get("cachedContentTokenCount")),
        web_searches=len(queries) if isinstance(queries, list) else 0,
        finished=done,
        note="" if done else f"the reply stopped early ({reason})",
    )

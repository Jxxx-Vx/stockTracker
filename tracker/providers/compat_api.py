"""Any OpenAI-compatible endpoint (Ollama, LM Studio, OpenRouter, vLLM and similar): Chat Completions at a base URL.

No web search: the model works from the app's own data and headlines, which the prompt already carries.
"""

from tracker.providers.http import ProviderError, Reply, Request, number

MAX_TOKENS = 32_000


def build_request(prompt: str, model: str, keys: dict) -> Request:
    base = keys["OPENAI_COMPAT_BASE_URL"].rstrip("/")
    headers = {"Content-Type": "application/json"}
    if keys.get("OPENAI_COMPAT_API_KEY"):
        headers["Authorization"] = f"Bearer {keys['OPENAI_COMPAT_API_KEY']}"
    return Request(
        url=f"{base}/chat/completions",
        headers=headers,
        body={"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": MAX_TOKENS},
    )


def parse_response(data: dict) -> Reply:
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise ProviderError("no answer (the response had no choices)")
    choice = choices[0]
    content = (choice.get("message") or {}).get("content")
    if isinstance(content, list):  # a few servers send content parts
        content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    usage = data.get("usage") or {}
    reason = choice.get("finish_reason")
    done = reason in (None, "stop")
    return Reply(
        text=str(content or ""),
        input_tokens=number(usage.get("prompt_tokens")),
        output_tokens=number(usage.get("completion_tokens")),
        finished=done,
        note="" if done else f"the reply stopped early ({reason})",
    )

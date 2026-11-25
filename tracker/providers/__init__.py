"""Who writes the research: the Claude Code CLI (the original path, tracker.research runs it) or an AI API.

One interface for the API providers: `run_api(provider, prompt, model, keys, ...)` returns an ApiResult with the
three output files' contents, the token usage and the estimated cost. tracker.research then writes the .next files
and everything after (checks, promotion, orders, journal, status) is shared with the CLI path.

Providers:
- claude-cli: Claude Code headless, sandboxed (tracker.research.claude_command); usable when `claude` is on PATH.
- openai: the Responses API with web search; needs OPENAI_API_KEY.
- gemini: generateContent with Google Search grounding; needs GEMINI_API_KEY.
- anthropic: the Messages API with web search; needs ANTHROPIC_API_KEY.
- openai-compatible: Chat Completions at OPENAI_COMPAT_BASE_URL (OPENAI_COMPAT_API_KEY optional); no web search.

Keys come from tracker.providers.env and never leave this process: `status()` tells the page only whether each
provider is usable and which variable to set.
"""

import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

from tracker.providers import anthropic_api, compat_api, gemini_api, openai_api, output
from tracker.providers.env import load_keys
from tracker.providers.http import ProviderError, Post, Reply, checked
from tracker.providers.http import post as http_post

CLI = "claude-cli"
PRICES_FILE = Path(__file__).with_name("prices.toml")


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    models: tuple[tuple[str, str], ...]  # suggestions (id, label); the first is the default
    needs: tuple[str, ...] = ()  # the variables that must be set
    web_search: bool = True
    module: ModuleType | None = None
    setup: str = ""  # what to do when it isn't usable


CLAUDE_MODELS = (
    ("claude-opus-5-5", "Opus 5.5 (default, deepest)"),
    ("claude-sonnet-5-5", "Sonnet 5.5 (faster, cheaper)"),
    ("claude-haiku-5-5", "Haiku 5.5 (fastest, cheapest, lightest analysis)"),
)
PROVIDERS = {
    p.id: p
    for p in (
        Provider(CLI, "Claude Code (CLI)", CLAUDE_MODELS, setup="install Claude Code and log in"),
        Provider(
            "openai", "OpenAI (ChatGPT)",
            (
                ("gpt-6.2-sol", "GPT-6.2 Sol (default, balanced)"),
                ("gpt-6.2-astra", "GPT-6.2 Astra (deepest, priciest)"),
                ("gpt-6.1-terra", "GPT-6.1 Terra (cheaper)"),
                ("gpt-6-luna", "GPT-6 Luna (cheapest, lightest)"),
            ),
            needs=("OPENAI_API_KEY",), module=openai_api, setup="set OPENAI_API_KEY in .env",
        ),
        Provider(
            "gemini", "Google Gemini",
            (
                ("gemini-4-hydrogen", "Gemini 4 Hydrogen (default)"),
                ("gemini-4-neon", "Gemini 4 Neon (deeper, pricier)"),
                ("gemini-3.8-flash", "Gemini 3.8 Flash (faster, cheaper)"),
                ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite (cheapest, lightest)"),
            ),
            needs=("GEMINI_API_KEY",), module=gemini_api, setup="set GEMINI_API_KEY in .env",
        ),
        Provider(
            "anthropic", "Anthropic API (Claude)", CLAUDE_MODELS,
            needs=("ANTHROPIC_API_KEY",), module=anthropic_api, setup="set ANTHROPIC_API_KEY in .env",
        ),
        Provider(
            "openai-compatible", "OpenAI-compatible (Ollama, LM Studio, OpenRouter…)",
            (
                ("llama3.3", "llama3.3 (Ollama)"),
                ("qwen3", "qwen3 (Ollama)"),
                ("openai/gpt-6.2-sol", "openai/gpt-6.2-sol (OpenRouter)"),
            ),
            needs=("OPENAI_COMPAT_BASE_URL",), web_search=False, module=compat_api,
            setup="set OPENAI_COMPAT_BASE_URL in .env",
        ),
    )
}
PROVIDER_IDS = tuple(PROVIDERS)


def default_model(provider_id: str) -> str:
    return PROVIDERS[provider_id].models[0][0]


def model_label(model: str | None) -> str | None:
    """"Opus 5.5" for a suggested model, else the id as it is."""
    for provider in PROVIDERS.values():
        for model_id, label in provider.models:
            if model == model_id:
                return label.split(" (")[0]
    return model


def provider_label(provider_id: str | None) -> str | None:
    provider = PROVIDERS.get(provider_id or "")
    return provider.label if provider else provider_id


def usable(provider_id: str, keys: dict | None = None, which=None) -> tuple[bool, str]:
    """Whether a provider can run now, and a short note for the page ("key found", or what to set)."""
    provider = PROVIDERS.get(provider_id)
    if provider is None:
        return False, "unknown provider"
    if provider.id == CLI:
        installed = (which or shutil.which)("claude") is not None
        return (True, "installed") if installed else (False, "not installed (install Claude Code and log in)")
    keys = load_keys() if keys is None else keys
    missing = [name for name in provider.needs if not keys.get(name)]
    if missing:
        return False, f"no {'URL' if missing[0].endswith('_URL') else 'key'} (set {missing[0]} in .env)"
    return True, "URL set" if provider.id == "openai-compatible" else "key found"


def status(chosen: str, keys: dict | None = None, which=None) -> list[dict]:
    """Each provider for the page: id, label, whether it is usable, its note, web search and model suggestions.
    No key, URL or other value from the environment is in it."""
    keys = load_keys() if keys is None else keys
    rows = []
    for provider in PROVIDERS.values():
        ok, note = usable(provider.id, keys, which)
        rows.append({
            "id": provider.id,
            "label": provider.label,
            "usable": ok,
            "note": note,
            "chosen": provider.id == chosen,
            "web_search": provider.web_search,
            "models": [{"id": m, "label": label} for m, label in provider.models],
        })
    return rows


# --- Cost ----------------------------------------------------------------------


def load_prices(path: Path | None = None) -> dict:
    try:
        with open(path or PRICES_FILE, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def estimate_cost(provider_id: str, model: str, reply: Reply, prices: dict | None = None) -> float | None:
    """Dollars from the token counts and the price table; None when the model has no price (shown as unknown)."""
    prices = load_prices() if prices is None else prices
    rate = (prices.get(provider_id) or {}).get(model)
    if not isinstance(rate, dict) or not all(isinstance(rate.get(k), int | float) for k in ("input", "output")):
        return None
    cached_rate = rate.get("cached_input", rate["input"])
    uncached = max(reply.input_tokens - reply.cached_input_tokens, 0)
    tokens = uncached * rate["input"] + reply.cached_input_tokens * cached_rate + reply.output_tokens * rate["output"]
    per_search = (prices.get("search") or {}).get(provider_id) or 0
    return round(tokens / 1_000_000 + reply.web_searches * per_search, 4)


# --- One API run ---------------------------------------------------------------


@dataclass
class ApiResult:
    """An API run's outputs (None: the reply left that section out), usage and estimated cost."""

    analysis: str | None
    events: str | None
    orders: str | None
    summary: str
    reply: Reply
    cost_usd: float | None
    notes: list[str] = field(default_factory=list)
    raw_text: str = ""


def _call(post: Post, request, timeout_s: float) -> dict:
    return checked(*post(request.url, request.headers, request.body, timeout_s))


def run_api(
    provider_id: str, prompt: str, model: str, keys: dict, timeout_s: float, post: Post = http_post,
    prices: dict | None = None,
) -> ApiResult:
    """Send the prompt to an API provider and split its reply. Raises ProviderError (safe to show) or
    TimeoutError."""
    provider = PROVIDERS[provider_id]
    module = provider.module
    if module is None:
        raise ProviderError(f"{provider_id} is not an API provider")
    if module is anthropic_api:
        reply = _run_anthropic(prompt, model, keys, timeout_s, post)
    else:
        reply = module.parse_response(_call(post, module.build_request(prompt, model, keys), timeout_s))
    sections = output.split_reply(reply.text)
    notes = [reply.note] if reply.note else []
    if not provider.web_search:
        notes.append("no web search")
    return ApiResult(
        analysis=sections.get(output.ANALYSIS),
        events=sections.get(output.EVENTS),
        orders=sections.get(output.ORDERS),
        summary=(sections.get(output.SUMMARY) or "").strip(),
        reply=reply,
        cost_usd=estimate_cost(provider_id, model, reply, prices),
        notes=notes,
        raw_text=reply.text,
    )


def _run_anthropic(prompt: str, model: str, keys: dict, timeout_s: float, post: Post) -> Reply:
    """A Messages call, carried on while the turn is paused (pause_turn): the assistant's content goes back as is."""
    messages = [{"role": "user", "content": prompt}]
    total = Reply()
    for _ in range(anthropic_api.MAX_CONTINUATIONS + 1):
        reply = anthropic_api.parse_response(
            _call(post, anthropic_api.build_request(prompt, model, keys, messages), timeout_s)
        )
        total.add(reply)
        if reply.extra.get("stop_reason") != "pause_turn":
            return total
        messages = [*messages, {"role": "assistant", "content": reply.extra["content"]}]
    total.finished, total.note = False, "the search was still going after the last continuation"
    return total


__all__ = [
    "CLI", "PROVIDERS", "PROVIDER_IDS", "ApiResult", "ProviderError", "default_model", "estimate_cost", "load_keys",
    "model_label", "provider_label", "run_api", "status", "usable",
]

"""The research providers (tracker.providers): the .env parser and key loading, each API's request and response
shapes (recorded-style fakes, no network), cost estimates, the reply's sections, a full research run through an
API provider, the settings payload and the catch-up. No key ever reaches a payload, a status, a log or the
settings file."""

import json
from datetime import datetime

import pytest

from tests.conftest import FIXTURES
from tracker import dashboard, journal, providers, research, settings, startup
from tracker.config import paths
from tracker.market import PT
from tracker.providers import anthropic_api, compat_api, env, gemini_api, openai_api, output
from tracker.providers.http import ProviderError, Reply, error_message

NOW = datetime(2026, 11, 19, 5, 45, tzinfo=PT)
GOOD = (FIXTURES / "analysis_good.md").read_text(encoding="utf-8")
SECRET = "sk-test-SECRET-0123456789"
KEYS = {
    "OPENAI_API_KEY": SECRET, "GEMINI_API_KEY": SECRET, "ANTHROPIC_API_KEY": SECRET,
    "OPENAI_COMPAT_BASE_URL": "http://localhost:11434/v1/", "OPENAI_COMPAT_API_KEY": SECRET,
}
EVENTS = """[[event]]
date = 2026-11-24
title = "Upco product launch"
kind = "company"
impact = "medium"
tickers = ["UPCO"]
confirmed = true
source = "https://example.com/launch"
"""
ORDERS = '[{"symbol": "UPCO", "action": "buy", "style": "trend", "order": "market", "stop": 1, "expires": "gtc", "reason": "r"}]'


def reply_text(analysis=GOOD, events=EVENTS, orders=ORDERS, summary="Updated the stories."):
    parts = [("ANALYSIS_MD", analysis), ("EVENTS_TOML", events), ("ORDERS_JSON", orders), ("SUMMARY", summary)]
    return "".join(f"<<<{name}>>>\n{body}\n" for name, body in parts if body is not None) + "<<<END>>>\n"


# --- .env and keys ------------------------------------------------------------------


def test_parse_env_handles_comments_quotes_and_export():
    text = (
        "# a comment\n\nOPENAI_API_KEY=sk-1\nexport GEMINI_API_KEY = 'g k'\nANTHROPIC_API_KEY=\"a#b\"\n"
        "OPENAI_COMPAT_BASE_URL=http://x/v1 # local\nnot a line\n=nothing\n"
    )
    assert env.parse_env(text) == {
        "OPENAI_API_KEY": "sk-1", "GEMINI_API_KEY": "g k", "ANTHROPIC_API_KEY": "a#b",
        "OPENAI_COMPAT_BASE_URL": "http://x/v1",
    }


def test_load_keys_prefers_the_environment_and_reads_only_known_names(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("OPENAI_API_KEY=from-file\nGEMINI_API_KEY=g\nOTHER_SECRET=x\nANTHROPIC_API_KEY=\n", "utf-8")
    keys = env.load_keys({"OPENAI_API_KEY": "from-env", "PATH": "p"}, dotenv)
    assert keys == {"OPENAI_API_KEY": "from-env", "GEMINI_API_KEY": "g"}


def test_load_keys_without_a_file_is_empty(tmp_path):
    assert env.load_keys({}, tmp_path / "missing.env") == {}


def test_the_env_file_is_gitignored_and_the_example_ships():
    root = research.ROOT
    assert ".env" in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    example = (root / ".env.example").read_text(encoding="utf-8")
    for name in env.KEY_NAMES:
        assert f"{name}=" in example
    assert all(not value for value in env.parse_env(example).values()), "the example holds no real values"


# --- Usable or not, and what the page learns -----------------------------------------


def test_usable_says_what_is_missing():
    assert providers.usable("openai", {}) == (False, "no key (set OPENAI_API_KEY in .env)")
    assert providers.usable("gemini", {}) == (False, "no key (set GEMINI_API_KEY in .env)")
    assert providers.usable("openai-compatible", {}) == (False, "no URL (set OPENAI_COMPAT_BASE_URL in .env)")
    assert providers.usable("openai", KEYS) == (True, "key found")
    assert providers.usable("openai-compatible", {"OPENAI_COMPAT_BASE_URL": "http://x"}) == (True, "URL set")
    assert providers.usable("claude-cli", {}, which=lambda name: None)[0] is False
    assert providers.usable("claude-cli", {}, which=lambda name: "/bin/claude") == (True, "installed")
    assert providers.usable("nope", KEYS)[0] is False


def test_status_never_carries_a_key():
    rows = providers.status("openai", KEYS, which=lambda name: None)
    assert [r["id"] for r in rows] == list(providers.PROVIDER_IDS)
    assert SECRET not in json.dumps(rows) and "localhost" not in json.dumps(rows)
    assert next(r for r in rows if r["chosen"])["id"] == "openai"
    assert next(r for r in rows if r["id"] == "openai-compatible")["web_search"] is False


def test_settings_payload_shows_readiness_but_no_keys(home, monkeypatch):
    (home / ".env").write_text(f"OPENAI_API_KEY={SECRET}\n", encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY", SECRET)
    monkeypatch.setattr(env, "ENV_FILE", home / ".env")
    settings.save({"research_provider": "openai"})
    payload = dashboard.settings_payload()
    assert payload["research_provider"] == "openai" and payload["research_ready"] is True
    assert payload["research_model"] == "gpt-6.2-sol" and payload["research_note"] == "OpenAI (ChatGPT): key found"
    assert payload["models"][0]["id"] == "gpt-6.2-sol"
    notes = {row["id"]: row["note"] for row in payload["providers"]}
    assert notes["gemini"] == "key found" and notes["anthropic"] == "no key (set ANTHROPIC_API_KEY in .env)"
    assert SECRET not in json.dumps(payload)
    assert SECRET not in (home / "data" / "settings.json").read_text(encoding="utf-8")


def test_choosing_another_provider_resets_the_model(home):
    settings.save({"research_model": "claude-haiku-5-5"})
    assert settings.save({"research_provider": "gemini"})["research_model"] is None
    assert settings.research_model("claude-opus-5-5") == "gemini-4-hydrogen"
    assert settings.save({"research_provider": "gemini", "research_model": "gemini-4-neon"})["research_model"] == "gemini-4-neon"
    assert settings.save({"research_provider": "gemini"})["research_model"] == "gemini-4-neon", "same provider"
    settings.save({"research_provider": "claude-cli"})
    assert settings.research_model("claude-opus-5-5") == "claude-opus-5-5", "the CLI falls back to watchlist.toml"
    assert settings.research_provider() == "claude-cli"


# --- Request shapes -------------------------------------------------------------------


def test_openai_request():
    req = openai_api.build_request("P", "gpt-6.2-sol", KEYS)
    assert req.url == "https://api.openai.com/v1/responses"
    assert req.headers["Authorization"] == f"Bearer {SECRET}"
    assert req.body == {
        "model": "gpt-6.2-sol", "input": "P", "tools": [{"type": "web_search"}],
        "max_output_tokens": openai_api.MAX_OUTPUT_TOKENS, "store": False,
    }


def test_gemini_request_keeps_the_key_out_of_the_url():
    req = gemini_api.build_request("P", "gemini-4-hydrogen", KEYS)
    assert req.url == "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-hydrogen:generateContent"
    assert SECRET not in req.url and req.headers["x-goog-api-key"] == SECRET
    assert req.body["contents"] == [{"role": "user", "parts": [{"text": "P"}]}]
    assert req.body["tools"] == [{"google_search": {}}]
    assert "/" not in gemini_api.build_request("P", "../x?key=1", KEYS).url.split("models/")[1].split(":")[0]


def test_anthropic_request():
    req = anthropic_api.build_request("P", "claude-opus-5-5", KEYS)
    assert req.url == "https://api.anthropic.com/v1/messages"
    assert req.headers["x-api-key"] == SECRET and req.headers["anthropic-version"] == "2023-06-01"
    assert req.body["messages"] == [{"role": "user", "content": "P"}]
    assert req.body["tools"] == [{"type": "web_search_20260209", "name": "web_search", "max_uses": 40}]
    assert anthropic_api.search_tool("claude-haiku-5-5")["type"] == "web_search_20250305"


def test_compat_request_with_and_without_a_key():
    req = compat_api.build_request("P", "llama3.3", KEYS)
    assert req.url == "http://localhost:11434/v1/chat/completions"
    assert req.headers["Authorization"] == f"Bearer {SECRET}"
    assert req.body["messages"] == [{"role": "user", "content": "P"}] and "tools" not in req.body
    bare = compat_api.build_request("P", "llama3.3", {"OPENAI_COMPAT_BASE_URL": "http://h:1/v1"})
    assert "Authorization" not in bare.headers


# --- Response parsing (shapes as the docs give them) ---------------------------------


def test_openai_response():
    data = {
        "status": "completed",
        "output": [
            {"type": "web_search_call", "id": "ws_1", "status": "completed", "action": {"type": "search"}},
            {"type": "web_search_call", "id": "ws_2", "status": "completed"},
            {"type": "message", "content": [{"type": "output_text", "text": "Hello ", "annotations": []},
                                            {"type": "output_text", "text": "world"}]},
        ],
        "usage": {"input_tokens": 1000, "output_tokens": 200, "input_tokens_details": {"cached_tokens": 400}},
    }
    reply = openai_api.parse_response(data)
    assert (reply.text, reply.input_tokens, reply.output_tokens, reply.cached_input_tokens, reply.web_searches) == (
        "Hello world", 1000, 200, 400, 2)
    assert reply.finished
    cut = openai_api.parse_response(data | {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}})
    assert not cut.finished and "max_output_tokens" in cut.note


def test_gemini_response():
    data = {
        "candidates": [{
            "content": {"parts": [{"text": "thinking...", "thought": True}, {"text": "Hi"}, {"text": " there"}]},
            "finishReason": "STOP",
            "groundingMetadata": {"webSearchQueries": ["a", "b", "c"]},
        }],
        "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 100, "thoughtsTokenCount": 50},
    }
    reply = gemini_api.parse_response(data)
    assert (reply.text, reply.input_tokens, reply.output_tokens, reply.web_searches) == ("Hi there", 900, 150, 3)
    with pytest.raises(ProviderError, match="blocked: SAFETY"):
        gemini_api.parse_response({"promptFeedback": {"blockReason": "SAFETY"}})


def test_anthropic_response():
    data = {
        "content": [
            {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "q"}},
            {"type": "web_search_tool_result", "tool_use_id": "s1", "content": []},
            {"type": "text", "text": "Done."},
        ],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 500, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 50,
                  "output_tokens": 70, "server_tool_use": {"web_search_requests": 4}},
    }
    reply = anthropic_api.parse_response(data)
    assert (reply.text, reply.input_tokens, reply.cached_input_tokens, reply.output_tokens, reply.web_searches) == (
        "Done.", 600, 50, 70, 4)


def test_compat_response():
    data = {"choices": [{"message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3}}
    reply = compat_api.parse_response(data)
    assert (reply.text, reply.input_tokens, reply.output_tokens, reply.finished) == ("Hi", 10, 3, True)
    with pytest.raises(ProviderError):
        compat_api.parse_response({"choices": []})


def test_error_messages_come_from_the_body():
    assert error_message(401, {"error": {"message": "Incorrect API key provided"}}, "") == (
        "HTTP 401: Incorrect API key provided")
    assert error_message(400, [{"error": {"code": 400, "message": "API key not valid"}}], "") == (
        "HTTP 400: API key not valid")
    assert error_message(502, None, "<html>Bad gateway</html>") == "HTTP 502: <html>Bad gateway</html>"


# --- The reply's sections -------------------------------------------------------------


def test_split_reply_finds_each_section_and_strips_fences():
    text = "Sure!\n" + reply_text(orders="```json\n[]\n```")
    found = output.split_reply(text)
    assert found["ANALYSIS_MD"] == GOOD.strip() + "\n"
    assert found["EVENTS_TOML"] == EVENTS.strip() + "\n"
    assert found["ORDERS_JSON"] == "[]\n" and found["SUMMARY"] == "Updated the stories.\n"


def test_split_reply_leaves_out_missing_empty_and_unknown_sections():
    found = output.split_reply("<<<ANALYSIS_MD>>>\n\n<<<EVIL>>>\nrm -rf\n<<<ORDERS_JSON>>>\n[]\n")
    assert found == {"ORDERS_JSON": "[]\n"}
    assert output.split_reply("no markers at all") == {}


# --- Cost -----------------------------------------------------------------------------


def test_estimate_cost_from_the_price_table():
    reply = Reply(input_tokens=1_000_000, cached_input_tokens=200_000, output_tokens=100_000, web_searches=10)
    prices = {"search": {"openai": 0.01}, "openai": {"m": {"input": 2.0, "cached_input": 0.1, "output": 10.0}}}
    assert providers.estimate_cost("openai", "m", reply, prices) == pytest.approx(1.6 + 0.02 + 1.0 + 0.1)
    assert providers.estimate_cost("openai", "unlisted", reply, prices) is None


def test_the_shipped_price_table_prices_every_suggested_api_model():
    prices = providers.load_prices()
    for provider in providers.PROVIDERS.values():
        if provider.id in ("claude-cli", "openai-compatible"):
            continue
        for model, _ in provider.models:
            assert providers.estimate_cost(provider.id, model, Reply(input_tokens=1), prices) is not None, model


# --- run_api with a fake post ---------------------------------------------------------


class FakePost:
    """Answers each call with the next response and records the requests (never the network)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, body, timeout_s):
        self.calls.append({"url": url, "headers": headers, "body": body, "timeout_s": timeout_s})
        answer = self.responses.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def openai_ok(text):
    return 200, {"status": "completed", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": text}]}], "usage": {"input_tokens": 1000, "output_tokens": 100}}, ""


def test_run_api_openai_splits_the_reply_and_costs_it():
    post = FakePost(openai_ok(reply_text()))
    result = providers.run_api("openai", "P", "gpt-6.2-sol", KEYS, 60, post=post)
    assert result.analysis.startswith("## Big picture") and result.orders.strip() == ORDERS
    assert result.cost_usd == pytest.approx((1000 * 2 + 100 * 10) / 1e6)
    assert post.calls[0]["timeout_s"] == 60


def test_run_api_raises_a_safe_error():
    post = FakePost((401, {"error": {"message": "Incorrect API key provided: sk-tes***6789"}}, ""))
    with pytest.raises(ProviderError, match="HTTP 401"):
        providers.run_api("openai", "P", "gpt-6.2-sol", KEYS, 60, post=post)


def test_run_api_compat_notes_no_web_search_and_unknown_cost():
    post = FakePost((200, {"choices": [{"message": {"content": reply_text()}, "finish_reason": "stop"}]}, ""))
    result = providers.run_api("openai-compatible", "P", "llama3.3", KEYS, 60, post=post)
    assert result.notes == ["no web search"] and result.cost_usd is None


def test_run_api_anthropic_continues_a_paused_turn():
    paused = {"content": [{"type": "server_tool_use", "id": "s", "name": "web_search", "input": {}}],
              "stop_reason": "pause_turn", "usage": {"input_tokens": 10, "output_tokens": 1,
                                                     "server_tool_use": {"web_search_requests": 2}}}
    done = {"content": [{"type": "text", "text": reply_text()}], "stop_reason": "end_turn",
            "usage": {"input_tokens": 20, "output_tokens": 5}}
    post = FakePost((200, paused, ""), (200, done, ""))
    result = providers.run_api("anthropic", "P", "claude-opus-5-5", KEYS, 60, post=post)
    assert result.analysis and result.reply.input_tokens == 30 and result.reply.web_searches == 2
    second = post.calls[1]["body"]["messages"]
    assert second[0] == {"role": "user", "content": "P"} and second[1]["role"] == "assistant"
    assert second[1]["content"] == paused["content"]


def test_run_api_gemini():
    data = {"candidates": [{"content": {"parts": [{"text": reply_text()}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 10}}
    result = providers.run_api("gemini", "P", "gemini-4-hydrogen", KEYS, 60, post=FakePost((200, data, "")))
    assert result.events.startswith("[[event]]")


# --- A whole research run through an API provider -------------------------------------


@pytest.fixture
def research_home(home, monkeypatch):
    watchlist = home / "watchlist.toml"
    text = watchlist.read_text(encoding="utf-8").replace('model = "test-model"', 'model = "claude-opus-5-5"')
    watchlist.write_text(text, encoding="utf-8")
    (home / "analysis.md").write_text("## Big picture\n\nThe old analysis.\n", encoding="utf-8")
    monkeypatch.setitem(research.run_research.__kwdefaults__, "refresh", lambda **kwargs: False)
    return home


def test_a_run_through_openai_promotes_the_analysis(research_home):
    settings.save({"research_provider": "openai"})
    post = FakePost(openai_ok(reply_text()))
    st = research.run_research(now=lambda: NOW, post=post, keys=KEYS, runner=None)
    assert st["state"] == "done", st["message"]
    assert st["provider"] == "openai" and st["model"] == "gpt-6.2-sol"
    assert st["cost_usd"] == pytest.approx(0.003) and st["usage"]["input_tokens"] == 1000
    assert (research_home / "analysis.md").read_text(encoding="utf-8").strip() == GOOD.strip()
    assert (research_home / "data" / "events_research.toml").exists()
    assert st["orders"]["state"] == "applied"
    prompt = post.calls[0]["body"]["input"]
    assert "<<<ANALYSIS_MD>>>" in prompt and "You cannot read or write files" in prompt
    assert "<watchlist>" in prompt and "[[ticker]]" in prompt and "{{" not in prompt
    log = open(st["log"], encoding="utf-8").read()
    for text in (log, json.dumps(st), (research_home / "data" / "research_status.json").read_text("utf-8")):
        assert SECRET not in text
    entry = json.loads(next((research_home / "data").rglob("journal*/*.json")).read_text("utf-8")) \
        if list((research_home / "data").rglob("journal*/*.json")) else None
    if entry is not None:
        assert entry["provider"] == "openai"


def test_a_run_with_a_bad_reply_keeps_the_old_analysis(research_home):
    settings.save({"research_provider": "openai"})
    st = research.run_research(now=lambda: NOW, post=FakePost(openai_ok("Sorry, I can't.")), keys=KEYS, runner=None)
    assert st["state"] == "failed" and "no analysis section" in st["message"]
    assert "The old analysis." in (research_home / "analysis.md").read_text(encoding="utf-8")
    assert st["orders"]["state"] == "kept"


def test_a_run_without_a_key_fails_and_says_why(research_home):
    settings.save({"research_provider": "gemini"})
    st = research.run_research(now=lambda: NOW, post=FakePost(), keys={}, runner=None)
    assert st["state"] == "failed" and st["message"] == "Google Gemini: no key (set GEMINI_API_KEY in .env)"


def test_a_timed_out_api_run_is_recorded(research_home):
    settings.save({"research_provider": "anthropic"})
    st = research.run_research(now=lambda: NOW, post=FakePost(TimeoutError("slow")), keys=KEYS, runner=None)
    assert st["state"] == "failed" and st["message"].startswith("timed out after")


def test_a_run_without_web_search_says_so(research_home):
    settings.save({"research_provider": "openai-compatible", "research_model": "llama3.3"})
    answer = (200, {"choices": [{"message": {"content": reply_text()}, "finish_reason": "stop"}]}, "")
    post = FakePost(answer)
    st = research.run_research(now=lambda: NOW, post=post, keys=KEYS, runner=None)
    assert st["state"] == "done" and "no web search" in st["message"] and st["cost_usd"] is None
    assert "no web search on this run" in post.calls[0]["body"]["messages"][0]["content"]


# --- Catch-up ---------------------------------------------------------------------------


def test_catch_up_skips_when_the_provider_isnt_usable(home, no_launches):
    settings.save({"research_provider": "openai"})
    result = startup.catch_up(datetime(2026, 11, 19, 9, 0, tzinfo=PT))
    assert result.startswith("skipped: OpenAI (ChatGPT) isn't usable: no key") and no_launches == []


@pytest.mark.launches
def test_catch_up_runs_with_a_usable_api_provider(home, monkeypatch, no_launches):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    settings.save({"research_provider": "openai"})
    result = startup.catch_up(datetime(2026, 11, 19, 9, 0, tzinfo=PT))
    assert result.startswith("launched") and no_launches[0][0] == "research"

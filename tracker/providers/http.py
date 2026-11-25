"""The one HTTP call the API providers make, and the shapes they share.

Plain `requests`: no vendor SDK. `post` is injectable, so tests pass a fake and nothing touches the network.
A key travels only in a request header; error messages are built from the response body's message, never from
the request, so a key can't end up in a status, a log or the page.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

import requests

ERROR_MAX_CHARS = 240
CONNECT_TIMEOUT_SECONDS = 20


class ProviderError(Exception):
    """A provider call that failed; the message is safe to show and to log."""


@dataclass
class Request:
    url: str
    headers: dict
    body: dict


@dataclass
class Reply:
    """What one API call gave back: the text, the token counts and how many web searches it ran."""

    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    web_searches: int = 0
    finished: bool = True  # False: the reply was cut short (a token limit) or paused (Anthropic's pause_turn)
    note: str = ""
    extra: dict = field(default_factory=dict)

    def add(self, other: "Reply") -> None:
        """Fold a continuation's reply into this one: the text and counts add up, the end state is the latest."""
        self.text += other.text
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cached_input_tokens += other.cached_input_tokens
        self.web_searches += other.web_searches
        self.finished, self.note, self.extra = other.finished, other.note, other.extra


# (url, headers, json body, timeout seconds) -> (HTTP status, parsed JSON or None, a short text of the body)
Post = Callable[[str, dict, dict, float], tuple[int, object, str]]


def post(url: str, headers: dict, body: dict, timeout_s: float) -> tuple[int, object, str]:
    """POST JSON; raises TimeoutError past `timeout_s` and ProviderError when the server can't be reached."""
    try:
        response = requests.post(url, headers=headers, json=body, timeout=(CONNECT_TIMEOUT_SECONDS, timeout_s))
    except requests.Timeout:
        raise TimeoutError(f"no answer within {timeout_s:.0f} s") from None
    except requests.RequestException as exc:
        # The exception's text can hold the URL; the class name is enough and holds nothing private.
        raise ProviderError(f"could not reach the provider ({type(exc).__name__})") from None
    try:
        data = response.json()
    except ValueError:
        data = None
    return response.status_code, data, (response.text or "")[:ERROR_MAX_CHARS]


def error_message(status: int, data: object, text: str) -> str:
    """"HTTP 401: Incorrect API key provided" from an error response's usual shapes."""
    if isinstance(data, list) and data and isinstance(data[0], dict):  # Gemini sometimes wraps errors in a list
        data = data[0]
    detail = ""
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            detail = str(error.get("message") or error.get("type") or "")
        elif isinstance(error, str):
            detail = error
        detail = detail or str(data.get("message") or "")
    detail = " ".join((detail or text or "no details").split())
    return f"HTTP {status}: {detail}"[:ERROR_MAX_CHARS]


def checked(status: int, data: object, text: str) -> dict:
    """The response body as a dict; ProviderError for an error status or a body that isn't a JSON object."""
    if status >= 400:
        raise ProviderError(error_message(status, data, text))
    if not isinstance(data, dict):
        raise ProviderError(f"HTTP {status}: the answer was not JSON")
    return data


def number(value) -> int:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0

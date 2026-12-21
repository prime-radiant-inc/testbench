"""One call to Anthropic's Messages API, made with the standard library.

A call that meets a passing trouble (a busy or rate-limited provider, a connection that
fails, times out or is cut while the answer is read, an answer that is not a JSON object, a
finished answer with no text that is not blank) is tried again after each wait in
`RETRY_WAITS_S`. Any other failure ends the call at once. No failure's message holds the key.
"""

import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from testbench.usage import ZERO, TokenCounts, classify_anthropic

MESSAGES_PATH = "/v1/messages"
MESSAGES_URL = f"https://api.anthropic.com{MESSAGES_PATH}"
API_VERSION = "2026-10-21"
MAX_TOKENS = 16000
EFFORT = "low"
TIMEOUT_S = 120.0
RETRY_WAITS_S = (2.0, 4.0, 8.0, 16.0)  # so at most five tries
PASSING_STATUSES = frozenset({408, 409, 429, *range(500, 600)})


@dataclass(frozen=True)
class Answer:
    text: str
    tokens: TokenCounts
    seconds: float  # from the first try's start to the answer


class ModelCallFailed(Exception):
    """The call got no usable answer; the message says why and never holds the key."""


class _TryAgain(Exception):
    """A try met a passing trouble; the message says what it was. `tokens` is what the try's
    answer used, when it said."""

    def __init__(self, words: str, tokens: TokenCounts | None = None) -> None:
        super().__init__(words)
        self.tokens = tokens


def redact_secret(text: str, key: str) -> str:
    """Scrub `key` from `text` if `key` is non-empty."""
    return text.replace(key, "[REDACTED]") if key else text


def ask(
    key: str,
    model: str,
    system: str,
    content: str,
    *,
    schema: Mapping[str, object] | None = None,
    url: str = MESSAGES_URL,
    sleep: Callable[[float], None] = time.sleep,
    on_tokens: Callable[[TokenCounts], None] | None = None,
) -> Answer:
    """Send one request and return the answer's text and the token counts of every try whose
    answer gave them, so a discarded answer's cost is counted too."""
    output_config: dict[str, object] = {"effort": EFFORT}
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": dict(schema)}
    body = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": content}],
        "output_config": output_config,
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={
            "content-type": "application/json",
            "x-api-key": key,
            "anthropic-version": API_VERSION,
        },
        method="POST",
    )
    start = time.monotonic()
    tries = len(RETRY_WAITS_S) + 1
    spent = ZERO
    last = ""
    for wait in (*RETRY_WAITS_S, None):
        try:
            text, tokens = _try_once(request, key)
        except _TryAgain as trouble:
            last = redact_secret(str(trouble), key)
            if trouble.tokens is not None and on_tokens is not None:
                on_tokens(trouble.tokens)
            spent += trouble.tokens or ZERO
        except ModelCallFailed as error:
            raise ModelCallFailed(redact_secret(str(error), key)) from None
        else:
            if on_tokens is not None:
                on_tokens(tokens)
            return Answer(text, spent + tokens, time.monotonic() - start)
        if wait is None:
            break
        sleep(wait)
    raise ModelCallFailed(f"no usable answer after {tries} tries; the last: {last}")


def _try_once(request: urllib.request.Request, key: str = "") -> tuple[str, TokenCounts]:
    try:
        response = urllib.request.urlopen(request, timeout=TIMEOUT_S)
    except urllib.error.HTTPError as error:
        try:
            body = error.read()
        except (OSError, http.client.HTTPException):
            body = b""  # an error answer that cannot be read is named by its status alone
        failure = redact_secret(_failure_words(error.code, body), key)
        if error.code in PASSING_STATUSES:
            raise _TryAgain(failure) from None
        raise ModelCallFailed(failure) from None
    except urllib.error.URLError as error:
        raise _TryAgain(redact_secret(_unreached_words(error.reason), key)) from None
    except (OSError, http.client.HTTPException) as error:
        raise _TryAgain(redact_secret(_unreached_words(error), key)) from None
    with response:
        try:
            raw = response.read()
        except TimeoutError as error:
            raise _TryAgain(redact_secret(_unreached_words(error), key)) from None
        except (OSError, http.client.HTTPException) as error:
            raise _TryAgain(
                redact_secret(
                    f"the connection was cut while the answer was being read: {error}", key
                )
            ) from None
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise _TryAgain("the provider answered 200 with a body that is not a JSON object")
    return _read_answer(answer)


def _read_answer(answer: Mapping[str, object]) -> tuple[str, TokenCounts]:
    stop = answer.get("stop_reason")
    if stop != "end_turn":
        raise ModelCallFailed(f"the provider's answer stopped with {stop}, not end_turn")
    blocks = answer.get("content")
    texts = [
        block["text"]
        for block in (blocks if isinstance(blocks, list) else [])
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
        and block["text"].strip()
    ]
    usage = answer.get("usage")
    tokens = _tokens(usage) if isinstance(usage, dict) else None
    if not texts:
        raise _TryAgain(f"the provider's answer has no text (stop reason {stop})", tokens)
    if tokens is None:
        raise ModelCallFailed("the provider's answer has no usage")
    return texts[0], tokens


def _tokens(usage: Mapping[str, object]) -> TokenCounts:
    try:
        return classify_anthropic(usage)
    except ValueError:
        raise ModelCallFailed("the provider's answer has usage that cannot be read") from None


def _failure_words(status: int, raw: bytes) -> str:
    """Name the status and, when the body is the provider's error object, its type and message."""
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict) and "type" in error and "message" in error:
        return f"the provider answered {status} ({error['type']}: {error['message']})"
    return f"the provider answered {status}"


def _unreached_words(reason: object) -> str:
    """Say in plain words that no answer came, with the standard library's reason."""
    if isinstance(reason, TimeoutError):
        return f"the provider did not answer within {TIMEOUT_S:g} seconds: {reason}"
    return f"the provider could not be reached: {reason}"

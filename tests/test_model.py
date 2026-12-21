import socket
from typing import Any

import pytest
from conftest import MESSAGES_USAGE as USAGE
from conftest import MessagesServer, message

import testbench.model
from testbench.model import MESSAGES_PATH, Answer, ModelCallFailed, ask
from testbench.usage import classify_anthropic

KEY = "k-123"
SCHEMA = {"type": "object", "properties": {"picked": {"type": "array"}}}
SLOW_ANSWER_S = 0.3


@pytest.fixture
def provider(messages_server: MessagesServer) -> MessagesServer:
    """The stand-in provider every call here is made to."""
    return messages_server


def provider_error(kind: str, words: str) -> dict[str, object]:
    return {"type": "error", "error": {"type": kind, "message": words}}


class Sleeps:
    """Records each wait instead of sleeping."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def ask_provider(provider: MessagesServer, sleeps: Sleeps | None = None,
                 **kwargs: Any) -> Answer:
    return ask(KEY, "m", "S", "C", url=provider.url + MESSAGES_PATH, sleep=sleeps or Sleeps(),
               **kwargs)


def unused_port_url() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1/messages"


def test_a_call_sends_the_documented_request(provider: MessagesServer) -> None:
    provider.answer(200, message())
    ask_provider(provider)
    [request] = provider.requests
    assert request.path == "/v1/messages"
    assert request.headers["content-type"] == "application/json"
    assert request.headers["x-api-key"] == "k-123"
    assert request.headers["anthropic-version"] == "2026-10-21"
    assert request.body == {
        "model": "m",
        "max_tokens": 16000,
        "system": "S",
        "messages": [{"role": "user", "content": "C"}],
        "output_config": {"effort": "low"},
    }


def test_a_schema_asks_for_json(provider: MessagesServer) -> None:
    provider.answer(200, message())
    ask_provider(provider, schema=SCHEMA)
    assert provider.requests[0].body["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": SCHEMA},
    }


def test_the_answer_is_the_text_block_and_the_usage(provider: MessagesServer) -> None:
    provider.answer(
        200,
        message(
            content=[{"type": "thinking", "thinking": "..."}, {"type": "text", "text": "hello"}]
        ),
    )
    answer = ask_provider(provider)
    assert answer.text == "hello"
    assert answer.tokens == classify_anthropic(USAGE)
    assert answer.seconds >= 0


def test_a_busy_provider_is_asked_again(provider: MessagesServer) -> None:
    provider.answer(529, provider_error("overloaded_error", "Overloaded"))
    provider.answer(200, message())
    sleeps = Sleeps()
    answer = ask_provider(provider, sleeps)
    assert answer.text == "hello"
    assert sleeps.waits == [2.0]
    assert len(provider.requests) == 2


def test_it_gives_up_after_five_tries(provider: MessagesServer) -> None:
    for _ in range(5):
        provider.answer(529, provider_error("overloaded_error", "Overloaded"))
    sleeps = Sleeps()
    with pytest.raises(
        ModelCallFailed, match=r"the provider answered 529 \(overloaded_error: Overloaded\)"
    ):
        ask_provider(provider, sleeps)
    assert sleeps.waits == [2.0, 4.0, 8.0, 16.0]
    assert len(provider.requests) == 5


def test_a_rate_limit_is_asked_again(provider: MessagesServer) -> None:
    provider.answer(429, provider_error("rate_limit_error", "Slow down"))
    provider.answer(200, message())
    sleeps = Sleeps()
    assert ask_provider(provider, sleeps).text == "hello"
    assert sleeps.waits == [2.0]


@pytest.mark.parametrize("status", [408, 409, 500, 503])
def test_other_passing_troubles_are_asked_again(provider: MessagesServer, status: int) -> None:
    provider.answer(status, provider_error("api_error", "Trouble"))
    provider.answer(200, message())
    sleeps = Sleeps()
    assert ask_provider(provider, sleeps).text == "hello"
    assert sleeps.waits == [2.0]


def test_a_refused_request_is_not_asked_again(provider: MessagesServer) -> None:
    provider.answer(400, provider_error("invalid_request_error", "bad"))
    sleeps = Sleeps()
    with pytest.raises(ModelCallFailed, match=r"400 \(invalid_request_error: bad\)"):
        ask_provider(provider, sleeps)
    assert len(provider.requests) == 1
    assert sleeps.waits == []


def test_a_failing_answer_that_is_not_the_error_object_names_the_status(
    provider: MessagesServer,
) -> None:
    for _ in range(5):
        provider.answer(502, "<html>Bad Gateway</html>")
    with pytest.raises(ModelCallFailed, match=r"the provider answered 502$"):
        ask_provider(provider)


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
def test_an_answer_that_did_not_end_its_turn_fails(provider: MessagesServer, stop: str) -> None:
    provider.answer(200, message(stop=stop))
    with pytest.raises(ModelCallFailed, match=stop):
        ask_provider(provider)
    assert len(provider.requests) == 1


NO_TEXT = message(content=[{"type": "thinking", "thinking": "..."}])


def test_an_answer_with_no_text_is_asked_again(provider: MessagesServer) -> None:
    provider.answer(200, NO_TEXT)
    provider.answer(200, message())
    sleeps = Sleeps()
    assert ask_provider(provider, sleeps).text == "hello"
    assert sleeps.waits == [2.0]


def test_answers_with_no_text_fail_after_five_tries(provider: MessagesServer) -> None:
    for _ in range(5):
        provider.answer(200, NO_TEXT)
    sleeps = Sleeps()
    with pytest.raises(ModelCallFailed, match=r"no text \(stop reason end_turn\)"):
        ask_provider(provider, sleeps)
    assert sleeps.waits == [2.0, 4.0, 8.0, 16.0]
    assert len(provider.requests) == 5


@pytest.mark.parametrize("blank", ["", " \n "])
def test_an_answer_whose_text_is_blank_is_asked_again(provider: MessagesServer, blank: str) -> None:
    provider.answer(200, message(content=[{"type": "text", "text": blank}]))
    provider.answer(200, message())
    sleeps = Sleeps()
    assert ask_provider(provider, sleeps).text == "hello"
    assert sleeps.waits == [2.0]


def test_the_tokens_of_a_discarded_answer_are_counted(provider: MessagesServer) -> None:
    discarded = {"input_tokens": 10, "output_tokens": 500}
    provider.answer(200, message(content=[{"type": "thinking", "thinking": "..."}],
                                 usage=discarded))
    provider.answer(200, message())
    answer = ask_provider(provider)
    assert answer.tokens == classify_anthropic(discarded) + classify_anthropic(USAGE)


def test_an_answer_with_no_usage_fails(provider: MessagesServer) -> None:
    provider.answer(200, message(usage=None))
    with pytest.raises(ModelCallFailed, match="no usage"):
        ask_provider(provider)
    assert len(provider.requests) == 1


def test_an_answer_whose_usage_cannot_be_read_fails(provider: MessagesServer) -> None:
    provider.answer(200, message(usage={**USAGE, "output_tokens": "many"}))
    with pytest.raises(
        ModelCallFailed, match=r"^the provider's answer has usage that cannot be read$"
    ):
        ask_provider(provider)
    assert len(provider.requests) == 1


def test_a_passing_trouble_whose_body_is_cut_off_is_asked_again(provider: MessagesServer) -> None:
    provider.cut_short = 1
    provider.answer(529, provider_error("overloaded_error", "Overloaded"))
    provider.answer(200, message())
    sleeps = Sleeps()
    assert ask_provider(provider, sleeps).text == "hello"
    assert sleeps.waits == [2.0]


def test_a_refusal_whose_body_is_cut_off_is_named_by_its_status(provider: MessagesServer) -> None:
    provider.cut_short = 1
    provider.answer(400, provider_error("invalid_request_error", "bad"))
    with pytest.raises(ModelCallFailed, match=r"^the provider answered 400$"):
        ask_provider(provider)
    assert len(provider.requests) == 1


def test_a_body_that_is_not_json_is_asked_again(provider: MessagesServer) -> None:
    provider.answer(200, "<html>")
    provider.answer(200, message())
    sleeps = Sleeps()
    assert ask_provider(provider, sleeps).text == "hello"
    assert sleeps.waits == [2.0]


def test_a_json_body_that_is_not_an_object_is_asked_again(provider: MessagesServer) -> None:
    provider.answer(200, [message()])
    provider.answer(200, message())
    sleeps = Sleeps()
    assert ask_provider(provider, sleeps).text == "hello"
    assert sleeps.waits == [2.0]


def test_a_body_that_is_never_json_fails_after_five_tries(provider: MessagesServer) -> None:
    for _ in range(5):
        provider.answer(200, "<html>")
    with pytest.raises(ModelCallFailed, match="not a JSON object"):
        ask_provider(provider)
    assert len(provider.requests) == 5


def test_a_provider_that_cannot_be_reached_fails_after_five_tries() -> None:
    sleeps = Sleeps()
    with pytest.raises(ModelCallFailed, match="the provider could not be reached: .*refused"):
        ask(KEY, "m", "S", "C", url=unused_port_url(), sleep=sleeps)
    assert sleeps.waits == [2.0, 4.0, 8.0, 16.0]


def test_a_connection_cut_while_the_answer_is_read_is_asked_again(provider: MessagesServer) -> None:
    provider.cut_short = 1
    provider.answer(200, message())
    provider.answer(200, message())
    sleeps = Sleeps()
    assert ask_provider(provider, sleeps).text == "hello"
    assert sleeps.waits == [2.0]
    assert len(provider.requests) == 2


def test_connections_cut_while_the_answer_is_read_say_so(provider: MessagesServer) -> None:
    provider.cut_short = 5
    for _ in range(5):
        provider.answer(200, message())
    with pytest.raises(
        ModelCallFailed, match="the last: the connection was cut while the answer was being read: "
    ):
        ask_provider(provider)
    assert len(provider.requests) == 5


def test_a_provider_that_does_not_answer_in_time_is_asked_again(
    provider: MessagesServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(testbench.model, "TIMEOUT_S", SLOW_ANSWER_S / 5)
    provider.seconds = SLOW_ANSWER_S
    for _ in range(5):
        provider.answer(200, message())
    sleeps = Sleeps()
    with pytest.raises(
        ModelCallFailed, match=r"the provider did not answer within .* seconds: timed out"
    ):
        ask_provider(provider, sleeps)
    assert sleeps.waits == [2.0, 4.0, 8.0, 16.0]


def test_no_failure_names_the_key(provider: MessagesServer) -> None:
    provider.answer(400, provider_error("invalid_request_error", "bad"))
    with pytest.raises(ModelCallFailed) as refused:
        ask_provider(provider)
    for _ in range(5):
        provider.answer(529, provider_error("overloaded_error", "Overloaded"))
    with pytest.raises(ModelCallFailed) as busy:
        ask_provider(provider)
    with pytest.raises(ModelCallFailed) as unreachable:
        ask(KEY, "m", "S", "C", url=unused_port_url(), sleep=Sleeps())
    for error in (refused.value, busy.value, unreachable.value):
        assert "k-123" not in str(error)

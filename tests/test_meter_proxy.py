import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from stub_upstream import ANTHROPIC_STREAM, OPENAI_STREAM, SLOW_FINISH_S, StubUpstream

import testbench.meter_proxy
from testbench.meter_proxy import (
    CALLER_CLOSED_ERROR,
    METER_STOPPED_ERROR,
    inject_stream_usage,
    join_upstream_path,
    make_server,
    usage_from_anthropic_sse,
    usage_from_gemini_sse,
    usage_from_json,
    usage_from_openai_chat_sse,
    usage_from_openai_sse,
)

KEY = "REAL-KEY"
POLL_S = 0.01
LINE_WAIT_S = 10
PROMPT_EXIT_S = 2
PROXY_SCRIPT = Path(testbench.meter_proxy.__file__)


class RunningProxy:
    """A meter proxy serving on a free port in a thread."""

    def __init__(self, upstream: str, provider: str, log_path: Path) -> None:
        self.log_path = log_path
        self._server = make_server(0, upstream, provider, KEY, log_path)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": POLL_S}, daemon=True
        )
        self._thread.start()

    def log_lines(self) -> list[dict[str, Any]]:
        return read_log(self.log_path)

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def upstream() -> Iterator[StubUpstream]:
    stub = StubUpstream()
    stub.start()
    yield stub
    stub.stop()


@pytest.fixture
def proxy(upstream: StubUpstream, tmp_path: Path) -> Iterator[RunningProxy]:
    running = RunningProxy(upstream.url, "openai", tmp_path / "meter.jsonl")
    yield running
    running.stop()


@pytest.fixture
def anthropic_proxy(upstream: StubUpstream, tmp_path: Path) -> Iterator[RunningProxy]:
    running = RunningProxy(upstream.url, "anthropic", tmp_path / "meter.jsonl")
    yield running
    running.stop()


def read_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def wait_for_line(path: Path) -> dict[str, Any]:
    """The log's first line, once it is written."""
    deadline = time.monotonic() + LINE_WAIT_S
    while not (lines := read_log(path)):
        assert time.monotonic() < deadline, "no log line was written"
        time.sleep(POLL_S)
    return lines[0]


def hang_up_after_first_event(url: str, path: str) -> None:
    """Post a request and close the connection once the reply's first event has arrived."""
    host, port = url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port))) as caller:
        caller.sendall(f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\n{{}}"
                       .encode())
        received = b""
        while b"\n\n" not in received:
            received += caller.recv(65536)


def post_with_status(url: str, body: bytes, headers: dict[str, str]) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def post(url: str, body: bytes, headers: dict[str, str]) -> bytes:
    status, received = post_with_status(url, body, headers)
    assert status == 200
    return received


def post_ignoring_errors(url: str, body: bytes, headers: dict[str, str]) -> None:
    try:
        post_with_status(url, body, headers)
    except (OSError, http.client.HTTPException):
        pass


def get_with_status(url: str, headers: dict[str, str]) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_body_and_stream_pass_through_unchanged(proxy, upstream):
    body = b'{"model":"gpt-6.1-sol","stream":true,"input":"hi"}'
    received = post(proxy.url + "/v1/responses", body, {"Authorization": "Bearer placeholder"})
    assert upstream.last.body == body
    assert received == upstream.openai_stream_bytes


def test_openai_credential_is_replaced(proxy, upstream):
    post(proxy.url + "/v1/responses", b"{}", {"Authorization": "Bearer placeholder"})
    assert upstream.last.headers["authorization"] == "Bearer REAL-KEY"


def test_anthropic_credential_is_replaced_and_beta_headers_kept(anthropic_proxy, upstream):
    post(anthropic_proxy.url + "/v1/messages?beta=true", b"{}",
         {"x-api-key": "placeholder", "Authorization": "Bearer placeholder",
          "anthropic-beta": "b1", "anthropic-version": "2023-06-01"})
    h = upstream.last.headers
    assert h["x-api-key"] == "REAL-KEY" and "authorization" not in h
    assert h["anthropic-beta"] == "b1" and h["anthropic-version"] == "2023-06-01"
    assert upstream.last.path == "/v1/messages?beta=true"


def test_a_repeated_request_header_reaches_upstream_with_every_value(anthropic_proxy,
                                                                    upstream):
    host, port = anthropic_proxy.url.removeprefix("http://").split(":")
    connection = http.client.HTTPConnection(host, int(port))
    connection.putrequest("POST", "/v1/messages")
    connection.putheader("anthropic-beta", "b1")
    connection.putheader("anthropic-beta", "b2")
    connection.putheader("Content-Length", "2")
    connection.endheaders(b"{}")
    assert connection.getresponse().read() == ANTHROPIC_STREAM
    connection.close()
    assert upstream.last.headers["anthropic-beta"] == "b1, b2"


def test_openai_usage_logged(proxy, upstream):
    post(proxy.url + "/v1/responses", b"{}", {})
    line = proxy.log_lines()[-1]
    assert line["response_id"] == "resp_1" and line["model"] == "gpt-6.1-sol"
    assert line["usage"]["input_tokens"] == 14003 and line["status"] == 200
    assert set(line) == {"t_start", "t_first_byte", "t_end", "method", "path", "status",
                         "provider", "model", "response_id", "usage", "subagent",
                         "thread", "parent_thread", "error"}


def test_anthropic_usage_merges_start_and_delta(anthropic_proxy, upstream):
    post(anthropic_proxy.url + "/v1/messages", b"{}", {})
    usage = anthropic_proxy.log_lines()[-1]["usage"]
    assert usage == {"input_tokens": 42, "cache_creation_input_tokens": 100,
                     "cache_read_input_tokens": 900, "output_tokens": 57}


def test_subagent_headers_are_recorded(proxy, upstream):
    post(proxy.url + "/v1/responses", b"{}",
         {"x-openai-subagent": "collab_spawn", "x-codex-parent-thread-id": "T-main",
          "x-codex-window-id": "T-child:0"})
    line = proxy.log_lines()[-1]
    assert (line["subagent"], line["parent_thread"], line["thread"]) == (True, "T-main", "T-child")


def test_key_is_never_logged(proxy, upstream):
    post(proxy.url + "/v1/responses", b"{}", {"Authorization": "Bearer placeholder"})
    assert "REAL-KEY" not in proxy.log_path.read_text()


def test_stream_without_usage_is_unknown(proxy, upstream):
    post(proxy.url + "/nousage", b"{}", {})
    assert proxy.log_lines()[-1]["usage"] is None


def test_error_response_logged_with_unknown_usage(proxy, upstream):
    status, _ = post_with_status(proxy.url + "/error", b"{}", {})
    line = proxy.log_lines()[-1]
    assert status == 429 and line["status"] == 429
    assert line["usage"] is None and line["error"] == "slow down"


def test_cut_stream_logged_and_proxy_survives(proxy, upstream):
    post_ignoring_errors(proxy.url + "/cut", b"{}", {})
    assert proxy.log_lines()[-1]["usage"] is None
    post(proxy.url + "/v1/responses", b"{}", {})
    assert proxy.log_lines()[-1]["response_id"] == "resp_1"


def test_websocket_upgrade_is_refused_and_logged(proxy, upstream):
    status, _ = get_with_status(proxy.url + "/v1/responses",
                                {"Upgrade": "websocket", "Connection": "Upgrade"})
    assert status == 404
    assert proxy.log_lines()[-1]["error"] == "websocket upgrade refused"


def test_openai_json_reply_usage_logged(proxy, upstream):
    received = post(proxy.url + "/json/openai", b"{}", {})
    assert received == upstream.openai_json_bytes
    line = proxy.log_lines()[-1]
    assert line["response_id"] == "resp_2" and line["model"] == "gpt-6.1-sol"
    assert line["usage"] == {"input_tokens": 120, "input_tokens_details": {"cached_tokens": 100},
                             "output_tokens": 9,
                             "output_tokens_details": {"reasoning_tokens": 4}}


def test_anthropic_json_reply_usage_logged(anthropic_proxy, upstream):
    received = post(anthropic_proxy.url + "/json/anthropic", b"{}", {})
    assert received == upstream.anthropic_json_bytes
    line = anthropic_proxy.log_lines()[-1]
    assert line["response_id"] == "msg_2" and line["model"] == "claude-opus-5-5"
    assert line["usage"] == {"input_tokens": 7, "cache_creation_input_tokens": 0,
                             "cache_read_input_tokens": 300, "output_tokens": 12}


def test_json_reply_without_usage_is_unknown(proxy, upstream):
    post(proxy.url + "/json/nousage", b"{}", {})
    line = proxy.log_lines()[-1]
    assert line["usage"] is None and line["response_id"] == "resp_3"
    assert line["error"] is None


def test_chunked_request_body_reaches_upstream_whole(proxy, upstream):
    body = b'{"model":"gpt-6.1-sol","input":"hi"}'
    host, port = proxy.url.removeprefix("http://").split(":")
    connection = http.client.HTTPConnection(host, int(port))
    connection.request("POST", "/v1/responses", body=iter([body[:10], body[10:]]),
                       encode_chunked=True)
    assert connection.getresponse().read() == OPENAI_STREAM
    connection.close()
    assert upstream.last.body == body


def test_openai_parser_records_id_and_model_when_usage_is_missing():
    cut = OPENAI_STREAM[: len(OPENAI_STREAM) // 2].decode()
    assert usage_from_openai_sse(cut) == {
        "response_id": "resp_1", "model": "gpt-6.1-sol", "usage": None}


def test_anthropic_parser_returns_none_without_message_events():
    assert usage_from_anthropic_sse("event: ping\ndata: {\"type\": \"ping\"}\n\n") is None
    assert usage_from_anthropic_sse(ANTHROPIC_STREAM.decode())["response_id"] == "msg_1"


def test_anthropic_sse_requires_integer_output_tokens_in_delta():
    stream = (
        'event: message_start\ndata: {"type": "message_start", "message": {"id": "msg_1", '
        '"model": "claude-opus-5-5", "usage": {"input_tokens": 50, "output_tokens": 1}}}\n\n'
        'event: message_delta\ndata: {"type": "message_delta", "delta": {"stop_reason": null}, '
        '"usage": {"cache_read_input_tokens": 10}}\n\n'
    )
    parsed = usage_from_anthropic_sse(stream)
    assert parsed is not None
    assert parsed["usage"] is None


def test_unreachable_upstream_gets_502_and_is_logged(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    running = RunningProxy(f"http://127.0.0.1:{closed_port}", "openai", tmp_path / "m.jsonl")
    try:
        status, _ = post_with_status(running.url + "/v1/responses", b"{}", {})
        line = running.log_lines()[-1]
        assert status == 502 and line["status"] is None
        assert line["usage"] is None and line["error"].startswith("ConnectionRefusedError")
    finally:
        running.stop()


def test_anthropic_stream_cut_after_message_start_is_unknown(anthropic_proxy, upstream):
    post_ignoring_errors(anthropic_proxy.url + "/cut/anthropic", b"{}", {})
    line = anthropic_proxy.log_lines()[-1]
    assert line["usage"] is None and line["error"] is not None
    assert line["response_id"] == "msg_1" and line["model"] == "claude-opus-5-5"


def test_anthropic_stream_ending_in_error_event_is_unknown(anthropic_proxy, upstream):
    post(anthropic_proxy.url + "/error/anthropic", b"{}", {})
    line = anthropic_proxy.log_lines()[-1]
    assert line["usage"] is None and line["status"] == 200
    assert line["response_id"] == "msg_1" and line["model"] == "claude-opus-5-5"


@pytest.mark.parametrize("key", ["REAL-KEY\n", "REAL KEY", "REAL-KEY\x00", " REAL-KEY"])
def test_malformed_key_is_rejected_without_echoing_it(key, upstream, tmp_path):
    with pytest.raises(ValueError) as raised:
        make_server(0, upstream.url, "openai", key, tmp_path / "m.jsonl")
    assert "REAL" not in str(raised.value)


def test_unexpected_failure_is_logged_by_type_only_and_not_printed(proxy, upstream, capfd):
    host, port = proxy.url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port))) as caller:
        caller.sendall(b"POST /v1/responses HTTP/1.1\r\nHost: x\r\n"
                       b"Content-Length: secret-value\r\n\r\n")
        reply = caller.recv(65536)
    line = proxy.log_lines()[-1]
    assert line["error"] == "ValueError" and line["status"] is None
    assert reply.startswith(b"HTTP/1.1 502")
    captured = capfd.readouterr()
    assert captured.err == "" and "secret-value" not in proxy.log_path.read_text()


def test_server_listens_on_loopback_only(upstream, tmp_path):
    server = make_server(0, upstream.url, "openai", KEY, tmp_path / "m.jsonl")
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.server_close()


def test_reply_the_caller_hung_up_on_is_read_to_the_end_for_its_usage(proxy, upstream):
    started = time.monotonic()
    hang_up_after_first_event(proxy.url, "/slow")
    line = wait_for_line(proxy.log_path)
    assert time.monotonic() - started >= SLOW_FINISH_S
    assert line["error"] == CALLER_CLOSED_ERROR and line["status"] == 200
    assert line["usage"]["input_tokens"] == 14003 and line["response_id"] == "resp_1"
    assert len(proxy.log_lines()) == 1


def test_reply_still_unfinished_at_the_limit_is_logged_with_unknown_usage(proxy, upstream,
                                                                         monkeypatch):
    monkeypatch.setattr(testbench.meter_proxy, "READ_AFTER_CALLER_LEFT_S", 1)
    started = time.monotonic()
    hang_up_after_first_event(proxy.url, "/stall")
    line = wait_for_line(proxy.log_path)
    assert time.monotonic() - started < 5
    assert line["error"] == CALLER_CLOSED_ERROR and line["status"] == 200
    assert line["usage"] is None and line["response_id"] == "resp_1"
    assert len(proxy.log_lines()) == 1


def test_anthropic_final_usage_sent_after_the_caller_left_is_logged(anthropic_proxy, upstream):
    hang_up_after_first_event(anthropic_proxy.url, "/slow/anthropic")
    line = wait_for_line(anthropic_proxy.log_path)
    assert line["error"] == CALLER_CLOSED_ERROR and line["status"] == 200
    assert line["usage"] == {"input_tokens": 42, "cache_creation_input_tokens": 100,
                             "cache_read_input_tokens": 900, "output_tokens": 57}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


# Runs the proxy with READ_AFTER_CALLER_LEFT_S set to argv[2] seconds.
WITH_LIMIT = ("import sys; sys.path.insert(0, sys.argv[1]); import meter_proxy; "
              "meter_proxy.READ_AFTER_CALLER_LEFT_S = float(sys.argv[2]); meter_proxy.main()")
SHORT_LIMIT_S = 2


def run_proxy_process(
    argv: list[str], upstream: StubUpstream, tmp_path: Path
) -> Iterator[tuple[subprocess.Popen[bytes], str]]:
    """The proxy run as its own process, as in the meter container, and its URL."""
    port = free_port()
    env = {**os.environ, "METER_UPSTREAM": upstream.url, "METER_PROVIDER": "openai",
           "METER_KEY": KEY, "METER_LOG": str(tmp_path / "meter.jsonl"), "METER_PORT": str(port)}
    process = subprocess.Popen([sys.executable, *argv], env=env,
                               stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
    deadline = time.monotonic() + LINE_WAIT_S
    while True:
        try:
            socket.create_connection(("127.0.0.1", port)).close()
            break
        except ConnectionRefusedError:
            assert time.monotonic() < deadline, "the proxy did not start listening"
            time.sleep(POLL_S)
    yield process, f"http://127.0.0.1:{port}"
    process.kill()
    process.wait()


@pytest.fixture
def proxy_process(
    upstream: StubUpstream, tmp_path: Path
) -> Iterator[tuple[subprocess.Popen[bytes], str]]:
    yield from run_proxy_process([str(PROXY_SCRIPT)], upstream, tmp_path)


@pytest.fixture
def short_limit_proxy_process(
    upstream: StubUpstream, tmp_path: Path
) -> Iterator[tuple[subprocess.Popen[bytes], str]]:
    argv = ["-c", WITH_LIMIT, str(PROXY_SCRIPT.parent), str(SHORT_LIMIT_S)]
    yield from run_proxy_process(argv, upstream, tmp_path)


def stop_and_wait(process: subprocess.Popen[bytes], within_s: float, repeats: int = 0) -> float:
    """Send SIGTERM, and `repeats` more a moment apart, as `timeout` in the meter container
    passes it on more than once; return how long the process took to exit, asserting it
    exited cleanly."""
    sent = time.monotonic()
    process.send_signal(signal.SIGTERM)
    for _ in range(repeats):
        time.sleep(0.2)
        process.send_signal(signal.SIGTERM)
    process.wait(timeout=within_s)
    assert process.returncode == 0
    assert process.stderr is not None and process.stderr.read() == b""
    return time.monotonic() - sent


def test_sigterm_lets_a_reply_being_read_after_the_caller_left_reach_its_log_line(
    proxy_process, tmp_path
):
    process, url = proxy_process
    hang_up_after_first_event(url, "/slow")
    took = stop_and_wait(process, LINE_WAIT_S)
    assert took >= SLOW_FINISH_S
    (line,) = read_log(tmp_path / "meter.jsonl")
    assert line["error"] == CALLER_CLOSED_ERROR and line["usage"]["input_tokens"] == 14003


def test_a_repeated_sigterm_still_lets_the_reply_reach_its_log_line(proxy_process, tmp_path):
    process, url = proxy_process
    hang_up_after_first_event(url, "/slow")
    stop_and_wait(process, LINE_WAIT_S, repeats=2)
    (line,) = read_log(tmp_path / "meter.jsonl")
    assert line["error"] == CALLER_CLOSED_ERROR and line["usage"]["input_tokens"] == 14003


def test_sigterm_with_nothing_in_progress_exits_promptly(proxy_process):
    process, _ = proxy_process
    assert stop_and_wait(process, PROMPT_EXIT_S) < PROMPT_EXIT_S


def test_sigterm_with_an_idle_kept_alive_connection_exits_promptly(proxy_process):
    process, url = proxy_process
    host, port = url.removeprefix("http://").split(":")
    connection = http.client.HTTPConnection(host, int(port))
    connection.request("POST", "/v1/responses", body=b"{}")
    assert connection.getresponse().read() == OPENAI_STREAM
    try:
        assert stop_and_wait(process, PROMPT_EXIT_S) < PROMPT_EXIT_S
    finally:
        connection.close()


def test_sigterm_cuts_a_reply_whose_provider_sends_nothing_more_at_the_limit(
    short_limit_proxy_process, tmp_path
):
    process, url = short_limit_proxy_process
    hang_up_after_first_event(url, "/silent")
    took = stop_and_wait(process, LINE_WAIT_S)
    assert SHORT_LIMIT_S <= took < SHORT_LIMIT_S + 1
    (line,) = read_log(tmp_path / "meter.jsonl")
    assert line["error"] == METER_STOPPED_ERROR and line["usage"] is None
    assert line["status"] == 200 and line["response_id"] == "resp_1"


def test_sigterm_cuts_a_reply_still_running_at_the_limit(short_limit_proxy_process, tmp_path):
    """The provider's next bytes come after the stop, so the meter sees the caller leave late;
    the stop's limit, not the caller's, ends the reply."""
    process, url = short_limit_proxy_process
    hang_up_after_first_event(url, "/late")
    took = stop_and_wait(process, LINE_WAIT_S)
    assert SHORT_LIMIT_S <= took < SHORT_LIMIT_S + 1
    (line,) = read_log(tmp_path / "meter.jsonl")
    assert line["error"] == METER_STOPPED_ERROR and line["usage"] is None


def test_a_relay_that_connects_after_the_cut_sends_the_provider_nothing(
    short_limit_proxy_process, upstream, tmp_path
):
    """The relay reads the request body before it connects, so a body sent after the cut
    makes its connection to the provider complete after the cut."""
    process, url = short_limit_proxy_process
    host, port = url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port))) as caller:
        caller.sendall(b"POST /silent HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\n")
        time.sleep(0.5)  # the request is being relayed when the stop begins
        # The cut is made at the stop's limit, which starts up to one poll of `serve_forever`
        # (0.5 s) after the signal; the body follows it.
        body_after_cut = threading.Timer(SHORT_LIMIT_S + 1.5, caller.sendall, args=(b"{}",))
        body_after_cut.start()
        took = stop_and_wait(process, LINE_WAIT_S)
        body_after_cut.join()
        reply = caller.recv(65536)
    assert took < SHORT_LIMIT_S + 2.5
    assert reply.startswith(b"HTTP/1.1 502") and upstream.requests == []
    (line,) = read_log(tmp_path / "meter.jsonl")
    assert line["error"] == METER_STOPPED_ERROR and line["status"] is None
    assert line["usage"] is None


def test_a_log_line_that_cannot_be_written_does_not_hold_up_the_stop(proxy_process, tmp_path):
    process, url = proxy_process
    (tmp_path / "meter.jsonl").mkdir()  # the log cannot be opened
    post_ignoring_errors(url + "/cut", b"{}", {"x-trace": "header-value-7"})
    sent = time.monotonic()
    process.send_signal(signal.SIGTERM)
    process.wait(timeout=PROMPT_EXIT_S)
    assert time.monotonic() - sent < PROMPT_EXIT_S
    # The failed log write is printed as the server's traceback for the request.
    assert process.stderr is not None
    printed = process.stderr.read().decode()
    assert "IsADirectoryError" in printed
    assert KEY not in printed and "header-value-7" not in printed and "Python-urllib" not in printed


def test_join_upstream_path_strips_overlapping_version_across_v1_v4_and_coding():
    assert join_upstream_path("/api/v1", "/v1/chat/completions") == "/api/v1/chat/completions"
    assert join_upstream_path("/api/paas/v4", "/v1/chat/completions") == "/api/paas/v4/chat/completions"
    assert join_upstream_path("/coding/v1", "/v1/chat/completions") == "/coding/v1/chat/completions"
    assert join_upstream_path("/coding", "/v1/messages") == "/coding/v1/messages"
    assert join_upstream_path("", "/v1/responses") == "/v1/responses"
    assert (
        join_upstream_path("/v1", "/v1beta/models/gemini-4-neon:generateContent")
        == "/v1/v1beta/models/gemini-4-neon:generateContent"
    )


def test_proxy_strips_inbound_x_goog_api_key_and_key_query_and_buffers_chunked_error_redaction(
    tmp_path,
):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen_requests: list[tuple[str, list[tuple[str, str]]]] = []
    secret = "real-secret-key"

    class GeminiStubHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            seen_requests.append((self.path, list(self.headers.items())))
            self.send_response(401, "Unauthorized")
            self.send_header("Content-Type", "application/json")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            p1 = b'{"error":{"message":"bad key real-secret'
            p2 = b'-key rejected"}}'
            for part in (p1, p2):
                self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), GeminiStubHandler)
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()
    log_path = tmp_path / "meter.jsonl"
    meter_srv = make_server(
        0, f"http://127.0.0.1:{srv.server_address[1]}", "google-gemini", secret, log_path
    )
    meter_thread = threading.Thread(target=meter_srv.serve_forever, daemon=True)
    meter_thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", meter_srv.server_address[1])
        conn.request(
            "POST",
            "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse&key=placeholder",
            body=b"{}",
            headers={
                "X-Goog-Api-Key": "placeholder",
                "x-goog-api-key": "duplicate-placeholder",
                "Authorization": "Bearer placeholder",
            },
        )
        resp = conn.getresponse()
        body = resp.read()
        assert resp.status == 401
        assert resp.getheader("Transfer-Encoding") is None
        assert int(resp.getheader("Content-Length") or "-1") == len(body)
        conn.close()
    finally:
        meter_srv.shutdown()
        meter_srv.server_close()
        srv.shutdown()
        srv.server_close()

    assert secret.encode() not in body and b"[REDACTED]" in body
    assert len(seen_requests) == 1
    up_path, up_headers = seen_requests[0]
    assert up_path == "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse"
    goog_headers = [(k, v) for k, v in up_headers if k.lower() == "x-goog-api-key"]
    assert goog_headers == [("x-goog-api-key", secret)]
    assert not any(k.lower() == "authorization" for k, _ in up_headers)
    record = read_log(log_path)[-1]
    assert record["path"] == "/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse"
    assert record["status"] == 401
    assert secret not in (record["error"] or "") and "[REDACTED]" in (record["error"] or "")


def test_openai_chat_merges_include_usage_supports_choices_zero_usage_and_marks_truncated_stream_none(
    tmp_path,
):
    from stub_upstream import sse_event

    merged = json.loads(
        inject_stream_usage(
            b'{"model":"glm-5.3","stream":true,"stream_options":{"continuous":true}}'
        )
    )
    assert merged["stream_options"] == {"continuous": True, "include_usage": True}
    added = json.loads(inject_stream_usage(b'{"model":"glm-5.3","stream":true}'))
    assert added["stream_options"] == {"include_usage": True}
    untouched = b'{"model":"glm-5.3","messages":[]}'
    assert inject_stream_usage(untouched) == untouched

    top_sse = (
        sse_event("msg", {"id": "c1", "model": "z-ai/glm-5.3", "choices": [{"delta": {"content": "hi"}}]})
        + sse_event(
            "msg",
            {
                "id": "c1",
                "model": "z-ai/glm-5.3",
                "choices": [],
                "usage": {"prompt_tokens": 100, "completion_tokens": 12},
            },
        )
        + b"data: [DONE]\n\n"
    ).decode()
    assert usage_from_openai_chat_sse(top_sse) == {
        "response_id": "c1",
        "model": "z-ai/glm-5.3",
        "usage": {"prompt_tokens": 100, "completion_tokens": 12},
    }

    kimi_sse = (
        sse_event(
            "msg",
            {
                "id": "k1",
                "model": "kimi-for-coding",
                "choices": [{"index": 0, "delta": {}, "usage": {"prompt_tokens": 80, "completion_tokens": 9}}],
            },
        )
        + b"data: [DONE]\n\n"
    ).decode()
    assert usage_from_openai_chat_sse(kimi_sse) == {
        "response_id": "k1",
        "model": "kimi-for-coding",
        "usage": {"prompt_tokens": 80, "completion_tokens": 9},
    }

    truncated = sse_event(
        "msg",
        {"id": "c2", "model": "glm-5.3", "choices": [{"delta": {"content": "cut"}}]},
    ).decode()
    assert usage_from_openai_chat_sse(truncated) == {
        "response_id": "c2",
        "model": "glm-5.3",
        "usage": None,
    }


def test_google_gemini_takes_last_usage_metadata_requires_finish_reason_on_sse_and_parses_json_array():
    from stub_upstream import sse_event

    sse = (
        sse_event(
            "message",
            {
                "responseId": "g1",
                "modelVersion": "gemini-4-neon",
                "candidates": [{"content": {"parts": [{"text": "a"}]}}],
                "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 5},
            },
        )
        + sse_event(
            "message",
            {
                "responseId": "g1",
                "modelVersion": "gemini-4-neon",
                "candidates": [{"content": {"parts": [{"text": "b"}]}, "finishReason": "STOP"}],
                "usageMetadata": {
                    "promptTokenCount": 500,
                    "toolUsePromptTokenCount": 40,
                    "candidatesTokenCount": 35,
                    "thoughtsTokenCount": 10,
                },
            },
        )
    ).decode()
    assert usage_from_gemini_sse(sse, "/v1beta/models/gemini-4-neon:streamGenerateContent") == {
        "response_id": "g1",
        "model": "gemini-4-neon",
        "usage": {
            "promptTokenCount": 500,
            "toolUsePromptTokenCount": 40,
            "candidatesTokenCount": 35,
            "thoughtsTokenCount": 10,
        },
    }

    no_finish = sse_event(
        "message",
        {
            "responseId": "g2",
            "candidates": [{"content": {"parts": [{"text": "a"}]}}],
            "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 5},
        },
    ).decode()
    assert usage_from_gemini_sse(
        no_finish, "/v1beta/models/gemini-4-neon:streamGenerateContent"
    ) == {"response_id": "g2", "model": "gemini-4-neon", "usage": None}

    arr = json.dumps(
        [
            {"candidates": [{"content": {"parts": [{"text": "a"}]}}]},
            {
                "responseId": "g3",
                "candidates": [{"finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 3},
            },
        ]
    )
    assert usage_from_json(arr, "/v1beta/models/gemini-4-carbon:generateContent") == {
        "response_id": "g3",
        "model": "gemini-4-carbon",
        "usage": {"promptTokenCount": 10, "candidatesTokenCount": 3},
    }

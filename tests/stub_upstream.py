"""A stand-in model provider for the meter proxy tests.

It records each request's path, headers and body, and replies according to the path:
`/v1/responses` streams an OpenAI Responses stream, `/v1/messages` streams an Anthropic
Messages stream, `/error` replies 429, `/cut` sends half a stream and closes the socket,
and `/nousage` streams events that carry no usage. `/json/openai`, `/json/anthropic` and
`/json/nousage` reply with a non-streamed JSON body. `/cut/anthropic` sends the Anthropic
`message_start` and closes the socket; `/error/anthropic` streams `message_start`, then an
in-stream `error` event, and ends cleanly.

`/slow` and `/slow/anthropic` send a stream's first event, then two progress events, and the
rest of the stream, with its usage, `SLOW_FINISH_S` later: a caller that hangs up after the
first event has left before the usage is sent. `/stall` sends the same opening and then
nothing more until the stub is stopped. `/silent` sends only the first event until the stub is
stopped; `/late` sends the first event and, `LATE_START_S` later, a progress event every
`LATE_EVERY_S` until the stub is stopped or the caller goes.
"""

import json
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def sse_event(name: str, data: dict[str, object]) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()


OPENAI_STREAM = sse_event(
    "response.created",
    {"type": "response.created", "response": {"id": "resp_1", "model": "gpt-6.1-sol"}},
) + sse_event(
    "response.completed",
    {
        "type": "response.completed",
        "response": {
            "id": "resp_1",
            "model": "gpt-6.1-sol",
            "usage": {
                "input_tokens": 14003,
                "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 14000},
                "output_tokens": 75,
            },
        },
    },
)

ANTHROPIC_STREAM = (
    sse_event(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "model": "claude-opus-5-5",
                "usage": {
                    "input_tokens": 42,
                    "cache_creation_input_tokens": 100,
                    "cache_read_input_tokens": 900,
                    "output_tokens": 1,
                },
            },
        },
    )
    + sse_event("message_delta", {"type": "message_delta", "usage": {"output_tokens": 57}})
    + sse_event("message_stop", {"type": "message_stop"})
)

NO_USAGE_STREAM = sse_event(
    "response.output_text.delta", {"type": "response.output_text.delta", "delta": "hi"}
) + sse_event("response.output_text.done", {"type": "response.output_text.done", "text": "hi"})

OPENAI_JSON_BODY = json.dumps({
    "id": "resp_2",
    "object": "response",
    "model": "gpt-6.1-sol",
    "usage": {
        "input_tokens": 120,
        "input_tokens_details": {"cached_tokens": 100},
        "output_tokens": 9,
        "output_tokens_details": {"reasoning_tokens": 4},
    },
}).encode()

ANTHROPIC_JSON_BODY = json.dumps({
    "id": "msg_2",
    "type": "message",
    "model": "claude-opus-5-5",
    "usage": {
        "input_tokens": 7,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 300,
        "output_tokens": 12,
    },
}).encode()

NO_USAGE_JSON_BODY = json.dumps({"id": "resp_3", "model": "gpt-6.1-sol"}).encode()

ANTHROPIC_MESSAGE_START = ANTHROPIC_STREAM.split(b"\n\n")[0] + b"\n\n"

ANTHROPIC_IN_STREAM_ERROR = ANTHROPIC_MESSAGE_START + sse_event(
    "error", {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
)

OPENAI_PROGRESS = sse_event(
    "response.output_text.delta", {"type": "response.output_text.delta", "delta": "hi"}
)
ANTHROPIC_PROGRESS = sse_event(
    "content_block_delta",
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hi"}},
)
# The progress events come after a pause, so a caller that hangs up on the first event has
# gone before they are written, and apart, so the first draws the caller's reset before the
# second is written.
FIRST_EVENT_PAUSE_S = 0.5
PROGRESS_PAUSE_S = 0.1
SLOW_FINISH_S = 2.5
LATE_START_S = 1.5
LATE_EVERY_S = 0.2

ERROR_BODY = json.dumps({"error": {"message": "slow down"}}).encode()


@dataclass
class RecordedRequest:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


class StubUpstream:
    def __init__(self) -> None:
        self.requests: list[RecordedRequest] = []
        self.released = threading.Event()
        self.openai_stream_bytes = OPENAI_STREAM
        self.anthropic_stream_bytes = ANTHROPIC_STREAM
        self.openai_json_bytes = OPENAI_JSON_BODY
        self.anthropic_json_bytes = ANTHROPIC_JSON_BODY
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler_class())
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )

    @property
    def last(self) -> RecordedRequest:
        return self.requests[-1]

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.released.set()
        self._server.shutdown()
        self._server.server_close()

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                self._reply()

            def do_POST(self) -> None:
                self._reply()

            def _reply(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                headers = {name.lower(): value for name, value in self.headers.items()}
                stub.requests.append(RecordedRequest(self.command, self.path, headers, body))
                route = self.path.split("?", 1)[0]
                if route == "/v1/responses":
                    self._stream(OPENAI_STREAM)
                elif route == "/v1/messages":
                    self._stream(ANTHROPIC_STREAM)
                elif route == "/nousage":
                    self._stream(NO_USAGE_STREAM)
                elif route == "/cut":
                    self._stream_cut(OPENAI_STREAM[: len(OPENAI_STREAM) // 2])
                elif route == "/cut/anthropic":
                    self._stream_cut(ANTHROPIC_MESSAGE_START)
                elif route == "/error/anthropic":
                    self._stream(ANTHROPIC_IN_STREAM_ERROR)
                elif route == "/json/openai":
                    self._json(200, OPENAI_JSON_BODY)
                elif route == "/json/anthropic":
                    self._json(200, ANTHROPIC_JSON_BODY)
                elif route == "/json/nousage":
                    self._json(200, NO_USAGE_JSON_BODY)
                elif route == "/error":
                    self._json(429, ERROR_BODY)
                elif route == "/slow":
                    self._stream_slowly(OPENAI_STREAM, OPENAI_PROGRESS, finish=True)
                elif route == "/slow/anthropic":
                    self._stream_slowly(ANTHROPIC_STREAM, ANTHROPIC_PROGRESS, finish=True)
                elif route == "/stall":
                    self._stream_slowly(OPENAI_STREAM, OPENAI_PROGRESS, finish=False)
                elif route == "/silent":
                    self._start_stream()
                    self._write_chunk(OPENAI_STREAM.split(b"\n\n")[0] + b"\n\n")
                    stub.released.wait()
                elif route == "/late":
                    self._stream_late()
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            def _json(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _start_stream(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()

            def _write_chunk(self, data: bytes) -> None:
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

            def _stream(self, events: bytes) -> None:
                self._start_stream()
                for event in events.split(b"\n\n")[:-1]:
                    self._write_chunk(event + b"\n\n")
                self.wfile.write(b"0\r\n\r\n")

            def _stream_slowly(self, events: bytes, progress: bytes, finish: bool) -> None:
                first, rest = events.split(b"\n\n", 1)
                self._start_stream()
                self._write_chunk(first + b"\n\n")
                time.sleep(FIRST_EVENT_PAUSE_S)
                self._write_chunk(progress)
                time.sleep(PROGRESS_PAUSE_S)
                self._write_chunk(progress)
                if not finish:
                    stub.released.wait()
                    return
                time.sleep(SLOW_FINISH_S)
                for event in rest.split(b"\n\n")[:-1]:
                    self._write_chunk(event + b"\n\n")
                self.wfile.write(b"0\r\n\r\n")

            def _stream_late(self) -> None:
                self._start_stream()
                self._write_chunk(OPENAI_STREAM.split(b"\n\n")[0] + b"\n\n")
                if stub.released.wait(LATE_START_S):
                    return
                try:
                    while not stub.released.wait(LATE_EVERY_S):
                        self._write_chunk(OPENAI_PROGRESS)
                except OSError:
                    self.close_connection = True

            def _stream_cut(self, partial: bytes) -> None:
                self._start_stream()
                self._write_chunk(partial)
                self.close_connection = True

        return Handler

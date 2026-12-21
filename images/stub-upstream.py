#!/usr/bin/env python3
"""A stand-in OpenAI provider on 127.0.0.1:9999 for runs that must not call a real model.

`STUB_UPSTREAM_HOST` sets the address it listens on instead, so that a test can reach it from
another container's network, as a real provider is reached.

`/v1/responses` streams the same two-event Responses stream as the meter proxy tests
(`tests/stub_upstream.py`); any other path gets 404. The image holds this file by itself, so
the stream and the slow replies are copied here rather than imported, and kept equal by hand.

`/slow/v1/responses` sends the first event, then two progress events, and the rest of the
stream, with its usage, about three seconds after the first: a caller that hangs up after the
first event has left before the usage is sent. `/stall/v1/responses` sends the same opening
and then nothing more.
"""

import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 9999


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

OPENAI_PROGRESS = sse_event(
    "response.output_text.delta", {"type": "response.output_text.delta", "delta": "hi"}
)
# The progress events come after a pause, so a caller that hangs up on the first event has
# gone before they are written, and apart, so the first draws the caller's reset before the
# second is written.
FIRST_EVENT_PAUSE_S = 0.5
PROGRESS_PAUSE_S = 0.1
SLOW_FINISH_S = 2.5
STALL_S = 3600


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        route = self.path.split("?", 1)[0]
        if route not in ("/v1/responses", "/slow/v1/responses", "/stall/v1/responses"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        events = [event + b"\n\n" for event in OPENAI_STREAM.split(b"\n\n")[:-1]]
        if route != "/v1/responses":
            self.write_chunk(events.pop(0))
            time.sleep(FIRST_EVENT_PAUSE_S)
            self.write_chunk(OPENAI_PROGRESS)
            time.sleep(PROGRESS_PAUSE_S)
            self.write_chunk(OPENAI_PROGRESS)
            time.sleep(STALL_S if route == "/stall/v1/responses" else SLOW_FINISH_S)
        for event in events:
            self.write_chunk(event)
        self.wfile.write(b"0\r\n\r\n")

    def write_chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()


if __name__ == "__main__":
    host = os.environ.get("STUB_UPSTREAM_HOST", "127.0.0.1")
    ThreadingHTTPServer((host, PORT), Handler).serve_forever()

"""A pass-through proxy that meters model calls.

It sits between a coding-agent CLI and the model provider. It swaps the caller's
placeholder credential for the real key, passes the request and the streamed response
through unchanged, and writes one JSON line per request with the provider's own usage.
A line's `status` is the status the provider returned, or null when none arrived (the
caller then gets the proxy's own 502). A refused WebSocket upgrade, which never reaches
the provider, is logged with status 404. When the caller hangs up during the reply, the rest of
the reply is still read, to learn its usage, and the line's `error` says the caller closed.

On SIGTERM it stops accepting connections and gives every request it is relaying up to
`READ_AFTER_CALLER_LEFT_S` to reach its log line. It then cuts the provider connections of
those still reading, which are logged with usage null, and exits. A kept-alive connection with
no request in progress does not hold it up.

Standard library only, in one file: it is copied into the meter image by itself.

Configured by environment: METER_UPSTREAM (base URL), METER_PROVIDER (openai or
anthropic), METER_KEY, METER_LOG, METER_PORT (default 8787).
"""

import http.client
import json
import os
import re
import signal
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus, urlsplit

DEFAULT_PORT = 8787
UPSTREAM_TIMEOUT_S = 600
READ_SIZE = 65536
MAX_ERROR_BUFFER = 1024 * 1024

WIRE_ALIASES = {
    "openai": "openai-responses",
    "openai-responses": "openai-responses",
    "anthropic": "anthropic-messages",
    "anthropic-messages": "anthropic-messages",
    "openai-chat": "openai-chat",
    "google-gemini": "google-gemini",
}

# Headers that describe one connection, not the message, so they are never forwarded.
HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
CREDENTIAL_HEADERS = {"authorization", "x-api-key", "x-goog-api-key"}
# Headers the proxy sets itself on the upstream request.
REPLACED_REQUEST_HEADERS = HOP_BY_HOP_HEADERS | CREDENTIAL_HEADERS | {
    "host",
    "content-length",
    "accept-encoding",
}
REPLACED_RESPONSE_HEADERS = HOP_BY_HOP_HEADERS | {"content-length"}
REFUSED_UPGRADE_ERROR = "websocket upgrade refused"
CALLER_CLOSED_ERROR = "caller closed the connection before the reply ended"
METER_STOPPED_ERROR = "meter stopped before the reply ended"
# A provider reports a call's usage only at the end of its reply, so when the caller hangs up
# the reply is still read, for up to this long, to learn the usage.
READ_AFTER_CALLER_LEFT_S = 60
# A cut read ends at once, and a relay that connects to the provider after the cut ends without
# sending it anything. This bounds the exit for a relay still connecting to the provider; one
# that has not connected by then leaves no log line, but the provider has nothing to bill.
AFTER_CUT_S = 5


def normalize_wire_format(provider: str) -> str:
    """Return canonical meter wire format for `provider`, accepting legacy aliases."""
    wire = WIRE_ALIASES.get(provider)
    if wire is None:
        raise ValueError(
            "provider must be one of openai-responses, anthropic-messages, openai-chat, "
            f"or google-gemini, not {provider!r}"
        )
    return wire


def redact_secret(text: str, secret: str) -> str:
    """Replace any non-empty literal `secret` occurrence with `[REDACTED]`."""
    return text.replace(secret, "[REDACTED]") if secret else text


def strip_key_query(path: str) -> str:
    """Remove `key=...` query parameters while leaving remaining parameters intact."""
    base, sep, query = path.partition("?")
    if not sep:
        return path
    kept = [
        seg
        for seg in query.split("&")
        if seg and unquote_plus(seg.split("=", 1)[0]).lower() != "key"
    ]
    return f"{base}?{'&'.join(kept)}" if kept else base


def join_upstream_path(upstream_path: str, request_path: str) -> str:
    """Join upstream base path and request path, stripping overlapping leading `/vN` segment."""
    req_path, sep, query = request_path.partition("?")
    base = upstream_path.rstrip("/")
    if re.search(r"/v\d+$", base):
        req_path = re.sub(r"^/v\d+(?=/|$)", "", req_path)
    if req_path:
        joined = f"{base}{req_path if req_path.startswith('/') else '/' + req_path}"
    else:
        joined = base or "/"
    return f"{joined}?{query}" if sep else joined


def inject_stream_usage(body: bytes) -> bytes:
    """Ensure streaming OpenAI Chat payloads request final usage in `stream_options`."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return body
    if not isinstance(data, dict) or data.get("stream") is not True:
        return body
    opts = data.get("stream_options")
    if opts is None:
        data["stream_options"] = {"include_usage": True}
    elif isinstance(opts, dict):
        data["stream_options"] = {**opts, "include_usage": True}
    else:
        return body
    return json.dumps(data, separators=(",", ":")).encode("utf-8")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _gemini_model(data: dict[str, Any], request_path: str) -> str | None:
    mv = data.get("modelVersion")
    if isinstance(mv, str) and mv:
        return mv.removeprefix("models/")
    match = re.search(r"/models/([^/:?]+)", request_path)
    return match.group(1) if match else None


def sse_events(text: str) -> list[tuple[str | None, dict[str, Any]]]:
    """The (event name, JSON data) pairs in a server-sent event stream.

    Events whose data is not a JSON object, and an unfinished final event, are skipped.
    """
    events: list[tuple[str | None, dict[str, Any]]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        name: str | None = None
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        try:
            data = json.loads("\n".join(data_lines))
        except ValueError:
            continue
        if isinstance(data, dict):
            events.append((name, data))
    return events


def usage_from_openai_sse(text: str) -> dict[str, object] | None:
    """The response ID, model and raw usage seen in an OpenAI Responses stream.

    Returns None when no event carried a response; `usage` is None when none was seen.
    """
    seen: dict[str, object] | None = None
    for _, data in sse_events(text):
        response = data.get("response")
        if not isinstance(response, dict):
            continue
        if seen is None:
            seen = {"response_id": None, "model": None, "usage": None}
        for key, field in (("response_id", "id"), ("model", "model"), ("usage", "usage")):
            if response.get(field) is not None:
                seen[key] = response[field]
    return seen


def usage_from_anthropic_sse(text: str) -> dict[str, object] | None:
    """The message ID, model and raw usage seen in an Anthropic Messages stream.

    `message_start` carries the ID, model and opening usage; each `message_delta` updates
    the usage. The opening `output_tokens` is a placeholder, so `usage` is None unless a
    `message_delta` usage was seen. Returns None when no message event was seen.
    """
    seen: dict[str, object] | None = None
    usage: dict[str, Any] | None = None
    delta_seen = False
    for name, data in sse_events(text):
        kind = data.get("type", name)
        if kind == "message_start" and isinstance(data.get("message"), dict):
            message = data["message"]
            seen = {"response_id": message.get("id"), "model": message.get("model")}
            if isinstance(message.get("usage"), dict):
                usage = {k: v for k, v in message["usage"].items() if k != "output_tokens"}
        elif kind == "message_delta" and isinstance(data.get("usage"), dict):
            if seen is None:
                seen = {"response_id": None, "model": None}
            usage = {**(usage or {}), **data["usage"]}
            out = data["usage"].get("output_tokens")
            if isinstance(out, int) and not isinstance(out, bool):
                delta_seen = True
    if seen is None:
        return None
    seen["usage"] = usage if delta_seen else None
    return seen


def usage_from_openai_chat_sse(text: str) -> dict[str, object] | None:
    """The response ID, model, and complete raw usage seen in an OpenAI Chat SSE stream."""
    seen: dict[str, object] | None = None
    for _, data in sse_events(text):
        if seen is None:
            seen = {"response_id": None, "model": None, "usage": None}
        for key, field in (("response_id", "id"), ("model", "model")):
            if data.get(field) is not None:
                seen[key] = data[field]
        usage = data.get("usage")
        if not isinstance(usage, dict):
            choices = data.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                usage = choices[0].get("usage")
        if (
            isinstance(usage, dict)
            and _is_int(usage.get("prompt_tokens"))
            and _is_int(usage.get("completion_tokens"))
        ):
            seen["usage"] = usage
    return seen


def usage_from_gemini_sse(text: str, request_path: str = "") -> dict[str, object] | None:
    """The response ID, model, and final `usageMetadata` from a finished Gemini SSE stream."""
    seen: dict[str, object] | None = None
    last_usage: dict[str, Any] | None = None
    finished = False
    for _, data in sse_events(text):
        if seen is None:
            seen = {"response_id": None, "model": None, "usage": None}
        if data.get("responseId") is not None:
            seen["response_id"] = data["responseId"]
        model = _gemini_model(data, request_path)
        if model is not None:
            seen["model"] = model
        candidates = data.get("candidates")
        if isinstance(candidates, list) and any(
            isinstance(c, dict) and bool(c.get("finishReason")) for c in candidates
        ):
            finished = True
        meta = data.get("usageMetadata")
        if isinstance(meta, dict):
            last_usage = meta
    if seen is None:
        return None
    if seen["model"] is None and request_path:
        seen["model"] = _gemini_model({}, request_path)
    if finished and isinstance(last_usage, dict) and _is_int(last_usage.get("promptTokenCount")):
        seen["usage"] = last_usage
    return seen


def usage_from_json(text: str, request_path: str = "") -> dict[str, object] | None:
    """The response ID, model, and raw usage of a non-streamed JSON reply (object or Gemini array)."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, list):
        seen: dict[str, object] | None = None
        last_usage: dict[str, Any] | None = None
        for item in data:
            if not isinstance(item, dict):
                continue
            if seen is None:
                seen = {"response_id": None, "model": None, "usage": None}
            if item.get("responseId") is not None:
                seen["response_id"] = item["responseId"]
            model = _gemini_model(item, request_path)
            if model is not None:
                seen["model"] = model
            if isinstance(item.get("usageMetadata"), dict):
                last_usage = item["usageMetadata"]
        if seen is not None:
            if seen["model"] is None and request_path:
                seen["model"] = _gemini_model({}, request_path)
            if isinstance(last_usage, dict) and _is_int(last_usage.get("promptTokenCount")):
                seen["usage"] = last_usage
        return seen
    if not isinstance(data, dict):
        return None
    if "usageMetadata" in data or "candidates" in data:
        meta = data.get("usageMetadata")
        valid_meta = meta if isinstance(meta, dict) and _is_int(meta.get("promptTokenCount")) else None
        return {
            "response_id": data.get("responseId") or data.get("id"),
            "model": _gemini_model(data, request_path),
            "usage": valid_meta,
        }
    return {"response_id": data.get("id"), "model": data.get("model"), "usage": data.get("usage")}


def error_message(body: bytes) -> str:
    """The provider's error message from an error response body, or the body itself."""
    text = body.decode(errors="replace")
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        message = data["error"].get("message")
        if isinstance(message, str):
            return message
    return text


class MeterServer(ThreadingHTTPServer):
    """A threading HTTP server that keeps the handlers relaying a request, to wait for them.

    Its handler threads are daemon threads, so closing it does not wait for them, and an idle
    kept-alive connection does not keep the process from exiting.
    """

    def __init__(self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler]) -> None:
        super().__init__(address, handler)
        self.relays: set[MeterHandler] = set()
        self.relays_changed = threading.Condition()
        self.cut = False

    def relay_started(self, relay: "MeterHandler") -> None:
        with self.relays_changed:
            self.relays.add(relay)

    def relay_ended(self, relay: "MeterHandler") -> None:
        with self.relays_changed:
            self.relays.discard(relay)
            self.relays_changed.notify_all()

    def wait_for_relays(self, timeout: float) -> None:
        with self.relays_changed:
            self.relays_changed.wait_for(lambda: not self.relays, timeout)

    def cut_provider_reads(self) -> None:
        """End the provider reads of the relays still in progress, so each logs its line."""
        with self.relays_changed:
            self.cut = True
            sockets = [r.provider_socket for r in self.relays if r.provider_socket is not None]
        for provider_socket in sockets:
            try:
                provider_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # the relay closed it meanwhile


class MeterHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: MeterServer
    upstream: str
    provider: str
    key: str
    log_path: Path
    log_lock: threading.Lock
    response_body: bytearray
    response_is_json: bool
    logged: bool
    caller_left_at: float | None
    provider_socket: socket.socket | None
    _clean_path: str

    def log_message(self, format: str, *args: Any) -> None:
        """Silence the per-request access log; the JSON log records every request."""

    def relay(self) -> None:
        window = self.headers.get("x-codex-window-id")
        clean_path = strip_key_query(self.path)
        self._clean_path = clean_path
        record: dict[str, Any] = {
            "t_start": time.time(),
            "t_first_byte": None,
            "t_end": None,
            "method": self.command,
            "path": clean_path,
            "status": None,
            "provider": self.provider,
            "model": None,
            "response_id": None,
            "usage": None,
            "subagent": "x-openai-subagent" in self.headers,
            "thread": window.split(":", 1)[0] if window else None,
            "parent_thread": self.headers.get("x-codex-parent-thread-id"),
            "error": None,
        }
        self.response_body = bytearray()
        self.response_is_json = False
        self.logged = False
        self.caller_left_at = None
        self.provider_socket = None
        self.server.relay_started(self)
        try:
            if self.headers.get("upgrade", "").lower() == "websocket":
                record["status"] = 404
                record["error"] = REFUSED_UPGRADE_ERROR
                self.close_connection = True
                self.send_empty_reply(404, record)
                return
            self.forward(record)
        except Exception as exc:
            # Only the type: messages can quote header values, and so the key. A stop that cut
            # the reply, or a caller that left first, is the recorded error: it caused this one.
            if self.server.cut:
                record["error"] = METER_STOPPED_ERROR
            else:
                record["error"] = record["error"] or type(exc).__name__
            self.close_connection = True
            if record["status"] is None:
                self.send_empty_reply(502, record)
        finally:
            try:
                self.finish_record(record)
            finally:
                self.server.relay_ended(self)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = relay

    def forward(self, record: dict[str, Any]) -> None:
        """Relay the request upstream and its response back.

        The log line is written just before the caller's last bytes, so a caller that has
        its whole response can rely on the line being in the log. Once the caller has hung up,
        nothing more is written to it, but the reply is still read to its end or until
        `READ_AFTER_CALLER_LEFT_S` has passed.
        """
        body = self.read_request_body()
        wire = normalize_wire_format(self.provider)
        clean_path = self._clean_path
        if (
            wire == "openai-chat"
            and self.command == "POST"
            and clean_path.split("?", 1)[0].endswith("/chat/completions")
        ):
            body = inject_stream_usage(body)
        target = urlsplit(self.upstream)
        connection_class = (
            http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        )
        connection = connection_class(target.netloc, timeout=UPSTREAM_TIMEOUT_S)
        try:
            connection.connect()
            # Under the cut's lock, so a connection either is cut or, made after the cut,
            # sends the provider nothing.
            with self.server.relays_changed:
                if self.server.cut:
                    raise ConnectionAbortedError
                self.provider_socket = upstream_socket = connection.sock
            connection.request(
                self.command,
                join_upstream_path(target.path, clean_path),
                body=body,
                headers=self.upstream_headers(),
            )
            response = connection.getresponse()
            record["status"] = response.status
            content_type = response.getheader("Content-Type", "")
            self.response_is_json = content_type.split(";", 1)[0].strip().endswith("json")
            if response.status >= 400:
                buf = bytearray()
                while len(buf) < MAX_ERROR_BUFFER:
                    chunk = self.read_reply(response, upstream_socket)
                    if not chunk:
                        break
                    if record["t_first_byte"] is None:
                        record["t_first_byte"] = time.time()
                    buf += chunk[: MAX_ERROR_BUFFER - len(buf)]
                scrubbed = redact_secret(
                    bytes(buf).decode(errors="replace"), self.key
                ).encode("utf-8")
                self.response_body = bytearray(scrubbed)
                self.finish_record(record)
                self.send_response(response.status, response.reason)
                for name, value in response.getheaders():
                    if name.lower() not in REPLACED_RESPONSE_HEADERS:
                        self.send_header(name, value)
                self.send_header("Content-Length", str(len(scrubbed)))
                self.end_headers()
                self.write_to_caller(scrubbed, record)
                return
            self.send_response(response.status, response.reason)
            for name, value in response.getheaders():
                if name.lower() not in REPLACED_RESPONSE_HEADERS:
                    self.send_header(name, value)
            length = response.getheader("Content-Length")
            if length is None:
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Content-Length", length)
                if int(length) == 0:
                    self.finish_record(record)
            self.end_headers()
            while chunk := self.read_reply(response, upstream_socket):
                if record["t_first_byte"] is None:
                    record["t_first_byte"] = time.time()
                self.response_body += chunk
                if length is not None and len(self.response_body) >= int(length):
                    self.finish_record(record)
                self.write_to_caller(chunk if length is not None else chunked(chunk), record)
            if length is None:
                self.finish_record(record)
                self.write_to_caller(b"0\r\n\r\n", record)
        finally:
            connection.close()

    def read_reply(self, response: http.client.HTTPResponse, upstream: Any) -> bytes:
        """The reply's next bytes, or b"" at its end. Once the caller has left, a read waits
        no longer than the time left of `READ_AFTER_CALLER_LEFT_S`, and b"" means it ran out."""
        if self.caller_left_at is not None:
            time_left = self.caller_left_at + READ_AFTER_CALLER_LEFT_S - time.monotonic()
            if time_left <= 0:
                return b""
            upstream.settimeout(time_left)
        return response.read1(READ_SIZE)

    def write_to_caller(self, data: bytes, record: dict[str, Any]) -> None:
        if self.caller_left_at is not None:
            return
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except OSError:
            self.caller_left_at = time.monotonic()
            record["error"] = CALLER_CLOSED_ERROR
            self.close_connection = True

    def send_empty_reply(self, status: int, record: dict[str, Any]) -> None:
        """Reply with `status` and no body, logging the record before the caller's last bytes.

        For 502, sent when the relay failed before any response was relayed, the log keeps
        status null: no provider status arrived, and the provider may still have billed it.
        """
        try:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.finish_record(record)
            self.end_headers()
        except OSError:
            pass

    def read_request_body(self) -> bytes:
        if self.headers.get("transfer-encoding", "").lower() == "chunked":
            body = bytearray()
            while size := int(self.rfile.readline().split(b";", 1)[0], 16):
                body += self.rfile.read(size)
                self.rfile.readline()
            while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                pass
            return bytes(body)
        return self.rfile.read(int(self.headers.get("Content-Length", "0")))

    def upstream_headers(self) -> dict[str, str]:
        """The caller's headers to forward, a repeated header's values joined by ", "."""
        headers: dict[str, str] = {}
        for name, value in self.headers.items():
            if name.lower() not in REPLACED_REQUEST_HEADERS:
                headers[name] = f"{headers[name]}, {value}" if name in headers else value
        headers["Accept-Encoding"] = "identity"
        wire = normalize_wire_format(self.provider)
        if wire == "anthropic-messages":
            headers["x-api-key"] = self.key
        elif wire == "google-gemini":
            headers["x-goog-api-key"] = self.key
        else:
            headers["Authorization"] = f"Bearer {self.key}"
        return headers

    def finish_record(self, record: dict[str, Any]) -> None:
        """Complete the record from the response seen so far and log it, once per request."""
        if self.logged:
            return
        self.logged = True
        body = bytes(self.response_body)
        if record["status"] is not None and record["status"] >= 400:
            raw_err = record["error"] or error_message(body)
            record["error"] = redact_secret(str(raw_err), self.key)
        elif body:
            text = body.decode(errors="replace")
            wire = normalize_wire_format(self.provider)
            if self.response_is_json:
                seen = usage_from_json(text, self._clean_path)
            elif wire == "anthropic-messages":
                seen = usage_from_anthropic_sse(text)
            elif wire == "openai-chat":
                seen = usage_from_openai_chat_sse(text)
            elif wire == "google-gemini":
                seen = usage_from_gemini_sse(text, self._clean_path)
            else:
                seen = usage_from_openai_sse(text)
            if seen is not None:
                record.update(seen)
        if record["error"] is not None:
            record["error"] = redact_secret(str(record["error"]), self.key)
        record["t_end"] = time.time()
        self.write_log(record)

    def write_log(self, record: dict[str, Any]) -> None:
        line = json.dumps(record) + "\n"
        with self.log_lock, self.log_path.open("a") as log:
            log.write(line)


def chunked(data: bytes) -> bytes:
    """One HTTP/1.1 chunk carrying `data`."""
    return f"{len(data):x}\r\n".encode() + data + b"\r\n"


def make_server(
    port: int, upstream: str, provider: str, key: str, log_path: Path
) -> MeterServer:
    """A metering proxy bound to `port` on loopback only; port 0 picks a free one.

    Loopback only, because anything that reaches the port gets the real key attached.
    """
    normalize_wire_format(provider)
    if any(char.isspace() or not char.isprintable() for char in key):
        raise ValueError("key contains whitespace or control characters")
    handler = type(
        "ConfiguredMeterHandler",
        (MeterHandler,),
        {
            "upstream": upstream,
            "provider": provider,
            "key": key,
            "log_path": log_path,
            "log_lock": threading.Lock(),
        },
    )
    return MeterServer(("127.0.0.1", port), handler)


def main() -> None:
    server = make_server(
        int(os.environ.get("METER_PORT", DEFAULT_PORT)),
        os.environ["METER_UPSTREAM"],
        os.environ["METER_PROVIDER"],
        os.environ["METER_KEY"],
        Path(os.environ["METER_LOG"]),
    )
    # SIGTERM ends `serve_forever` through `shutdown`, called from another thread since it
    # waits for `serve_forever` to return. `timeout`, which runs the proxy in the meter
    # container, passes SIGTERM on more than once, and a repeat changes nothing.
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    server.serve_forever()
    server.server_close()
    server.wait_for_relays(READ_AFTER_CALLER_LEFT_S)
    server.cut_provider_reads()
    server.wait_for_relays(AFTER_CUT_S)


if __name__ == "__main__":
    main()

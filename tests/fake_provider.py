"""A stand-in model provider for running the real CLIs without calling a real model.

It answers `POST /v1/messages` (Anthropic, streamed or not) and `POST /v1/responses` (OpenAI
Responses, streamed) with the next entry of its script, a JSON list read once at start from
the `FAKE_REPLIES` environment variable. A call carrying the `x-openai-subagent` header, as a
Codex sub-agent's does, is answered from a second script, `FAKE_SUBAGENT_REPLIES`, instead;
each script has its own position. A string is a text reply; `{"tool": {"name": N,
"input": {...}}}` is one tool call, with `"namespace"` when given (on the Responses route, an
`"input"` that is a string makes a freeform tool call, as Codex's `exec`); `{"error": 400}` answers
with that status and the provider's error body. Past the end of a script it answers "OK.".

Each request it gets is appended, whole and with its key headers hidden, to
/tmp/requests.jsonl in its own container, which a test reads with `docker exec`. The scripts
come from the environment and the log stays in the container because a file written to a
mounted folder a moment earlier can be read stale from another container.
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

LOG = Path("/tmp/requests.jsonl")
SUB_AGENT_HEADER = "x-openai-subagent"
MAIN_MODEL = os.environ.get("FAKE_MAIN_MODEL", "")
AUX_FLASH_MODELS = frozenset({
    "gemini-3.1-flash-lite-preview",
    "gemini-3.8-flash",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-3-flash-preview",
})
SCRIPTS: dict[str, list[Any]] = {
    "main": json.loads(os.environ.get("FAKE_REPLIES", "[]")),
    "sub-agent": json.loads(os.environ.get("FAKE_SUBAGENT_REPLIES", "[]")),
}
LOCK = threading.Lock()
# Every request received, so each reply's ids differ.
COUNT = {"n": 0}
# The model calls each script has answered, which is the position of its next entry.
SERVED = {script: 0 for script in SCRIPTS}
SECRET_HEADERS = {"authorization", "x-api-key", "x-goog-api-key"}
PORT = 9999


def next_reply(script: str) -> Any:
    i = SERVED[script]
    SERVED[script] += 1
    return SCRIPTS[script][i] if i < len(SCRIPTS[script]) else "OK."


def sse(name: str, data: dict[str, Any]) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()


def anthropic_stream(model: str, reply: Any) -> bytes:
    usage = {"input_tokens": 10, "cache_creation_input_tokens": 0,
             "cache_read_input_tokens": 0, "output_tokens": 1}
    message = {"id": f"msg_{COUNT['n']}", "type": "message", "role": "assistant",
               "model": model, "content": [], "stop_reason": None, "stop_sequence": None,
               "usage": usage}
    if isinstance(reply, dict):
        tool = reply["tool"]
        block = {"type": "tool_use", "id": f"toolu_fake{COUNT['n']}", "name": tool["name"],
                 "input": {}}
        return b"".join([
            sse("message_start", {"type": "message_start", "message": message}),
            sse("content_block_start",
                {"type": "content_block_start", "index": 0, "content_block": block}),
            sse("content_block_delta", {
                "type": "content_block_delta", "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": json.dumps(tool["input"])}}),
            sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
            sse("message_delta", {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                "usage": {"output_tokens": 30}}),
            sse("message_stop", {"type": "message_stop"}),
        ])
    return b"".join([
        sse("message_start", {"type": "message_start", "message": message}),
        sse("content_block_start", {"type": "content_block_start", "index": 0,
                                    "content_block": {"type": "text", "text": ""}}),
        sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                    "delta": {"type": "text_delta", "text": reply}}),
        sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
        sse("message_delta", {
            "type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 12}}),
        sse("message_stop", {"type": "message_stop"}),
    ])


def anthropic_json(model: str, reply: Any) -> dict[str, Any]:
    if isinstance(reply, dict):
        tool = reply["tool"]
        content = [{"type": "tool_use", "id": f"toolu_fake{COUNT['n']}", "name": tool["name"],
                    "input": tool["input"]}]
        stop_reason = "tool_use"
    else:
        content, stop_reason = [{"type": "text", "text": reply}], "end_turn"
    return {"id": f"msg_{COUNT['n']}", "type": "message", "role": "assistant", "model": model,
            "content": content, "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 10, "cache_creation_input_tokens": 0,
                      "cache_read_input_tokens": 0, "output_tokens": 12}}


def openai_stream(model: str, reply: Any) -> bytes:
    rid, mid = f"resp_{COUNT['n']}", f"msg_{COUNT['n']}"
    usage = {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 0},
             "output_tokens": 12, "output_tokens_details": {"reasoning_tokens": 0},
             "total_tokens": 22}
    base = {"id": rid, "object": "response", "model": model}
    created = sse("response.created", {"type": "response.created",
                                       "response": {**base, "status": "in_progress",
                                                    "output": []}})
    if isinstance(reply, dict):
        tool = reply["tool"]
        if isinstance(tool["input"], str):
            call = {"id": f"ctc_{COUNT['n']}", "type": "custom_tool_call",
                    "status": "completed", "name": tool["name"], "input": tool["input"],
                    "call_id": f"call_fake{COUNT['n']}"}
            started = {**call, "status": "in_progress", "input": ""}
        else:
            call = {"id": f"fc_{COUNT['n']}", "type": "function_call", "status": "completed",
                    "name": tool["name"], "arguments": json.dumps(tool["input"]),
                    "call_id": f"call_fake{COUNT['n']}"}
            started = {**call, "status": "in_progress", "arguments": ""}
        if "namespace" in tool:
            call["namespace"] = started["namespace"] = tool["namespace"]
        return b"".join([
            created,
            sse("response.output_item.added", {
                "type": "response.output_item.added", "output_index": 0,
                "item": started}),
            sse("response.output_item.done",
                {"type": "response.output_item.done", "output_index": 0, "item": call}),
            sse("response.completed", {
                "type": "response.completed",
                "response": {**base, "status": "completed", "output": [call], "usage": usage}}),
        ])
    item_done = {"id": mid, "type": "message", "status": "completed", "role": "assistant",
                 "content": [{"type": "output_text", "text": reply, "annotations": []}]}
    part = {"item_id": mid, "output_index": 0, "content_index": 0}
    return b"".join([
        created,
        sse("response.output_item.added", {
            "type": "response.output_item.added", "output_index": 0,
            "item": {"id": mid, "type": "message", "status": "in_progress",
                     "role": "assistant", "content": []}}),
        sse("response.content_part.added", {
            "type": "response.content_part.added", **part,
            "part": {"type": "output_text", "text": "", "annotations": []}}),
        sse("response.output_text.delta",
            {"type": "response.output_text.delta", **part, "delta": reply}),
        sse("response.output_text.done",
            {"type": "response.output_text.done", **part, "text": reply}),
        sse("response.content_part.done", {
            "type": "response.content_part.done", **part,
            "part": {"type": "output_text", "text": reply, "annotations": []}}),
        sse("response.output_item.done",
            {"type": "response.output_item.done", "output_index": 0, "item": item_done}),
        sse("response.completed", {
            "type": "response.completed",
            "response": {**base, "status": "completed", "output": [item_done],
                         "usage": usage}}),
    ])


def _gemini_tool_call(body: dict[str, Any], target_path: str) -> dict[str, Any]:
    for group in body.get("tools") or ():
        if not isinstance(group, dict):
            continue
        for decl in group.get("functionDeclarations") or ():
            name = decl.get("name") if isinstance(decl, dict) else None
            if name in ("view_file", "read_file", "Read"):
                schema = decl.get("parameters") or decl.get("parametersJsonSchema") or {}
                props = schema.get("properties") or {}
                for key in ("AbsolutePath", "Path", "file_path", "path"):
                    if key in props:
                        return {"name": name, "args": {key: target_path}}
                default_key = {"read_file": "Path", "Read": "file_path"}.get(name, "AbsolutePath")
                return {"name": name, "args": {default_key: target_path}}
    return {"name": "view_file", "args": {"AbsolutePath": target_path}}


def gemini_payload(model: str, body: dict[str, Any], reply: Any) -> dict[str, Any]:
    if isinstance(reply, dict) and "tool_auto_read" in reply:
        part: dict[str, Any] = {"functionCall": _gemini_tool_call(body, str(reply["tool_auto_read"]))}
    elif isinstance(reply, dict) and "tool" in reply:
        tool = reply["tool"]
        part = {"functionCall": {"name": tool["name"], "args": tool["input"]}}
    else:
        part = {"text": str(reply)}
    return {
        "responseId": f"gem_{COUNT['n']}",
        "modelVersion": model,
        "candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP"}],
        "usageMetadata": {
            "promptTokenCount": 20,
            "candidatesTokenCount": 10,
            "thoughtsTokenCount": 5,
        },
    }


def gemini_sse_chunks(model: str, body: dict[str, Any], reply: Any) -> list[bytes]:
    if isinstance(reply, dict) or len(str(reply)) < 6:
        return [f"data: {json.dumps(gemini_payload(model, body, reply))}\n\n".encode()]
    text = str(reply)
    n1 = max(1, len(text) // 3)
    n2 = max(n1 + 1, (2 * len(text)) // 3)
    parts = [text[:n1], text[n1:n2], text[n2:]]
    frames: list[bytes] = []
    for idx, piece in enumerate(parts):
        cand: dict[str, Any] = {"content": {"role": "model", "parts": [{"text": piece}]}}
        chunk: dict[str, Any] = {
            "responseId": f"gem_{COUNT['n']}",
            "modelVersion": model,
            "candidates": [cand],
        }
        if idx == len(parts) - 1:
            cand["finishReason"] = "STOP"
            chunk["usageMetadata"] = {
                "promptTokenCount": 20,
                "candidatesTokenCount": 10,
                "thoughtsTokenCount": 5,
            }
        frames.append(f"data: {json.dumps(chunk)}\n\n".encode())
    return frames


def _gemini_model_from_route(route: str) -> str:
    if "/models/" in route:
        return route.split("/models/", 1)[1].split(":", 1)[0]
    return "gemini-4-neon"


def chat_stream(model: str, reply: Any, *, choices_usage: bool) -> bytes:
    usage = {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32}
    cid = f"chatcmpl_{COUNT['n']}"
    if isinstance(reply, dict) and "tool" in reply:
        tool = reply["tool"]
        first_choice = {
            "index": 0,
            "delta": {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": f"call_chat_{COUNT['n']}",
                        "type": "function",
                        "function": {"name": tool["name"], "arguments": json.dumps(tool["input"])},
                    }
                ],
            },
            "finish_reason": None,
        }
        finish_reason = "tool_calls"
    else:
        first_choice = {
            "index": 0,
            "delta": {"role": "assistant", "content": str(reply)},
            "finish_reason": None,
        }
        finish_reason = "stop"
    last_choice: dict[str, Any] = {"index": 0, "delta": {}, "finish_reason": finish_reason}
    last_chunk: dict[str, Any] = {"id": cid, "object": "chat.completion.chunk", "model": model}
    if choices_usage:
        last_choice["usage"] = usage
        last_chunk["choices"] = [last_choice]
    else:
        last_chunk["choices"] = [last_choice]
        last_chunk["usage"] = usage
    return (
        f"data: {json.dumps({'id': cid, 'object': 'chat.completion.chunk', 'model': model, 'choices': [first_choice]})}\n\n".encode()
        + f"data: {json.dumps(last_chunk)}\n\n".encode()
        + b"data: [DONE]\n\n"
    )


def chat_json(model: str, reply: Any) -> dict[str, Any]:
    usage = {"prompt_tokens": 20, "completion_tokens": 12, "total_tokens": 32}
    if isinstance(reply, dict) and "tool" in reply:
        tool = reply["tool"]
        msg = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": f"call_chat_{COUNT['n']}",
                    "type": "function",
                    "function": {"name": tool["name"], "arguments": json.dumps(tool["input"])},
                }
            ],
        }
        finish = "tool_calls"
    else:
        msg = {"role": "assistant", "content": str(reply)}
        finish = "stop"
    return {
        "id": f"chatcmpl_{COUNT['n']}",
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
        "usage": usage,
    }


def _is_model_route(method: str, route: str) -> bool:
    return method == "POST" and (
        route in ("/v1/messages", "/v1/responses")
        or route.endswith("/chat/completions")
        or ":generateContent" in route
        or ":streamGenerateContent" in route
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._handle(b"")

    def do_POST(self) -> None:
        self._handle(self.rfile.read(int(self.headers.get("Content-Length", "0"))))

    def _handle(self, raw: bytes) -> None:
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = {"_raw": raw.decode("utf-8", "replace")[:2000]}
        route = self.path.split("?", 1)[0]
        with LOCK:
            COUNT["n"] += 1
            headers = {k.lower(): ("<hidden>" if k.lower() in SECRET_HEADERS else v)
                       for k, v in self.headers.items()}
            reply = None
            model = ""
            if _is_model_route(self.command, route) and isinstance(body, dict):
                model = str(body.get("model") or _gemini_model_from_route(route))
                if MAIN_MODEL and model in AUX_FLASH_MODELS and model != MAIN_MODEL:
                    reply = "ok"
                else:
                    reply = next_reply("sub-agent" if SUB_AGENT_HEADER in headers else "main")
            with LOG.open("a") as log:
                log.write(json.dumps({"n": COUNT["n"], "time": time.time(),
                                      "method": self.command, "path": self.path,
                                      "headers": headers, "body": body, "reply": reply}) + "\n")
        if reply is None:
            if route.endswith("/count_tokens"):
                return self._json(200, {"input_tokens": 100})
            return self._json(404, {"error": {"type": "not_found_error",
                                              "message": "the fake provider has no such route"}})
        assert isinstance(body, dict)
        if isinstance(reply, dict) and "error" in reply:
            status = int(reply["error"])
            if route == "/v1/messages":
                return self._json(status, {"type": "error", "error": {
                    "type": "invalid_request_error", "message": "fake error"}})
            if ":streamGenerateContent" in route or ":generateContent" in route:
                return self._json(status, {"error": {
                    "code": status, "message": "fake error", "status": "INVALID_ARGUMENT"}})
            return self._json(status, {"error": {
                "message": "fake error", "type": "invalid_request_error", "code": None}})
        if ":streamGenerateContent" in route:
            return self._chunked_stream(gemini_sse_chunks(model, body, reply))
        if ":generateContent" in route:
            return self._json(200, gemini_payload(model, body, reply))
        if route.endswith("/chat/completions"):
            choices_usage = os.environ.get("FAKE_CHAT_CHOICES_USAGE") == "1"
            if body.get("stream"):
                return self._stream(chat_stream(model, reply, choices_usage=choices_usage))
            return self._json(200, chat_json(model, reply))
        if route == "/v1/messages":
            if body.get("stream"):
                return self._stream(anthropic_stream(model, reply))
            return self._json(200, anthropic_json(model, reply))
        return self._stream(openai_stream(model, reply))

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _stream(self, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _chunked_stream(self, chunks: list[bytes], delay_s: float = 0.05) -> None:
        if len(chunks) <= 1:
            self._stream(b"".join(chunks))
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for idx, chunk in enumerate(chunks):
            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            self.wfile.flush()
            if idx + 1 < len(chunks):
                time.sleep(delay_s)
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

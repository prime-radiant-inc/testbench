"""The Kimi Code CLI harness (`-p` single-turn and `kimi acp` multi-turn)."""

import json
import shlex
import time
from pathlib import Path
from typing import Any

from testbench.batch import Arm, Pair
from testbench.conversation import Channel, Step
from testbench.docker import harness_image
from testbench.harness import Event, NativeUsage, SetupFailed
from testbench.harness.common import (
    HARNESS_STDOUT,
    METER_URL,
    NATIVE_FOLDER,
    SUPERPOWERS_EXPORT,
    UNANSWERED_REQUEST,
    WORKSPACE,
    events_transcript,
    json_lines,
    safe_native_files,
    setup_step,
    user_words,
)
from testbench.providers import load_providers, resolve_provider
from testbench.usage import ZERO, TokenCounts

KIMI_HOME = f"{NATIVE_FOLDER}/kimi"
KIMI_HOME_IN_RUN_FOLDER = Path("native/kimi")
PLUGINS_JSON = f"{KIMI_HOME}/plugins/installed.json"
SETUP_LOG = f"{NATIVE_FOLDER}/kimi-setup.log"
WIRE_POLL_TIMEOUT_S = 2.0
WIRE_POLL_STEP_S = 0.02

_VALIDATE_PLUGIN_PY = (
    "import json, pathlib, sys; "
    "r = pathlib.Path(sys.argv[1]); "
    "m = json.loads((r / '.kimi-plugin/plugin.json').read_text()); "
    "assert m.get('name') == 'superpowers', m.get('name'); "
    "assert m.get('skills') == './skills/', m.get('skills'); "
    "assert (m.get('sessionStart') or {}).get('skill') == 'using-superpowers', m.get('sessionStart'); "
    "assert (r / 'skills/using-superpowers/SKILL.md').is_file()"
)


def installed_plugins_payload(*, has_superpowers: bool) -> dict[str, Any]:
    plugins: list[dict[str, Any]] = []
    if has_superpowers:
        plugins.append(
            {
                "id": "superpowers",
                "root": SUPERPOWERS_EXPORT,
                "source": "local-path",
                "enabled": True,
                "installedAt": "2026-01-01T00:00:00.000Z",
                "updatedAt": "2026-01-01T00:00:00.000Z",
                "originalSource": SUPERPOWERS_EXPORT,
            }
        )
    return {"version": 1, "plugins": plugins}


def _arg_text(name: str, args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    for key in ("path", "file_path", "command", "skill", "description", "prompt", "pattern"):
        val = args.get(key)
        if isinstance(val, str) and val:
            return val
    return json.dumps(args)


def _is_user_origin(origin: object) -> bool:
    return origin == "user" or (isinstance(origin, dict) and origin.get("kind") == "user")


def _prompt_text(raw: object) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        return "".join(
            part.get("text", "")
            for part in raw
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        )
    return ""


def _rpc_error(error: object) -> str:
    if isinstance(error, dict) and isinstance(msg := error.get("message"), str):
        return msg
    return str(error)


def _turn_id_str(val: object) -> str | None:
    return str(val) if isinstance(val, int | str) and not isinstance(val, bool) else None


def _unwrap_wire_event(row: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    raw_aid = row.get("agentId")
    aid = raw_aid if isinstance(raw_aid, str) else None
    if row.get("type") == "context.append_loop_event":
        ev = row.get("event")
        return (ev if isinstance(ev, dict) else None), aid
    return row, aid


def _main_wire_user_turns(run_folder: Path | None) -> list[tuple[str | None, str | None, str]]:
    if run_folder is None:
        return []
    sessions = run_folder / KIMI_HOME_IN_RUN_FOLDER / "sessions"
    turns: list[tuple[str | None, str | None, str]] = []
    index_by_id: dict[str, int] = {}
    for path in safe_native_files(sessions, "wire.jsonl"):
        if "agents" in path.relative_to(sessions).parts and path.parent.name != "main":
            continue
        for row in json_lines(path):
            ev, aid = _unwrap_wire_event(row)
            if ev is None or (aid is not None and aid != "main"):
                continue
            etype, tid_s = ev.get("type"), _turn_id_str(ev.get("turnId"))
            if etype == "turn.prompt" and _is_user_origin(ev.get("origin")):
                if tid_s is not None:
                    index_by_id[tid_s] = len(turns)
                turns.append((tid_s, None, ""))
            elif etype == "turn.ended":
                reason_val = ev.get("reason")
                end_reason = reason_val if isinstance(reason_val, str) else "unknown"
                err = ev.get("error")
                raw_msg = err.get("message") if isinstance(err, dict) else None
                err_msg = raw_msg if isinstance(raw_msg, str) else ""
                if tid_s is not None and tid_s in index_by_id:
                    idx = index_by_id[tid_s]
                    turns[idx] = (tid_s, end_reason, err_msg)
                elif tid_s is None and turns:
                    turns[-1] = (None, end_reason, err_msg)
    return turns


def _ask_menu_text(params: object) -> str | None:
    if not isinstance(params, dict):
        return None
    tc = params.get("toolCall")
    if not isinstance(tc, dict) or tc.get("title") != "AskUserQuestion":
        return None
    parts: list[str] = []
    for block in tc.get("content") or ():
        if isinstance(block, dict):
            inner = block.get("content") if block.get("type") == "content" else block
            if isinstance(inner, dict) and isinstance(inner.get("text"), str) and inner["text"].strip():
                parts.append(inner["text"].strip())
    if not parts:
        return None
    labels = [
        opt["name"]
        for opt in (params.get("options") or ())
        if isinstance(opt, dict)
        and isinstance(opt.get("name"), str)
        and not str(opt.get("kind", "")).startswith("reject")
    ]
    if labels:
        parts.extend(f"- {label}" for label in labels)
    return "\n".join(parts)


def _row_time_ms(row: dict[str, Any], ev: dict[str, Any] | None) -> float | None:
    for obj in (row, ev):
        if isinstance(obj, dict):
            ts = obj.get("time")
            if isinstance(ts, int | float) and not isinstance(ts, bool):
                return float(ts)
    return None


def _wire_events_split(
    sessions: Path,
) -> tuple[list[list[Event]], list[float | None], list[tuple[float | None, list[Event]]], list[Event], list[Event]]:
    main_by_turn: list[list[Event]] = []
    turn_times: list[float | None] = []
    wire_all: list[Event] = []
    sub_tools: list[Event] = []
    child_batches: list[tuple[float | None, list[Event]]] = []

    def sort_key(path: Path) -> tuple[tuple[str, ...], int, str]:
        rel = path.relative_to(sessions).parts
        # Visit agents/main BEFORE sibling agent-* dirs inside each session folder.
        return rel[:-2], 0 if path.parent.name == "main" else 1, path.parent.name

    for path in sorted(safe_native_files(sessions, "wire.jsonl"), key=sort_key):
        rel_parts = path.relative_to(sessions).parts
        path_is_sub = "agents" in rel_parts and path.parent.name != "main"
        rows = list(json_lines(path))
        failed: set[str] = set()
        for row in rows:
            ev, _ = _unwrap_wire_event(row)
            if ev is not None and ev.get("type") == "tool.result" and isinstance(ev.get("toolCallId"), str):
                res = ev.get("result")
                if isinstance(res, dict) and res.get("isError") is True:
                    failed.add(ev["toolCallId"])
        child_events: list[Event] = []
        child_first_ts: float | None = None
        child_completed = False
        for row in rows:
            ev, agent_id = _unwrap_wire_event(row)
            if ev is None:
                continue
            ts = _row_time_ms(row, ev)
            is_sub = path_is_sub or (agent_id is not None and agent_id != "main")
            etype = ev.get("type")
            if not is_sub and etype == "turn.prompt" and _is_user_origin(ev.get("origin")):
                main_by_turn.append([])
                turn_times.append(ts)
                text = _prompt_text(ev.get("input")).strip()
                if text:
                    wire_all.append(Event("user", "", text))
            elif etype == "tool.call" and isinstance(ev.get("name"), str):
                tid = ev.get("toolCallId")
                ok = not (isinstance(tid, str) and tid in failed)
                tool_ev = Event("tool", ev["name"], _arg_text(ev["name"], ev.get("args")), sub=is_sub, ok=ok)
                if is_sub:
                    child_events.append(tool_ev)
                    if child_first_ts is None:
                        child_first_ts = ts
                else:
                    if not main_by_turn:
                        main_by_turn.append([])
                        turn_times.append(None)
                    main_by_turn[-1].append(tool_ev)
                    wire_all.append(tool_ev)
            elif is_sub:
                if child_first_ts is None and ts is not None:
                    child_first_ts = ts
                if etype == "content.part" or (etype == "turn.ended" and ev.get("reason") != "failed"):
                    child_completed = True
            elif etype == "content.part" and isinstance(ev.get("part"), dict):
                part = ev["part"]
                if part.get("type") == "text" and isinstance(part.get("text"), str) and part["text"].strip():
                    wire_all.append(Event("message", "", part["text"].strip()))
        if path_is_sub:
            if not child_events and child_completed:
                child_events = [Event("tool", "sub-agent", path.parent.name, sub=True, ok=True)]
            if child_events:
                sub_tools.extend(child_events)
                child_batches.append((child_first_ts, child_events))
        elif child_events:
            sub_tools.extend(child_events)
            child_batches.append((child_first_ts, child_events))
    return main_by_turn, turn_times, child_batches, sub_tools, wire_all


def kimi_events(run_folder: Path) -> list[Event]:
    """Extract normalized events chronologically from `harness.stdout` ACP + canonical `wire.jsonl`."""
    sessions = run_folder / KIMI_HOME_IN_RUN_FOLDER / "sessions"
    main_by_turn, turn_times, child_batches, sub_tools, wire_all = _wire_events_split(sessions)
    stream = run_folder / HARNESS_STDOUT
    raw_entries = list(json_lines(stream)) if stream.is_file() else []
    is_acp = any(
        user_words(e) is not None or e.get("jsonrpc") == "2.0" for e in raw_entries
    )
    if is_acp:
        has_turn_ts = any(t is not None for t in turn_times)
        unbucketed_subs: list[Event] = []
        for child_ts, batch in child_batches:
            if child_ts is not None and has_turn_ts and main_by_turn:
                target = 0
                for idx, turn_ts in enumerate(turn_times):
                    if turn_ts is not None and turn_ts <= child_ts:
                        target = idx
                main_by_turn[target].extend(batch)
            else:
                unbucketed_subs.extend(batch)
        events: list[Event] = []
        chunks: list[str] = []
        turn_idx = -1

        def flush_chunks() -> None:
            text = "".join(chunks).strip()
            chunks.clear()
            if text:
                events.append(Event("message", "", text))

        def flush_turn_tools(idx: int) -> None:
            if 0 <= idx < len(main_by_turn):
                events.extend(main_by_turn[idx])

        for entry in raw_entries:
            if (words := user_words(entry)) is not None:
                flush_chunks()
                flush_turn_tools(turn_idx)
                turn_idx += 1
                events.append(Event("user", "", words))
            elif entry.get("method") == "session/update":
                upd = (entry.get("params") or {}).get("update")
                if not isinstance(upd, dict):
                    continue
                if upd.get("sessionUpdate") == "agent_message_chunk":
                    content = upd.get("content")
                    if isinstance(content, dict) and isinstance(content.get("text"), str):
                        chunks.append(content["text"])
                else:
                    flush_chunks()
            elif entry.get("method") == "session/request_permission":
                flush_chunks()
                if (menu := _ask_menu_text(entry.get("params"))) is not None:
                    events.append(Event("message", "", menu))
        flush_chunks()
        if turn_idx >= 0:
            for remaining in range(turn_idx, len(main_by_turn)):
                events.extend(main_by_turn[remaining])
        elif main_by_turn:
            for bucket in main_by_turn:
                events.extend(bucket)
        events.extend(unbucketed_subs)
        return events

    if wire_all or sub_tools:
        return [*wire_all, *sub_tools]
    fallback: list[Event] = []
    for entry in raw_entries:
        if entry.get("role") == "assistant" or entry.get("type") in ("assistant", "message", "response"):
            content = entry.get("content")
            if isinstance(content, str) and content.strip():
                fallback.append(Event("message", "", content.strip()))
    return fallback


class KimiChannel:
    """Kimi Code ACP (`kimi acp`) multi-turn JSON-RPC 2.0 conversation channel."""

    def __init__(self, pair: Pair, run_folder: Path | None = None) -> None:
        self._pair = pair
        self._run_folder = run_folder
        self._opening = ""
        self._session_id = ""
        self._last_id = 0
        self._unanswered: dict[int, str] = {}
        self._in_prompt = False
        self._baseline_user_turns = 0
        self._menu: tuple[object, list[dict[str, Any]]] | None = None
        self._queued_reply: str | None = None

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._last_id += 1
        self._unanswered[self._last_id] = method
        return {"jsonrpc": "2.0", "id": self._last_id, "method": method, "params": params}

    def _send_prompt(self, text: str) -> dict[str, Any]:
        self._baseline_user_turns = len(_main_wire_user_turns(self._run_folder))
        self._in_prompt = True
        return self._request(
            "session/prompt",
            {"sessionId": self._session_id, "prompt": [{"type": "text", "text": text}]},
        )

    def argv(self) -> list[str]:
        return ["kimi", "acp"]

    def open(self, opening: str) -> list[dict[str, Any]]:
        self._opening = opening
        self._baseline_user_turns = len(_main_wire_user_turns(self._run_folder))
        self._in_prompt = False
        self._menu = None
        self._queued_reply = None
        return [self._request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})]

    def _check_wire_turn(self) -> tuple[bool, str]:
        if self._run_folder is None:
            return True, ""
        deadline = time.monotonic() + WIRE_POLL_TIMEOUT_S
        while True:
            turns = _main_wire_user_turns(self._run_folder)
            if len(turns) > self._baseline_user_turns:
                _, end_reason, err_msg = turns[self._baseline_user_turns]
                if end_reason is not None:
                    if end_reason == "completed":
                        return True, ""
                    return False, err_msg or f"wire turn ended with {end_reason}"
            if time.monotonic() >= deadline:
                return False, "timed out waiting for Kimi wire turn completion"
            time.sleep(WIRE_POLL_STEP_S)

    def receive(self, line: dict[str, Any]) -> Step:
        if "id" not in line:
            return Step()
        req_id = line["id"]
        if "method" in line:
            if line["method"] != "session/request_permission":
                return Step(
                    send=({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": UNANSWERED_REQUEST},
                    },)
                )
            params = line.get("params") or {}
            tc = params.get("toolCall") if isinstance(params, dict) else {}
            options = params.get("options") if isinstance(params, dict) else []
            opts = [o for o in (options or []) if isinstance(o, dict)]
            if isinstance(tc, dict) and tc.get("title") == "AskUserQuestion":
                if self._in_prompt:
                    self._menu = (req_id, opts)
                    return Step(asks=True, idle=True)
                return Step(
                    send=({"jsonrpc": "2.0", "id": req_id, "result": {"outcome": {"outcome": "cancelled"}}},)
                )
            allow_id = next(
                (o.get("optionId") for o in opts if str(o.get("kind", "")).startswith("allow")),
                None,
            )
            outcome: dict[str, Any] = (
                {"outcome": "selected", "optionId": allow_id}
                if allow_id is not None
                else {"outcome": "cancelled"}
            )
            return Step(send=({"jsonrpc": "2.0", "id": req_id, "result": {"outcome": outcome}},))

        if not isinstance(req_id, int) or req_id not in self._unanswered:
            return Step()
        method = self._unanswered.pop(req_id)
        if line.get("error") is not None:
            return Step(failed=f"Kimi refused {method}: {_rpc_error(line['error'])}")
        result = line.get("result")
        if method == "initialize":
            return Step(send=(self._request("session/new", {"cwd": WORKSPACE, "mcpServers": []}),))
        if method == "session/new":
            sid = result.get("sessionId") if isinstance(result, dict) else None
            if not isinstance(sid, str) or not sid:
                return Step(failed="Kimi gave no sessionId")
            self._session_id = sid
            return Step(send=(self._request("session/set_mode", {"sessionId": sid, "modeId": "yolo"}),))
        if method == "session/set_mode":
            return Step(send=(self._send_prompt(self._opening),))
        if method == "session/prompt":
            self._in_prompt = False
            if isinstance(result, dict) and result.get("stopReason") == "cancelled":
                return Step(failed="the Kimi turn was cancelled")
            ok, msg = self._check_wire_turn()
            if not ok:
                return Step(failed=f"the turn ended in an error: {msg}")
            if self._queued_reply is not None:
                queued = self._queued_reply
                self._queued_reply = None
                return Step(send=(self._send_prompt(queued),))
            return Step(asks=True, turn_ended=True)
        return Step()

    def reply(self, text: str) -> list[dict[str, Any]]:
        if self._menu is not None:
            req_id, options = self._menu
            self._menu = None
            needle = text.strip().casefold()
            opt_id = next(
                (
                    o.get("optionId")
                    for o in options
                    if str(o.get("kind", "")).startswith("allow")
                    and isinstance(o.get("name"), str)
                    and o["name"].strip().casefold() == needle
                ),
                None,
            )
            if opt_id is not None:
                return [{"jsonrpc": "2.0", "id": req_id, "result": {"outcome": {"outcome": "selected", "optionId": opt_id}}}]
            self._queued_reply = text
            return [{"jsonrpc": "2.0", "id": req_id, "result": {"outcome": {"outcome": "cancelled"}}}]
        return [self._send_prompt(text)]

    def decline(self) -> list[dict[str, Any]]:
        if self._menu is not None:
            req_id, _ = self._menu
            self._menu = None
            return [{"jsonrpc": "2.0", "id": req_id, "result": {"outcome": {"outcome": "cancelled"}}}]
        return []


class KimiHarness:
    name = "kimi"
    provider = "kimi"
    upstream = "https://api.kimi.com/coding/v1"
    marks_subagents = False

    def image(self, pair: Pair) -> str:
        return harness_image(self.name, pair.cli_version)

    def env(self, pair: Pair) -> dict[str, str]:
        prov = resolve_provider(pair, load_providers())
        if prov.wire_format == "anthropic-messages":
            ptype, base = "anthropic", METER_URL
        elif prov.name == "kimi":
            ptype, base = "kimi", f"{METER_URL}/v1"
        else:
            ptype, base = "openai", f"{METER_URL}/v1"
        return {
            "KIMI_CODE_HOME": KIMI_HOME,
            "KIMI_MODEL_API_KEY": "placeholder",
            "KIMI_MODEL_NAME": pair.model,
            "KIMI_MODEL_THINKING_EFFORT": pair.effort,
            "KIMI_MODEL_PROVIDER_TYPE": ptype,
            "KIMI_MODEL_BASE_URL": base,
            "KIMI_CODE_NO_AUTO_UPDATE": "1",
            "KIMI_DISABLE_TELEMETRY": "1",
            "KIMI_DISABLE_CRON": "1",
            "KIMI_CODE_BACKGROUND_KEEP_ALIVE_ON_EXIT": "false",
        }

    def install_arm(self, container: str, arm: Arm) -> None:
        if arm.has_superpowers:
            setup_step(
                container,
                f"python3 -c {shlex.quote(_VALIDATE_PLUGIN_PY)} {shlex.quote(SUPERPOWERS_EXPORT)} >> {shlex.quote(SETUP_LOG)} 2>&1",
                "validating Kimi Superpowers plugin manifest",
            )
        payload = json.dumps(installed_plugins_payload(has_superpowers=arm.has_superpowers), indent=2)
        setup_step(
            container,
            f"mkdir -p {shlex.quote(KIMI_HOME)}/plugins && printf '%s\\n' {shlex.quote(payload)} > {shlex.quote(PLUGINS_JSON)}",
            "writing Kimi installed plugins",
        )

    def check_arm(self, container: str, arm: Arm) -> None:
        out = setup_step(container, f"cat {shlex.quote(PLUGINS_JSON)}", "reading Kimi installed plugins")
        data = json.loads(out)
        enabled = [p.get("id") for p in data.get("plugins", []) if isinstance(p, dict) and p.get("enabled")]
        if arm.has_superpowers and "superpowers" not in enabled:
            raise SetupFailed(f"arm {arm.name!r} expects superpowers enabled in Kimi; got {enabled}")
        if not arm.has_superpowers and enabled:
            raise SetupFailed(f"arm {arm.name!r} expects no Kimi plugins; got {enabled}")

    def start_argv(self, pair: Pair, arm: Arm, opening: str) -> list[str]:
        return ["kimi", "--output-format", "stream-json", "-p", opening]

    def channel(self, pair: Pair, arm: Arm, run_folder: Path | None = None) -> Channel:
        return KimiChannel(pair, run_folder)

    def native_usage(self, run_folder: Path) -> NativeUsage | None:
        sessions = run_folder / KIMI_HOME_IN_RUN_FOLDER / "sessions"
        total = ZERO
        saw = False
        for path in safe_native_files(sessions, "wire.jsonl"):
            for entry in json_lines(path):
                if entry.get("type") != "usage.record" or not isinstance(entry.get("usage"), dict):
                    continue
                u = entry["usage"]
                saw = True
                total += TokenCounts(
                    uncached_input=int(u.get("inputOther") or 0),
                    cache_read=int(u.get("inputCacheRead") or 0),
                    cache_write=int(u.get("inputCacheCreation") or 0),
                    output=int(u.get("output") or 0),
                )
        return NativeUsage(tokens=total, spend_usd=None) if saw else None

    def transcript_markdown(self, run_folder: Path) -> str:
        return events_transcript(self.events(run_folder))

    def events(self, run_folder: Path) -> list[Event]:
        return kimi_events(run_folder)

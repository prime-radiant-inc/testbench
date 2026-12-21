"""The Pi coding-agent harness (`@earendil-works/pi-coding-agent` + `pi-subagents`)."""

import json
import shlex
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from testbench.batch import Arm, Pair
from testbench.conversation import Channel, Step
from testbench.docker import harness_image
from testbench.harness import Event, NativeUsage
from testbench.harness.common import (
    HARNESS_STDOUT,
    METER_URL,
    NATIVE_FOLDER,
    SUPERPOWERS_EXPORT,
    events_transcript,
    json_lines,
    reason,
    safe_native_files,
    setup_step,
    user_words,
)
from testbench.providers import load_providers, resolve_provider
from testbench.usage import ZERO, TokenCounts

PI_DIR = f"{NATIVE_FOLDER}/pi"
PI_DIR_IN_RUN_FOLDER = Path("native/pi")
PI_SUBAGENTS = "/usr/local/lib/node_modules/pi-subagents"
MODELS_ENV = "PI_TESTBENCH_MODELS_JSON"
DEFAULT_MODEL_ENV = "PI_TESTBENCH_MODEL"
UI_DIALOG_METHODS = frozenset({"select", "confirm", "input", "editor"})


def _session_flags(pair: Pair, arm: Arm) -> list[str]:
    flags = [
        "--provider", "metered", "--model", pair.model, "--thinking", pair.effort,
        "--no-extensions",
    ]
    if arm.has_superpowers:
        flags.extend(["--extension", SUPERPOWERS_EXPORT])
    flags.extend(["--extension", PI_SUBAGENTS, "--no-skills"])
    if arm.has_superpowers:
        flags.extend(["--skill", f"{SUPERPOWERS_EXPORT}/skills"])
    return flags


def build_models_config(pair: Pair) -> dict[str, Any]:
    prov = resolve_provider(pair, load_providers())
    api = "openai-completions" if prov.wire_format == "openai-chat" else "openai-responses"
    model_entry: dict[str, Any] = {"id": pair.model, "name": pair.model, "reasoning": True}
    if prov.name == "openrouter":
        model_entry["compat"] = {"thinkingFormat": "openrouter"}
    elif prov.name in ("zai", "deepseek"):
        model_entry["compat"] = {"thinkingFormat": "zai"}
    return {
        "providers": {
            "metered": {
                "baseUrl": f"{METER_URL}/v1",
                "api": api,
                "apiKey": "placeholder",
                "models": [model_entry],
            }
        }
    }


def _arg_text(args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    for k in ("path", "file_path", "command", "task", "agent", "prompt", "pattern"):
        v = args.get(k)
        if isinstance(v, str) and v:
            return v
    return json.dumps(args)


def _collect_events(
    entries: list[dict[str, Any]], *, sub: bool = False, include_user_messages: bool = False
) -> list[Event]:
    failed: set[str] = set()
    for entry in entries:
        msg = entry.get("message") if entry.get("type") in ("message", "message_end") else entry
        if isinstance(msg, dict) and msg.get("role") == "toolResult" and msg.get("isError") is True:
            tid = msg.get("toolCallId")
            if isinstance(tid, str):
                failed.add(tid)
        elif entry.get("type") == "tool_execution_end" and entry.get("isError") is True:
            tid = entry.get("toolCallId")
            if isinstance(tid, str):
                failed.add(tid)
    events: list[Event] = []
    for entry in entries:
        if not sub and (words := user_words(entry)) is not None:
            events.append(Event("user", "", words))
            continue
        msg = entry.get("message") if entry.get("type") in ("message", "message_end") else entry
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role == "user" and include_user_messages and not sub and isinstance(content, list):
            text = "".join(
                b.get("text", "")
                for b in content
                if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
            ).strip()
            if text:
                events.append(Event("user", "", text))
            continue
        if role != "assistant" or not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype in ("toolCall", "tool_use") and isinstance(block.get("name"), str):
                tid = block.get("id")
                ok = not (isinstance(tid, str) and tid in failed)
                args = block.get("arguments") if "arguments" in block else block.get("input")
                events.append(Event("tool", block["name"], _arg_text(args), sub=sub, ok=ok))
            elif (
                not sub
                and btype == "text"
                and isinstance(block.get("text"), str)
                and block["text"].strip()
            ):
                events.append(Event("message", "", block["text"].strip()))
    return events


def _entry_ts_ms(entry: Mapping[str, Any]) -> float | None:
    msg = entry.get("message")
    if isinstance(msg, Mapping):
        mts = msg.get("timestamp")
        if isinstance(mts, int | float) and not isinstance(mts, bool):
            return float(mts)
    iso = entry.get("timestamp")
    if isinstance(iso, str) and iso:
        try:
            return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000.0
        except ValueError:
            return None
    return None


def _active_children(child_files: Sequence[Path]) -> list[tuple[float | None, list[Event]]]:
    """Collect tool events only from child sessions that actually ran an assistant turn."""
    batches: list[tuple[float | None, list[Event]]] = []
    for path in child_files:
        entries = list(json_lines(path))
        has_assistant = False
        first_ts: float | None = None
        for entry in entries:
            msg = entry.get("message") if entry.get("type") in ("message", "message_end") else entry
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                has_assistant = True
                if first_ts is None:
                    first_ts = _entry_ts_ms(entry)
        if not has_assistant:
            continue
        tools = [e for e in _collect_events(entries, sub=True) if e.kind == "tool"]
        if not tools:
            child_name = path.parent.parent.name or path.parent.name
            tools = [Event("tool", "sub-agent", child_name, sub=True, ok=True)]
        batches.append((first_ts, tools))
    return batches


def _events_with_children(
    entries: Sequence[dict[str, Any]],
    children: Sequence[tuple[float | None, list[Event]]],
    *,
    include_user_messages: bool,
) -> list[Event]:
    """Group parent events by user turn and place timestamped child batches in their turn."""
    turn_entries: list[list[dict[str, Any]]] = [[]]
    for entry in entries:
        msg = entry.get("message") if entry.get("type") in ("message", "message_end") else entry
        is_user = user_words(entry) is not None or (
            include_user_messages
            and isinstance(msg, dict)
            and msg.get("role") == "user"
            and isinstance(msg.get("content"), list)
        )
        if is_user:
            turn_entries.append([entry])
        else:
            turn_entries[-1].append(entry)

    turns: list[tuple[float | None, list[Event]]] = []
    for chunk in turn_entries:
        evs = _collect_events(chunk, sub=False, include_user_messages=include_user_messages)
        if not evs:
            continue
        turn_ts = next((ts for e in chunk if (ts := _entry_ts_ms(e)) is not None), None)
        turns.append((turn_ts, evs))

    has_turn_ts = any(ts is not None for ts, _ in turns)
    trailing: list[Event] = []
    for child_ts, child_evs in children:
        if child_ts is not None and has_turn_ts:
            target = 0
            for idx, (turn_ts, _) in enumerate(turns):
                if turn_ts is not None and turn_ts <= child_ts:
                    target = idx
            turns[target][1].extend(child_evs)
        else:
            trailing.extend(child_evs)
    return [ev for _, evs in turns for ev in evs] + trailing


def pi_events(run_folder: Path) -> list[Event]:
    sess_dir = run_folder / PI_DIR_IN_RUN_FOLDER / "sessions"
    files = safe_native_files(sess_dir, "*.jsonl")
    main_files = [p for p in files if len(p.relative_to(sess_dir).parts) == 1]
    child_files = [
        p
        for p in files
        if len(rel := p.relative_to(sess_dir).parts) > 1 and "subagent-artifacts" not in rel
    ]
    children = _active_children(child_files)

    stream = run_folder / HARNESS_STDOUT
    if stream.is_file():
        stream_entries = list(json_lines(stream))
        if stream_entries:
            return _events_with_children(stream_entries, children, include_user_messages=False)

    main_entries: list[dict[str, Any]] = []
    for path in main_files:
        main_entries.extend(json_lines(path))
    if main_entries:
        return _events_with_children(main_entries, children, include_user_messages=True)
    return [ev for _, cevs in children for ev in cevs]


class PiChannel:
    """Pi (`--mode rpc`) headless multi-turn conversation channel."""

    def __init__(self, pair: Pair, arm: Arm) -> None:
        self._pair = pair
        self._arm = arm
        self._last_id = 0
        self._awaiting_prompt_id: str | None = None
        self._prompt_active = False
        self._turn_error: str | None = None

    def _next_id(self) -> str:
        self._last_id += 1
        return f"req-{self._last_id}"

    def argv(self) -> list[str]:
        return ["pi", "--mode", "rpc", *_session_flags(self._pair, self._arm)]

    def open(self, opening: str) -> list[dict[str, Any]]:
        req_id = self._next_id()
        self._awaiting_prompt_id = req_id
        self._prompt_active = False
        self._turn_error = None
        return [{"id": req_id, "type": "prompt", "message": opening}]

    def receive(self, line: dict[str, Any]) -> Step:
        ltype = line.get("type")
        if ltype == "extension_ui_request":
            if line.get("method") in UI_DIALOG_METHODS and isinstance(req_id := line.get("id"), str):
                return Step(send=({"type": "extension_ui_response", "id": req_id, "cancelled": True},))
            return Step()
        if ltype == "response" and line.get("id") == self._awaiting_prompt_id:
            if line.get("success") is False:
                return Step(
                    failed=f"Pi refused {reason(line.get('command'))}: {reason(line.get('error'))}"
                )
            data = line.get("data")
            if isinstance(data, dict) and data.get("disposition") == "handled":
                self._prompt_active = False
                self._awaiting_prompt_id = None
                return Step(asks=True, turn_ended=True)
            self._prompt_active = True
            return Step()
        if ltype == "auto_retry_start":
            self._turn_error = None
            return Step()
        if ltype == "message_end":
            msg = line.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                if msg.get("stopReason") == "error":
                    self._turn_error = reason(msg.get("errorMessage"))
                else:
                    self._turn_error = None
            return Step()
        if ltype == "agent_settled":
            if not self._prompt_active:
                return Step()
            self._prompt_active = False
            self._awaiting_prompt_id = None
            err = self._turn_error
            self._turn_error = None
            if err is not None:
                return Step(failed=f"the turn ended in an error: {err}")
            if line.get("aborted") is True:
                return Step(failed="the Pi turn was aborted")
            return Step(asks=True, turn_ended=True)
        return Step()

    def reply(self, text: str) -> list[dict[str, Any]]:
        req_id = self._next_id()
        self._awaiting_prompt_id = req_id
        self._prompt_active = False
        self._turn_error = None
        return [{"id": req_id, "type": "prompt", "message": text, "streamingBehavior": "followUp"}]

    def decline(self) -> list[dict[str, Any]]:
        return []


class PiHarness:
    name = "pi"
    provider = "openrouter"
    upstream = "https://openrouter.ai/api/v1"
    marks_subagents = False

    def image(self, pair: Pair) -> str:
        return harness_image(self.name, pair.cli_version)

    def env(self, pair: Pair) -> dict[str, str]:
        return {
            "PI_CODING_AGENT_DIR": PI_DIR,
            "PI_OFFLINE": "1",
            "PI_TELEMETRY": "0",
            MODELS_ENV: json.dumps(build_models_config(pair), indent=2),
            DEFAULT_MODEL_ENV: pair.model,
        }

    def install_arm(self, container: str, arm: Arm) -> None:
        settings_py = (
            "import json, os, pathlib; "
            f"d = pathlib.Path({PI_DIR!r}); (d / 'sessions').mkdir(parents=True, exist_ok=True); "
            "(d / 'models.json').write_text(os.environ['PI_TESTBENCH_MODELS_JSON'] + '\\n'); "
            "(d / 'settings.json').write_text(json.dumps({"
            "'defaultProvider': 'metered', "
            "'defaultModel': os.environ['PI_TESTBENCH_MODEL'], "
            f"'sessionDir': {f'{PI_DIR}/sessions'!r}"
            "}) + '\\n'); "
            "(d / 'auth.json').write_text(json.dumps({'metered': {'type': 'api_key', 'key': 'placeholder'}}) + '\\n')"
        )
        setup_step(container, f"python3 -c {shlex.quote(settings_py)}", "configuring Pi agent files")
        if arm.has_superpowers:
            setup_step(
                container,
                f"test -f {shlex.quote(SUPERPOWERS_EXPORT)}/.pi/extensions/superpowers.ts "
                f"&& test -f {shlex.quote(SUPERPOWERS_EXPORT)}/skills/using-superpowers/SKILL.md",
                "checking Pi Superpowers extension and skills",
            )

    def check_arm(self, container: str, arm: Arm) -> None:
        script = (
            f"test -f {PI_DIR}/models.json && test -f {PI_DIR}/settings.json && test -f {PI_DIR}/auth.json"
        )
        if not arm.has_superpowers:
            script += f" && test ! -e {shlex.quote(SUPERPOWERS_EXPORT)}"
        setup_step(container, script, "checking Pi setup")

    def start_argv(self, pair: Pair, arm: Arm, opening: str) -> list[str]:
        return ["pi", "--print", "--mode", "json", *_session_flags(pair, arm), opening]

    def channel(self, pair: Pair, arm: Arm, run_folder: Path | None = None) -> Channel:
        return PiChannel(pair, arm)

    def native_usage(self, run_folder: Path) -> NativeUsage | None:
        sess_dir = run_folder / PI_DIR_IN_RUN_FOLDER / "sessions"
        total = ZERO
        saw = False
        seen_ids: set[tuple[str, str]] = set()
        for path in safe_native_files(sess_dir, "*.jsonl"):
            for entry in json_lines(path):
                entry_id, entry_ts = entry.get("id"), entry.get("timestamp")
                if isinstance(entry_id, str) and isinstance(entry_ts, str):
                    key = (entry_id, entry_ts)
                    if key in seen_ids:
                        continue
                    seen_ids.add(key)
                etype = entry.get("type")
                u: object = None
                if etype == "message":
                    msg = entry.get("message")
                    if isinstance(msg, dict) and msg.get("role") == "assistant":
                        u = msg.get("usage")
                elif etype in ("usage", "compaction", "branch_summary"):
                    u = entry.get("usage")
                if not isinstance(u, dict):
                    continue
                saw = True
                total += TokenCounts(
                    uncached_input=int(u.get("input") or 0),
                    cache_read=int(u.get("cacheRead") or 0),
                    cache_write=int(u.get("cacheWrite") or 0),
                    output=int(u.get("output") or 0),
                )
        return NativeUsage(tokens=total, spend_usd=None) if saw else None

    def transcript_markdown(self, run_folder: Path) -> str:
        return events_transcript(self.events(run_folder))

    def events(self, run_folder: Path) -> list[Event]:
        return pi_events(run_folder)

"""The Antigravity (`agy`) CLI harness."""

import json
import shlex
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
    events_transcript,
    json_lines,
    reason,
    safe_native_files,
    setup_step,
    user_words,
)
from testbench.usage import ZERO, TokenCounts

GEMINI_DIR = f"{NATIVE_FOLDER}/gemini"
GEMINI_DIR_IN_RUN_FOLDER = Path("native/gemini")
SETTINGS = f"{NATIVE_FOLDER}/agy-settings.json"
SETUP_LOG = f"{NATIVE_FOLDER}/agy-setup.log"
CHECKED_SKILL = "skills/brainstorming/SKILL.md"


def _common_flags(pair: Pair) -> list[str]:
    return [
        "--gemini_dir", GEMINI_DIR,
        "--settings", SETTINGS,
        "--output-format", "stream-json",
        "--dangerously-skip-permissions",
        "--model", pair.model,
        "--effort", pair.effort,
    ]


def _scalar_text(arg_map: Any, keys: tuple[str, ...]) -> str:
    if isinstance(arg_map, dict):
        for k in keys:
            v = arg_map.get(k)
            if isinstance(v, str) and v:
                return v
        for v in arg_map.values():
            if isinstance(v, str) and v:
                return v
    return ""


_EDIT_TOOLS = frozenset({
    "edit_file",
    "write_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "sed_file",
    "notebook_edit",
    "Write",
    "Edit",
    "MultiEdit",
    "NotebookEdit",
})


def _tool_text(name: str, arg_map: Any) -> str:
    if name in ("view_file", "read_file", "Read"):
        return _scalar_text(arg_map, ("AbsolutePath", "Path", "file_path", "path"))
    if name in _EDIT_TOOLS:
        return _scalar_text(
            arg_map, ("Path", "TargetFile", "AbsolutePath", "file_path", "notebook_path", "path")
        )
    if name in ("run_command", "Bash"):
        return _scalar_text(arg_map, ("CommandLine", "command"))
    if name == "invoke_subagent":
        return _scalar_text(arg_map, ("Role", "Prompt", "prompt"))
    return _scalar_text(arg_map, ()) or (json.dumps(arg_map) if isinstance(arg_map, dict) else "")


def _strip_user_request(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("<USER_REQUEST>") and stripped.endswith("</USER_REQUEST>"):
        return stripped.removeprefix("<USER_REQUEST>").removesuffix("</USER_REQUEST>").strip()
    return stripped


def _brain_events(brain: Path, *, main_conv_id: str | None, sub_only: bool) -> list[Event]:
    out: list[Event] = []
    for path in safe_native_files(brain, "transcript.jsonl"):
        conv_id = path.parent.parent.parent.name
        if sub_only and main_conv_id is not None and conv_id == main_conv_id:
            continue
        for entry in json_lines(path):
            etype = entry.get("type")
            if not sub_only and etype == "USER_INPUT" and isinstance(entry.get("content"), str):
                text = _strip_user_request(entry["content"])
                if text:
                    out.append(Event("user", "", text))
            elif etype == "PLANNER_RESPONSE":
                for tc in entry.get("tool_calls") or ():
                    if isinstance(tc, dict) and isinstance(tc.get("name"), str):
                        out.append(Event("tool", tc["name"], _tool_text(tc["name"], tc.get("args")), sub=sub_only))
                if not sub_only and isinstance(entry.get("content"), str) and entry["content"].strip():
                    out.append(Event("message", "", entry["content"].strip()))
    return out


def agy_events(stream_path: Path, run_folder: Path | None = None) -> list[Event]:
    """Extract normalized events from `harness.stdout` stream-json, plus child brain tool calls."""
    raw_entries = list(json_lines(stream_path)) if stream_path.is_file() else []
    failed_ids: set[str] = set()
    for entry in raw_entries:
        msg = entry.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if entry.get("type") == "user" and isinstance(content, list):
            for block in content:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "tool_result"
                    and block.get("is_error") is True
                    and isinstance(block.get("tool_use_id"), str)
                ):
                    failed_ids.add(block["tool_use_id"])

    events: list[Event] = []
    main_conv_id: str | None = None
    deltas: dict[tuple[str, object], list[str]] = {}
    turn_had_text = False
    for entry in raw_entries:
        if (words := user_words(entry)) is not None:
            events.append(Event("user", "", words))
            turn_had_text = False
            deltas.clear()
        elif entry.get("event") == "init":
            if isinstance(cid := entry.get("conversation_id"), str) and cid:
                main_conv_id = cid
        elif entry.get("event") == "step_update" and isinstance(su := entry.get("step_update"), dict):
            conv = str(entry.get("conversation_id") or "")
            sidx = su.get("step_index")
            stype, state = su.get("step_type"), su.get("state")
            if stype == "agent_response":
                if isinstance(td := su.get("text_delta"), str):
                    deltas.setdefault((conv, sidx), []).append(td)
                if state == "DONE":
                    text = "".join(deltas.pop((conv, sidx), ())).strip()
                    if text:
                        events.append(Event("message", "", text))
                        turn_had_text = True
            elif stype in ("tool", "subagent") and state in ("DONE", "ERROR"):
                raw_tinfo = su.get("tool_info")
                tinfo: dict[str, Any] = raw_tinfo if isinstance(raw_tinfo, dict) else {}
                tname = su.get("tool_name") or tinfo.get("name")
                params = tinfo.get("parameters") or su.get("parameters")
                ok = state != "ERROR" and not su.get("error") and tinfo.get("is_error") is not True
                if isinstance(tname, str):
                    events.append(Event("tool", tname, _tool_text(tname, params), ok=ok))
        elif entry.get("event") == "result":
            res = entry.get("result")
            if not turn_had_text and isinstance(res, dict) and isinstance(res.get("response"), str):
                text = res["response"].strip()
                if text:
                    events.append(Event("message", "", text))
            turn_had_text = False
            deltas.clear()
        elif entry.get("type") == "assistant" and isinstance(msg := entry.get("message"), dict):
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "tool_use" and isinstance(block.get("name"), str):
                    tid = block.get("id")
                    ok = not (isinstance(tid, str) and tid in failed_ids)
                    events.append(
                        Event("tool", block["name"], _tool_text(block["name"], block.get("input")), ok=ok)
                    )
                elif btype == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                    events.append(Event("message", "", block["text"].strip()))

    if run_folder is None:
        return events
    brain = run_folder / GEMINI_DIR_IN_RUN_FOLDER / "antigravity-cli" / "brain"
    if events:
        if main_conv_id is not None:
            events.extend(_brain_events(brain, main_conv_id=main_conv_id, sub_only=True))
        return events
    return _brain_events(brain, main_conv_id=None, sub_only=False)


class AgyChannel:
    """Antigravity (`agy`) headless stream-json conversation channel."""

    def __init__(self, pair: Pair) -> None:
        self._pair = pair

    def argv(self) -> list[str]:
        return ["agy", "--input-format", "stream-json", *_common_flags(self._pair)]

    def open(self, opening: str) -> list[dict[str, Any]]:
        return [{"event": "user", "message": {"content": opening}}]

    def receive(self, line: dict[str, Any]) -> Step:
        if line.get("event") == "result":
            res = line.get("result")
            if isinstance(res, dict) and res.get("status") == "ERROR":
                return Step(failed=f"the turn ended in an error: {reason(res.get('error'))}")
            return Step(asks=True, turn_ended=True)
        return Step()

    def reply(self, text: str) -> list[dict[str, Any]]:
        return [{"event": "user", "message": {"content": text}}]

    def decline(self) -> list[dict[str, Any]]:
        return []


class AgyHarness:
    name = "agy"
    provider = "gemini"
    upstream = "https://generativelanguage.googleapis.com"
    marks_subagents = False

    def image(self, pair: Pair) -> str:
        return harness_image(self.name, pair.cli_version)

    def env(self, pair: Pair) -> dict[str, str]:
        return {
            "AGY_CLI_DISABLE_AUTO_UPDATE": "1",
            "GEMINI_API_KEY": "placeholder",
            "GOOGLE_GEMINI_BASE_URL": METER_URL,
        }

    def install_arm(self, container: str, arm: Arm) -> None:
        settings = json.dumps({"modelProvider": "gemini"})
        setup_step(
            container,
            f"mkdir -p {shlex.quote(GEMINI_DIR)} && printf '%s' {shlex.quote(settings)} > {shlex.quote(SETTINGS)}",
            "writing Antigravity settings",
        )
        if arm.has_superpowers:
            setup_step(
                container,
                f"agy --gemini_dir {shlex.quote(GEMINI_DIR)} plugin install {shlex.quote(SUPERPOWERS_EXPORT)} >> {shlex.quote(SETUP_LOG)} 2>&1",
                "installing Superpowers plugin in Antigravity",
            )

    def check_arm(self, container: str, arm: Arm) -> None:
        out = setup_step(
            container,
            f"agy --gemini_dir {shlex.quote(GEMINI_DIR)} plugin list --json 2>> {shlex.quote(SETUP_LOG)}",
            "listing Antigravity plugins",
        )
        try:
            plugins = json.loads(out or "[]")
        except ValueError as error:
            raise SetupFailed(f"agy plugin list --json did not return valid JSON: {error}") from None
        names = {p.get("name") for p in plugins if isinstance(p, dict) and p.get("enabled", True)}
        if arm.has_superpowers:
            if "superpowers" not in names:
                raise SetupFailed(f"arm {arm.name!r} expects superpowers enabled in agy; got {sorted(n for n in names if n)}")
        elif "superpowers" in names:
            raise SetupFailed(f"arm {arm.name!r} expects no superpowers in agy; got {sorted(n for n in names if n)}")

    def start_argv(self, pair: Pair, arm: Arm, opening: str) -> list[str]:
        return ["agy", *_common_flags(pair), f"--print={opening}"]

    def channel(self, pair: Pair, arm: Arm, run_folder: Path | None = None) -> Channel:
        return AgyChannel(pair)

    def native_usage(self, run_folder: Path) -> NativeUsage | None:
        brain = run_folder / GEMINI_DIR_IN_RUN_FOLDER / "antigravity-cli" / "brain"
        total = ZERO
        saw = False
        for path in safe_native_files(brain, "transcript.jsonl"):
            for entry in json_lines(path):
                if entry.get("type") != "PLANNER_RESPONSE":
                    continue
                if "input_tokens" not in entry and "output_tokens" not in entry:
                    continue
                saw = True
                total += TokenCounts(
                    uncached_input=int(entry.get("input_tokens") or 0),
                    cache_read=int(entry.get("cache_read_tokens") or 0),
                    cache_write=int(entry.get("cache_write_tokens") or 0),
                    output=int(entry.get("output_tokens") or 0),
                )
        return NativeUsage(tokens=total, spend_usd=None) if saw else None

    def transcript_markdown(self, run_folder: Path) -> str:
        return events_transcript(self.events(run_folder))

    def events(self, run_folder: Path) -> list[Event]:
        return agy_events(run_folder / HARNESS_STDOUT, run_folder)

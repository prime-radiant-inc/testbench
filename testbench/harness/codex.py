"""The Codex CLI harness.

Codex keeps its config, plugins and session rollouts in `CODEX_HOME`, which is inside the run
folder so they are kept with the run. A Superpowers arm is installed from the read-only export
at `/opt/superpowers` as a local plugin marketplace; any other enabled plugin is disabled.
Codex reaches the provider through the meter with a placeholder key.
"""

import re
import shlex
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from testbench.batch import Arm, Pair
from testbench.conversation import Step
from testbench.docker import harness_image
from testbench.harness import Event, NativeUsage, SetupFailed
from testbench.harness.common import (
    HARNESS_STDOUT,
    METER_URL,
    NATIVE_FOLDER,
    SUPERPOWERS_EXPORT,
    UNANSWERED_REQUEST,
    USER_IN_TRANSCRIPT,
    WORKSPACE,
    json_lines,
    reason,
    safe_native_files,
    setup_step,
    transcript,
    user_words,
)
from testbench.usage import ZERO, TokenCounts, classify_openai

CODEX_HOME = f"{NATIVE_FOLDER}/codex"
CODEX_HOME_IN_RUN_FOLDER = Path("native/codex")
PLUGIN_SNAPSHOT = f"{CODEX_HOME}/plugin-snapshot"
SETUP_LOG = f"{CODEX_HOME}/setup.log"
SUPERPOWERS_PLUGIN = "superpowers@superpowers-dev"
SUPERPOWERS_PLUGIN_PREFIX = "superpowers@"
INSTALLED_PLUGIN_CACHE = f"{CODEX_HOME}/plugins/cache/superpowers-dev"
CHECKED_SKILL = "skills/brainstorming/SKILL.md"
ENABLED_STATUS = "installed, enabled"
METER_BASE_URL = f"{METER_URL}/v1"
# A provider entry of its own, rather than `openai_base_url`, so Codex sends over HTTPS from the
# start: the meter refuses WebSockets, and the built-in provider would retry one for seconds on
# every thread. Standalone web search keeps the web tool the built-in provider offers the model.
METERED_PROVIDER = (
    f'model_providers.metered={{name="metered", base_url="{METER_BASE_URL}", '
    'env_key="CODEX_API_KEY", wire_api="responses", supports_websockets=false, '
    "supports_standalone_web_search=true}"
)
# The app server's names for the kinds of item that `codex exec` names otherwise.
EXEC_KIND_OF = {
    "agentMessage": "agent_message", "AgentMessage": "agent_message",
    "commandExecution": "command_execution", "CommandExecution": "command_execution",
    "fileChange": "file_change", "FileChange": "file_change",
    "webSearch": "web_search", "WebSearch": "web_search",
    "collabAgentToolCall": "collab_tool_call", "CollabAgentToolCall": "collab_tool_call",
    "SubAgentActivity": "subAgentActivity",
}
# App server / rollout items that are passed over: reasoning and echoed user messages.
APP_SERVER_PASSED_OVER = {"reasoning", "userMessage", "Reasoning", "UserMessage"}
# The app server's item, in the main agent's thread, for a sub-agent starting or ending.
SUB_AGENT_ACTIVITY = "subAgentActivity"
CLIENT_INFO = {"name": "testbench", "title": "testbench", "version": "1"}
# JSON-RPC's code for a method the receiver does not serve.
METHOD_NOT_FOUND = -32601
# The first Codex version whose session files record usage for each response.
MIN_CLI_VERSION = (0, 153, 0)
CLI_VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+")

LOGGED = f">> {shlex.quote(SETUP_LOG)} 2>&1"
CREATE_CODEX_HOME_SCRIPT = f"mkdir -p {shlex.quote(CODEX_HOME)}"
# Codex installs a local marketplace plugin with `git clone`, so the export becomes a
# one-commit repository first. The image sets a system-level git identity.
SNAPSHOT_SCRIPT = (
    f"{{ cp -R {SUPERPOWERS_EXPORT}/. {PLUGIN_SNAPSHOT} "
    f"&& git -C {PLUGIN_SNAPSHOT} init -q "
    f"&& git -C {PLUGIN_SNAPSHOT} add -A "
    f"&& git -C {PLUGIN_SNAPSHOT} commit -qm snapshot; }} {LOGGED}"
)
INSTALL_SCRIPT = (
    f"{{ codex plugin marketplace add {PLUGIN_SNAPSHOT} "
    f"&& codex plugin add {SUPERPOWERS_PLUGIN}; }} {LOGGED}"
)
COMPARE_SKILL_SCRIPT = (
    f"installed=$(find {INSTALLED_PLUGIN_CACHE} -path '*/{CHECKED_SKILL}' | head -1) "
    f'&& cmp -s "$installed" {SUPERPOWERS_EXPORT}/{CHECKED_SKILL}'
)
PLUGIN_LIST_SCRIPT = f"codex plugin list 2>> {shlex.quote(SETUP_LOG)}"
_FEATURE_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
_KEY_ASSIGN_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*=")
_APPLY_FEATURES_PY = (
    "import pathlib, re, sys; "
    "p = pathlib.Path(sys.argv[1]); "
    "upd = dict(kv.split('=', 1) for kv in sys.argv[2:]); "
    "sec_re, key_re = re.compile(r'^\\s*\\[([^\\]]+)\\]\\s*(?:#.*)?$'), re.compile(r'^\\s*([A-Za-z0-9_.-]+)\\s*='); "
    "lines = p.read_text().splitlines() if p.is_file() else []; "
    "out, sec, had = [], None, False; "
    "add = lambda: out.extend(f'{k} = {v}' for k, v in upd.items()); "
    "[((add() if sec == 'features' else None), out.append(ln), "
    "sec := m.group(1).strip(), had := had or (sec == 'features')) if (m := sec_re.match(ln)) "
    "else (None if sec == 'features' and (km := key_re.match(ln)) and km.group(1) in upd else out.append(ln)) "
    "for ln in lines]; "
    "add() if sec == 'features' else (out.extend(['[features]', *(f'{k} = {v}' for k, v in upd.items())]) if not had else None); "
    "p.write_text('\\n'.join(out) + '\\n')"
)
_CHECK_NO_SKILLS_PY = (
    "import os, pathlib, sys; r = pathlib.Path(sys.argv[1]); seen, hits = set(), []\n"
    "if r.exists():\n"
    " sys_dir = r / 'skills' / '.system'\n"
    " for dp, dirs, files in os.walk(r, followlinks=True, onerror=lambda _: None):\n"
    "  st = os.stat(dp); k = (st.st_dev, st.st_ino)\n"
    "  if k in seen or (pathlib.Path(dp) == sys_dir and not sys_dir.is_symlink()): dirs.clear(); continue\n"
    "  seen.add(k)\n"
    "  if 'SKILL.md' in files: hits.append(str(pathlib.Path(dp) / 'SKILL.md'))\n"
    "if hits: print('\\n'.join(hits))"
)


def arm_features_toml(arm: Arm) -> dict[str, bool]:
    """Codex `[features]` flags isolating marketplace discovery and disabling plugins on none."""
    features: dict[str, bool] = {"plugin_discovery_prefetch": False, "remote_plugin": False}
    if not arm.has_superpowers:
        features["plugins"] = False
    return features


def merge_features_toml(existing: str, features: Mapping[str, bool]) -> str:
    """Update or insert `[features]` keys in `existing` without duplicating sections or dropping others."""
    rendered = {k: ("true" if v else "false") for k, v in features.items()}
    out: list[str] = []
    section: str | None = None
    had_features = False
    for line in existing.splitlines():
        sec_match = _FEATURE_SECTION_RE.match(line)
        if sec_match:
            if section == "features":
                out.extend(f"{k} = {v}" for k, v in rendered.items())
            section = sec_match.group(1).strip()
            had_features = had_features or (section == "features")
            out.append(line)
            continue
        if section == "features":
            key_match = _KEY_ASSIGN_RE.match(line)
            if key_match and key_match.group(1) in rendered:
                continue
        out.append(line)
    if section == "features":
        out.extend(f"{k} = {v}" for k, v in rendered.items())
    elif not had_features:
        if out and out[-1] != "":
            out.append("")
        out.extend(["[features]", *(f"{k} = {v}" for k, v in rendered.items())])
    return "\n".join(out) + "\n"


def enabled_plugins(plugin_list_output: str) -> list[str]:
    """The names of the enabled plugins in the output of `codex plugin list`."""
    return [
        line.split()[0] for line in plugin_list_output.splitlines() if ENABLED_STATUS in line
    ]


def _usage_by_response(rollout_paths: Sequence[Path]) -> dict[object, TokenCounts]:
    """Each response's usage from the rollouts' `token_usage_record` lines, once per response.

    A sub-agent's rollout repeats records from its parent's, so a response id seen before is
    skipped. A record without a response id cannot be matched, so it is always counted.
    """
    usage: dict[object, TokenCounts] = {}
    for path in rollout_paths:
        for entry in json_lines(path):
            if entry.get("type") != "token_usage_record":
                continue
            payload = entry.get("payload") or {}
            key = payload.get("response_id") or object()
            if key in usage:
                continue
            record = payload.get("usage") or {}
            usage[key] = classify_openai(
                {
                    "input_tokens": record.get("input_tokens"),
                    "output_tokens": record.get("output_tokens"),
                    "input_tokens_details": {
                        "cached_tokens": record.get("cached_input_tokens"),
                        "cache_write_tokens": record.get("cache_write_input_tokens"),
                    },
                }
            )
    return usage


def _unwrap_cmd_list(cmd: Sequence[object]) -> str:
    """Convert rollout `CommandExecution.command` list into a single shell string."""
    parts = [str(part) for part in cmd]
    if len(parts) == 3 and Path(parts[0]).name in ("sh", "bash") and parts[1] in ("-c", "-lc"):
        return parts[2]
    return shlex.join(parts)


def _normalize_item(item: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize app-server or rollout item types to `codex exec` names."""
    kind = item.get("type")
    if not isinstance(kind, str) or kind in APP_SERVER_PASSED_OVER:
        return None
    if kind == "Extension" and item.get("kind") == "web.search":
        mapped = "web_search"
    else:
        mapped = EXEC_KIND_OF.get(kind, kind)
    normalized = dict(item)
    normalized["type"] = mapped
    if mapped == "command_execution" and isinstance(cmd := item.get("command"), list):
        normalized["command"] = _unwrap_cmd_list(cmd)
    return normalized


def _completed_item(entry: dict[str, Any]) -> dict[str, Any] | None:
    """The completed item of a `codex exec --json` line or of an app server notification, with
    its type spelled as `codex exec` spells it; None for any other line, and for an app server
    item that is passed over."""
    if entry.get("type") == "item.completed":
        item = entry.get("item")
        return item if isinstance(item, dict) else None
    params = entry.get("params")
    if entry.get("method") != "item/completed" or not isinstance(params, dict):
        return None
    item = params.get("item")
    return _normalize_item(item) if isinstance(item, dict) else None


def _thread_started(entry: dict[str, Any]) -> str | None:
    """The thread an app server answer names, as the answer to `thread/start` does."""
    result = entry.get("result")
    thread = result.get("thread") if isinstance(result, dict) else None
    thread_id = thread.get("id") if isinstance(thread, dict) else None
    return thread_id if isinstance(thread_id, str) else None


def _read_stream(events_path: Path) -> Iterator[str | tuple[dict[str, Any], bool]]:
    """Each user line's words, and each completed item with whether a sub-agent's, in order.

    The app server sends every thread's items. The session's thread is the one in the first
    answer that names a thread; an item of another thread is a sub-agent's. With no thread
    named, as in a `codex exec --json` stream, every item is the session's.
    """
    session = None
    for entry in json_lines(events_path):
        words = user_words(entry)
        if words is not None:
            yield words
            continue
        if session is None:
            session = _thread_started(entry)
        item = _completed_item(entry)
        if item is not None:
            params = entry.get("params")
            thread = params.get("threadId") if isinstance(params, dict) else None
            yield item, session is not None and isinstance(thread, str) and thread != session


def codex_transcript(events_path: Path) -> str:
    """A Markdown transcript of the agent's messages in a `codex exec --json` stream or an app
    server session's, with the user's words in place. A sub-agent's words are passed over."""
    paragraphs = []
    for read in _read_stream(events_path):
        if isinstance(read, str):
            paragraphs.append(USER_IN_TRANSCRIPT + read)
            continue
        item, sub = read
        if item.get("type") == "agent_message" and not sub:
            text = item.get("text")
            paragraphs += [text] if isinstance(text, str) else []
    return transcript(paragraphs)


def _command_text(command: str) -> str:
    """The command inside Codex's `/bin/sh -lc '<command>'` wrapper, or as reported."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return command
    if len(parts) == 3 and parts[:2] == ["/bin/sh", "-lc"]:
        return parts[2]
    return command


def _change_kind(kind: object) -> str | None:
    """A file change's kind: a string, as `codex exec` gives it, or the `type` of an object."""
    if isinstance(kind, Mapping):
        kind = kind.get("type")
    return kind if isinstance(kind, str) else None


def _changes_text(changes: object) -> str:
    """Each file change's kind and path, separated by commas."""
    if isinstance(changes, Mapping):
        return ", ".join(
            f"{kind} {path}"
            for path, info in changes.items()
            if isinstance(path, str) and (kind := _change_kind(info)) is not None
        )
    if not isinstance(changes, list):
        return ""
    return ", ".join(
        f"{kind} {change['path']}"
        for change in changes
        if isinstance(change, dict)
        and (kind := _change_kind(change.get("kind"))) is not None
        and isinstance(change.get("path"), str)
    )


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _codex_event(item: dict[str, Any]) -> Event | None:
    """The event for one completed item; None for a notice, a blank message, or no type."""
    kind = item.get("type")
    if kind == "command_execution":
        return Event("tool", "shell", _command_text(_string(item.get("command"))))
    if kind == "agent_message":
        text = _string(item.get("text")).strip()
        return Event("message", "", text) if text else None
    if kind == "file_change":
        return Event("tool", "file_change", _changes_text(item.get("changes")))
    if kind == "collab_tool_call":
        return Event("tool", "sub-agent", _string(item.get("tool")))
    if kind == SUB_AGENT_ACTIVITY:
        agent = _string(item.get("agentPath")) or _string(item.get("agent_path"))
        return Event("tool", "sub-agent", f"{_string(item.get('kind'))} {agent}")
    if kind == "web_search":
        return Event("tool", "web_search", _string(item.get("query")))
    # Codex opens every session with two `error` notices about the hook-trust flag.
    if kind == "error" or not isinstance(kind, str):
        return None
    # Any other kind is kept, unread, so that nothing new goes unseen.
    return Event("tool", kind, "")


def codex_events(events_path: Path) -> list[Event]:
    """What the agent did and said, in order, from the completed items of a `codex exec --json`
    stream or an app server session's, with what the user said, from the user lines, in place.

    A `codex exec` stream holds only the main agent's items. An app server stream holds a
    sub-agent's too: its tool calls are kept, marked as a sub-agent's, and its words are passed
    over, as they go to the main agent, not the user.
    """
    events = []
    for read in _read_stream(events_path):
        if isinstance(read, str):
            events.append(Event("user", "", read))
            continue
        item, sub = read
        event = _codex_event(item)
        if event is None or (sub and event.kind == "message"):
            continue
        events.append(replace(event, sub=True) if sub else event)
    return events


def _enabled_plugins_in(container: str, workdir: str | None = None) -> list[str]:
    return enabled_plugins(
        setup_step(container, PLUGIN_LIST_SCRIPT, "listing plugins", workdir)
    )


def disable_plugins_toml(enabled: Sequence[str]) -> str:
    """Config that disables every enabled plugin other than the Superpowers under test."""
    return "".join(
        f'\n[plugins."{plugin}"]\nenabled = false\n'
        for plugin in enabled
        if plugin != SUPERPOWERS_PLUGIN
    )


def _disable_plugins(container: str, enabled: Sequence[str]) -> None:
    disable = disable_plugins_toml(enabled)
    if disable:
        setup_step(
            container,
            f"printf '%s' {shlex.quote(disable)} >> {CODEX_HOME}/config.toml",
            "disabling other plugins",
        )


def check_enabled_plugins(enabled: Sequence[str], arm: Arm) -> None:
    """Raise SetupFailed unless the enabled plugins are exactly what the arm asks for.

    A Superpowers arm needs the Superpowers under test and no other Superpowers; a none arm
    needs no plugin at all.
    """
    if arm.has_superpowers:
        others = [
            p
            for p in enabled
            if p.startswith(SUPERPOWERS_PLUGIN_PREFIX) and p != SUPERPOWERS_PLUGIN
        ]
        ok = SUPERPOWERS_PLUGIN in enabled and not others
        expected = f"{SUPERPOWERS_PLUGIN} and no other Superpowers"
    else:
        ok = not enabled
        expected = "no plugins"
    if not ok:
        raise SetupFailed(
            f"arm {arm.name!r} expects {expected} enabled; enabled plugins: {list(enabled)}"
        )


def _provider_config(pair: Pair) -> list[str]:
    """The `-c` values that set the pair's reasoning effort and send every model call to the
    meter.
    """
    return [
        "-c",
        f'model_reasoning_effort="{pair.effort}"',
        "-c",
        'model_provider="metered"',
        "-c",
        METERED_PROVIDER,
    ]


def _error_message(error: object) -> str:
    return reason(error.get("message") if isinstance(error, dict) else None)


class CodexChannel:
    """A conversation with Codex's app server over JSON-RPC.

    The opening is said once the server is initialized and a thread is started. Each later
    message is a `turn/start`, which joins the running turn when one is running, so the user's
    words can be said at any time.
    """

    def __init__(self, pair: Pair) -> None:
        self._pair = pair
        self._opening = ""
        self._thread = ""
        self._last_id = 0
        # The method of each request this channel sent that is not yet answered, by id.
        self._unanswered: dict[int, str] = {}

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._last_id += 1
        self._unanswered[self._last_id] = method
        return {"id": self._last_id, "method": method, "params": params}

    def _turn_start(self, text: str) -> dict[str, Any]:
        return self._request(
            "turn/start", {"threadId": self._thread, "input": [{"type": "text", "text": text}]}
        )

    def argv(self) -> list[str]:
        return ["codex", "app-server", *_provider_config(self._pair)]

    def open(self, opening: str) -> list[dict[str, Any]]:
        self._opening = opening
        return [self._request("initialize", {"clientInfo": CLIENT_INFO})]

    def receive(self, line: dict[str, Any]) -> Step:
        if "id" in line:
            if "method" in line:
                error = {"code": METHOD_NOT_FOUND, "message": UNANSWERED_REQUEST}
                return Step(send=({"id": line["id"], "error": error},))
            return self._answer(line)
        params = line.get("params")
        if not isinstance(params, dict):
            return Step()
        # The server sends every thread's notifications; a sub-agent's are not the session's.
        thread = params.get("threadId")
        if isinstance(thread, str) and thread != self._thread:
            return Step()
        method = line.get("method")
        if method == "item/completed":
            item = params.get("item")
            asked = (
                isinstance(item, dict)
                and item.get("type") == "agentMessage"
                and item.get("delivery") == "async"
            )
            return Step(asks=True) if asked else Step()
        turn = params.get("turn")
        if method != "turn/completed" or not isinstance(turn, dict):
            return Step()
        # A turn that ends while a message is on its way: the message starts the next turn.
        if "turn/start" in self._unanswered.values():
            return Step()
        if turn.get("status") == "failed":
            return Step(failed=f"the turn failed: {_error_message(turn.get('error'))}")
        return Step(asks=True, turn_ended=True)

    def idle_end_during_reply(self, line: dict[str, Any]) -> bool:
        """Whether a main-thread `turn/completed` arrived while composing an async user reply."""
        return (
            "id" not in line
            and line.get("method") == "turn/completed"
            and self.receive(line).idle_pause
        )

    def _answer(self, line: dict[str, Any]) -> Step:
        """What the answer to one of this channel's requests means."""
        request_id = line["id"]
        if not isinstance(request_id, int) or request_id not in self._unanswered:
            return Step()
        method = self._unanswered.pop(request_id)
        if line.get("error") is not None:
            return Step(failed=f"Codex refused {method}: {_error_message(line['error'])}")
        result = line.get("result")
        if method == "initialize":
            thread_start = self._request(
                "thread/start",
                {
                    "cwd": WORKSPACE,
                    "model": self._pair.model,
                    "modelProvider": "metered",
                    "approvalPolicy": "never",
                    "sandbox": "danger-full-access",
                },
            )
            return Step(send=({"method": "initialized"}, thread_start))
        if method == "thread/start":
            thread = result.get("thread") if isinstance(result, dict) else None
            thread_id = thread.get("id") if isinstance(thread, dict) else None
            if not isinstance(thread_id, str) or not thread_id:
                return Step(failed="Codex gave no thread id")
            self._thread = thread_id
            return Step(send=(self._turn_start(self._opening),))
        return Step()

    def reply(self, text: str) -> list[dict[str, Any]]:
        return [self._turn_start(text)]

    def decline(self) -> list[dict[str, Any]]:
        # The agent's question tool returns to the model at once, so nothing waits for words.
        return []


class CodexHarness:
    name = "codex"
    provider = "openai"
    upstream = "https://api.openai.com"
    marks_subagents = True

    def image(self, pair: Pair) -> str:
        version = pair.cli_version
        if (
            not CLI_VERSION_PATTERN.fullmatch(version)
            or tuple(int(part) for part in version.split(".")) < MIN_CLI_VERSION
        ):
            minimum = ".".join(str(part) for part in MIN_CLI_VERSION)
            raise SetupFailed(
                f"Codex {version!r} is not supported: {minimum} is the first version whose "
                "session files record usage for each response"
            )
        return harness_image(self.name, version)

    def env(self, pair: Pair) -> dict[str, str]:
        return {"CODEX_HOME": CODEX_HOME, "CODEX_API_KEY": "placeholder"}

    def install_arm(self, container: str, arm: Arm) -> None:
        setup_step(container, CREATE_CODEX_HOME_SCRIPT, "creating CODEX_HOME")
        features_args = " ".join(
            shlex.quote(f"{k}={'true' if v else 'false'}")
            for k, v in arm_features_toml(arm).items()
        )
        setup_step(
            container,
            f"python3 -c {shlex.quote(_APPLY_FEATURES_PY)} {shlex.quote(f'{CODEX_HOME}/config.toml')} {features_args}",
            "writing Codex feature settings",
        )
        if arm.has_superpowers:
            setup_step(container, SNAPSHOT_SCRIPT, "snapshotting the Superpowers export")
            setup_step(container, INSTALL_SCRIPT, f"installing {SUPERPOWERS_PLUGIN}")
            setup_step(
                container,
                COMPARE_SKILL_SCRIPT,
                f"comparing the installed {CHECKED_SKILL} with the export",
            )
        _disable_plugins(container, _enabled_plugins_in(container))

    def check_arm(self, container: str, arm: Arm) -> None:
        # The check runs where the session runs, so it sees the workspace's own config too.
        check_enabled_plugins(_enabled_plugins_in(container, WORKSPACE), arm)
        if not arm.has_superpowers:
            leaked = setup_step(
                container,
                f"python3 -c {shlex.quote(_CHECK_NO_SKILLS_PY)} {shlex.quote(CODEX_HOME)}",
                "checking CODEX_HOME for stray skills",
                WORKSPACE,
            ).strip()
            if leaked:
                first = leaked.splitlines()[0]
                raise SetupFailed(
                    f"arm {arm.name!r} expects no skills under {CODEX_HOME_IN_RUN_FOLDER}; "
                    f"found {first}"
                )

    def start_argv(self, pair: Pair, arm: Arm, opening: str) -> list[str]:
        return [
            "codex",
            "exec",
            "--json",
            "--strict-config",
            "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox",
            "--dangerously-bypass-hook-trust",
            "-m",
            pair.model,
            *_provider_config(pair),
            opening,
        ]

    def channel(self, pair: Pair, arm: Arm, run_folder: Path | None = None) -> CodexChannel:
        return CodexChannel(pair)

    def native_usage(self, run_folder: Path) -> NativeUsage | None:
        sessions = run_folder / CODEX_HOME_IN_RUN_FOLDER / "sessions"
        usage = _usage_by_response(safe_native_files(sessions, "rollout-*.jsonl"))
        if not usage:
            return None
        return NativeUsage(tokens=sum(usage.values(), ZERO), spend_usd=None)

    def transcript_markdown(self, run_folder: Path) -> str:
        return codex_transcript(run_folder / HARNESS_STDOUT)

    def events(self, run_folder: Path) -> list[Event]:
        stream = run_folder / HARNESS_STDOUT
        if not stream.exists():
            return _exec_child_events(run_folder)
        events = codex_events(stream)
        if not any(isinstance(entry.get("method"), str) for entry in json_lines(stream)):
            events.extend(_exec_child_events(run_folder))
        return events


def _is_child_meta(payload: object) -> bool:
    if not isinstance(payload, Mapping):
        return False
    if payload.get("parent_thread_id"):
        return True
    src = payload.get("source")
    return (isinstance(src, str) and "subagent" in src) or (
        isinstance(src, Mapping) and "subagent" in src
    )


def _exec_child_events(run_folder: Path) -> list[Event]:
    """Tool events extracted from `codex exec` child `rollout-*.jsonl` session logs."""
    sessions = run_folder / CODEX_HOME_IN_RUN_FOLDER / "sessions"
    events: list[Event] = []
    for path in safe_native_files(sessions, "rollout-*.jsonl"):
        is_child, saw_activity, child_events = False, False, list[Event]()
        for entry in json_lines(path):
            etype, payload = entry.get("type"), entry.get("payload")
            if etype == "session_meta" and _is_child_meta(payload):
                is_child = True
            elif etype == "token_usage_record":
                saw_activity = True
            elif etype == "event_msg" and isinstance(payload, dict):
                ptype = payload.get("type")
                if ptype == "task_complete":
                    saw_activity = True
                elif ptype == "item_completed" and isinstance(raw_item := payload.get("item"), dict):
                    if (item := _normalize_item(raw_item)) and (ev := _codex_event(item)) and ev.kind != "message":
                        child_events.append(replace(ev, sub=True))
        if is_child and (child_events or saw_activity):
            events.extend(child_events or [Event("tool", "sub-agent", "completed", sub=True)])
    return events

"""The Claude Code CLI harness.

Claude Code keeps its config in `CLAUDE_CONFIG_DIR`, which is inside the run folder so it is
kept with the run. A Superpowers arm is given to the CLI as a settings file that declares the
read-only export at `/opt/superpowers` as a directory marketplace and enables the plugin from
it; a none arm gets empty settings. Claude Code reaches the provider through the meter with a
placeholder key, and its stream-json output on standard output is both its transcript and its
own usage report.
"""

import json
import shlex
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
    setup_step,
    transcript,
    user_words,
)
from testbench.usage import TokenCounts

CLAUDE_CONFIG_DIR = f"{NATIVE_FOLDER}/claude"
SETTINGS = f"{NATIVE_FOLDER}/claude-settings.json"
INIT_DEBUG_LOG = f"{NATIVE_FOLDER}/claude-init-debug.log"
INIT_DEBUG_LOG_IN_RUN_FOLDER = Path("native/claude-init-debug.log")
SETUP_LOG = f"{NATIVE_FOLDER}/claude-setup.log"
MARKETPLACE = "superpowers-dev"
SUPERPOWERS_PLUGIN = f"superpowers@{MARKETPLACE}"
LOADED_MARK = "Read hooks.json for plugin superpowers (enabled=true)"
# Any line naming the plugin. A bare "superpowers" would also match a workspace path such as
# docs/superpowers/plans/x.md, which says nothing about the plugin.
PLUGIN_MARK = "plugin superpowers"
MODEL_TOKEN_KEYS = {
    "inputTokens",
    "cacheReadInputTokens",
    "cacheCreationInputTokens",
    "outputTokens",
}
# The tool whose prompt is a menu of questions for the user.
QUESTION_TOOL = "AskUserQuestion"
NOT_AVAILABLE = "The user is not available to answer."
# The inputs that say what a tool call was asked to do, in the order they are looked for.
TOOL_TEXT_KEYS = ("file_path", "notebook_path", "command", "skill", "pattern", "description")

# A debug log left by an earlier check would hide what this one loaded, so it goes first.
INIT_SCRIPT = (
    f"rm -f {INIT_DEBUG_LOG} && claude --init-only --settings {SETTINGS} "
    f"--debug-file {INIT_DEBUG_LOG} >> {SETUP_LOG} 2>&1"
)
READ_INIT_DEBUG_LOG_SCRIPT = f"cat {INIT_DEBUG_LOG}"


def arm_settings(arm: Arm) -> dict[str, object]:
    """The Claude Code settings that give the CLI exactly the arm's Superpowers, or none."""
    if not arm.has_superpowers:
        return {}
    return {
        "extraKnownMarketplaces": {
            MARKETPLACE: {"source": {"source": "directory", "path": SUPERPOWERS_EXPORT}}
        },
        "enabledPlugins": {SUPERPOWERS_PLUGIN: True},
    }


def superpowers_loaded(debug_log: str) -> bool:
    """Whether an init debug log shows the Superpowers plugin loaded and enabled."""
    return any(LOADED_MARK in line for line in debug_log.splitlines())


def _lines_naming_the_plugin(debug_log: str) -> list[str]:
    return [line for line in debug_log.splitlines() if PLUGIN_MARK in line.lower()]


def check_init_debug_log(debug_log: str, arm: Arm) -> None:
    """Raise SetupFailed unless the init debug log shows what the arm asks for.

    A Superpowers arm needs the plugin loaded and enabled; a none arm needs no line that
    names the plugin at all.
    """
    if arm.has_superpowers:
        if not superpowers_loaded(debug_log):
            raise SetupFailed(
                f"arm {arm.name!r} expects Superpowers loaded, but no line of "
                f"{INIT_DEBUG_LOG_IN_RUN_FOLDER} contains {LOADED_MARK!r}"
            )
        return
    naming = _lines_naming_the_plugin(debug_log)
    if naming:
        raise SetupFailed(
            f"arm {arm.name!r} expects no Superpowers, but {INIT_DEBUG_LOG_IN_RUN_FOLDER} "
            f"names the plugin: {naming[0]}"
        )


def claude_usage(stream_path: Path) -> NativeUsage | None:
    """Claude Code's own totals, from the last `result` event of a stream.

    Tokens are summed over every model the session used; spend is the cost it reports. With
    no `result` event, or per-model usage that cannot be read in full, the usage is unknown:
    a partial sum would look like a smaller, confident number.
    """
    result = None
    for event in json_lines(stream_path):
        if event.get("type") == "result":
            result = event
    if result is None or not isinstance(result.get("modelUsage"), dict):
        return None
    models = list(result["modelUsage"].values())
    if not models or not all(isinstance(m, dict) and m.keys() >= MODEL_TOKEN_KEYS for m in models):
        return None
    tokens = TokenCounts(
        uncached_input=sum(int(m["inputTokens"]) for m in models),
        cache_read=sum(int(m["cacheReadInputTokens"]) for m in models),
        cache_write=sum(int(m["cacheCreationInputTokens"]) for m in models),
        output=sum(int(m["outputTokens"]) for m in models),
    )
    spend = result.get("total_cost_usd")
    return NativeUsage(tokens=tokens, spend_usd=float(spend) if spend is not None else None)


def _menu_text(block: dict[str, Any]) -> str | None:
    """A question menu's words, as a person reads them: each question, with each of its
    options' labels under it as `- <label>`, and a blank line between questions. None for any
    other block, and for a menu with no question to read."""
    if block.get("type") != "tool_use" or block.get("name") != QUESTION_TOOL:
        return None
    menu = block.get("input")
    questions = menu.get("questions") if isinstance(menu, dict) else None
    if not isinstance(questions, list):
        return None
    texts = []
    for question in questions:
        if not isinstance(question, dict) or not isinstance(question.get("question"), str):
            continue
        options = question.get("options")
        labels = [
            f"- {option['label']}"
            for option in (options if isinstance(options, list) else [])
            if isinstance(option, dict) and isinstance(option.get("label"), str)
        ]
        texts.append("\n".join([question["question"], *labels]))
    return "\n\n".join(texts) if texts else None


def claude_transcript(stream_path: Path) -> str:
    """A Markdown transcript of the agent's text messages and question menus in a stream-json
    stream, with the user's words in place."""
    paragraphs = []
    for event in json_lines(stream_path):
        words = user_words(event)
        if words is not None:
            paragraphs.append(USER_IN_TRANSCRIPT + words)
        elif event.get("type") == "assistant" and isinstance(event.get("message"), dict):
            for block in event["message"].get("content") or []:
                if not isinstance(block, dict):
                    continue
                menu = _menu_text(block)
                if menu is not None:
                    paragraphs.append(menu)
                elif block.get("type") == "text":
                    paragraphs.append(block["text"])
    return transcript(paragraphs)


def _tool_text(tool_input: object) -> str:
    """One line saying what a tool was asked to do: its first named input that is a string,
    a search's pattern with where it searched, or else the whole input as compact JSON.
    """
    if isinstance(tool_input, dict):
        for key in TOOL_TEXT_KEYS:
            value = tool_input.get(key)
            if isinstance(value, str):
                path = tool_input.get("path")
                if key == "pattern" and isinstance(path, str):
                    return f"{value} in {path}"
                return value
    return json.dumps(tool_input, separators=(",", ":"))


def claude_events(stream_path: Path) -> list[Event]:
    """What the agent did and said, in order, from the `assistant` events of a stream, with
    what the user said, from the user lines, in place.

    A question menu is a message: its questions and their options, as the user reads them.
    An event with a `parent_tool_use_id` is a sub-agent's: its tool calls are kept, marked as
    a sub-agent's, and its words, a menu's included, are passed over, as they go to the main
    agent, not the user.
    """
    entries = list(json_lines(stream_path))
    failed_ids: set[str] = set()
    for entry in entries:
        msg = entry.get("message")
        msg_content = msg.get("content") if isinstance(msg, dict) else None
        if entry.get("type") == "user" and isinstance(msg_content, list):
            for block in msg_content:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "tool_result"
                    and block.get("is_error") is True
                    and isinstance(tid := block.get("tool_use_id"), str)
                ):
                    failed_ids.add(tid)
    events = []
    for entry in entries:
        words = user_words(entry)
        if words is not None:
            events.append(Event("user", "", words))
            continue
        message = entry.get("message")
        if entry.get("type") != "assistant" or not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        sub = entry.get("parent_tool_use_id") is not None
        for block in content:
            if not isinstance(block, dict):
                continue
            name, text = block.get("name"), block.get("text")
            menu = _menu_text(block)
            if menu is not None:
                events += [] if sub else [Event("message", "", menu.strip())]
            elif block.get("type") == "tool_use" and isinstance(name, str):
                tid = block.get("id")
                ok = not (isinstance(tid, str) and tid in failed_ids)
                events.append(Event("tool", name, _tool_text(block.get("input")), sub=sub, ok=ok))
            elif block.get("type") == "text" and not sub and isinstance(text, str) and text.strip():
                events.append(Event("message", "", text.strip()))
    return events


def _session_flags(pair: Pair) -> list[str]:
    """The flags every session takes after its opening words: stream-json output, the pair's
    model and effort, the arm's settings, and no prompts for tools that need no user.
    """
    return [
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        pair.model,
        "--effort",
        pair.effort,
        "--settings",
        SETTINGS,
        "--permission-mode",
        "bypassPermissions",
    ]


def _user_message(text: str) -> dict[str, Any]:
    content = [{"type": "text", "text": text}]
    return {"type": "user", "message": {"role": "user", "content": content}}


def _prompt_answer(request_id: object, response: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "control_response",
        "response": {"subtype": "success", "request_id": request_id, "response": response},
    }


def _answers(menu: dict[str, Any], text: str) -> dict[str, str]:
    """Every question in a question menu, mapped to the same words."""
    questions = menu.get("questions")
    if not isinstance(questions, list):
        return {}
    return {
        question["question"]: text
        for question in questions
        if isinstance(question, dict) and isinstance(question.get("question"), str)
    }


class ClaudeChannel:
    """A Claude Code session that reads user messages on standard input and sends the prompts
    of tools that need the user to this program.

    A question menu waits for the user's words; every other tool's prompt is allowed at once.
    """

    def __init__(self, pair: Pair) -> None:
        self._pair = pair
        # The waiting question menu's request id and input.
        self._menu: tuple[object, dict[str, Any]] | None = None

    def argv(self) -> list[str]:
        return [
            "claude",
            "-p",
            "--input-format",
            "stream-json",
            *_session_flags(self._pair),
            "--permission-prompt-tool",
            "stdio",
        ]

    def open(self, opening: str) -> list[dict[str, Any]]:
        return [_user_message(opening)]

    def receive(self, line: dict[str, Any]) -> Step:
        kind = line.get("type")
        if kind == "result":
            if line.get("is_error") is True:
                return Step(failed=f"the turn ended in an error: {reason(line.get('result'))}")
            return Step(asks=True, turn_ended=True)
        if kind != "control_request":
            return Step()
        request = line.get("request")
        request_id = line.get("request_id")
        # A request that cannot be read is one this program cannot serve.
        if not isinstance(request, dict) or request.get("subtype") != "can_use_tool":
            error = {"subtype": "error", "request_id": request_id, "error": UNANSWERED_REQUEST}
            return Step(send=({"type": "control_response", "response": error},))
        tool_input = request.get("input")
        if request.get("tool_name") == QUESTION_TOOL and isinstance(tool_input, dict):
            self._menu = (request_id, tool_input)
            # The menu's tool call waits for the answer, so the agent is idle until it comes.
            return Step(asks=True, idle=True)
        allow = {"behavior": "allow", "updatedInput": tool_input}
        return Step(send=(_prompt_answer(request_id, allow),))

    def reply(self, text: str) -> list[dict[str, Any]]:
        if self._menu is None:
            return [_user_message(text)]
        request_id, menu = self._menu
        self._menu = None
        allow = {"behavior": "allow", "updatedInput": {**menu, "answers": _answers(menu, text)}}
        return [_prompt_answer(request_id, allow)]

    def decline(self) -> list[dict[str, Any]]:
        if self._menu is None:
            return []
        request_id = self._menu[0]
        self._menu = None
        return [_prompt_answer(request_id, {"behavior": "deny", "message": NOT_AVAILABLE})]


class ClaudeCodeHarness:
    name = "claude-code"
    provider = "anthropic"
    upstream = "https://api.anthropic.com"
    marks_subagents = False

    def image(self, pair: Pair) -> str:
        return harness_image(self.name, pair.cli_version)

    def env(self, pair: Pair) -> dict[str, str]:
        return {
            "CLAUDE_CONFIG_DIR": CLAUDE_CONFIG_DIR,
            "ANTHROPIC_BASE_URL": METER_URL,
            "ANTHROPIC_API_KEY": "placeholder",
            "IS_SANDBOX": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
        }

    def install_arm(self, container: str, arm: Arm) -> None:
        settings = json.dumps(arm_settings(arm))
        setup_step(
            container,
            f"printf '%s' {shlex.quote(settings)} > {SETTINGS} 2>> {SETUP_LOG}",
            "writing the Claude Code settings",
        )

    def check_arm(self, container: str, arm: Arm) -> None:
        # The check runs where the session runs, so it reads the workspace's project settings.
        setup_step(container, INIT_SCRIPT, "starting Claude Code with --init-only", WORKSPACE)
        debug_log = setup_step(
            container, READ_INIT_DEBUG_LOG_SCRIPT, "reading the init debug log"
        )
        check_init_debug_log(debug_log, arm)

    def start_argv(self, pair: Pair, arm: Arm, opening: str) -> list[str]:
        return ["claude", "-p", opening, *_session_flags(pair)]

    def channel(
        self, pair: Pair, arm: Arm, run_folder: Path | None = None
    ) -> ClaudeChannel:
        return ClaudeChannel(pair)

    def native_usage(self, run_folder: Path) -> NativeUsage | None:
        stream = run_folder / HARNESS_STDOUT
        if not stream.exists():
            return None
        return claude_usage(stream)

    def transcript_markdown(self, run_folder: Path) -> str:
        return claude_transcript(run_folder / HARNESS_STDOUT)

    def events(self, run_folder: Path) -> list[Event]:
        stream = run_folder / HARNESS_STDOUT
        if not stream.exists():
            return []
        return claude_events(stream)

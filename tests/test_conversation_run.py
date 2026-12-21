"""Whole runs of a conversation scenario: a real CLI container, the meter, and a stand-in
provider (`fake_provider.py`) answering from a script, so no real model is called. A user who
answers from a sheet calls a scripted Messages server in the test process instead
(`MessagesServer`)."""

import json
import os
import shutil
import subprocess
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from conftest import (
    NONE_ARM,
    PRICES,
    PRICES_ID,
    REPO_ROOT,
    SHEET_TOML,
    SUPERPOWERS_REPO,
    V7_0_2,
    message,
)
from fake_provider import AUX_FLASH_MODELS
from test_run_stub import ip_address, wait_until_listening
from test_user import answer_json, look_json

from testbench.batch import Pair, PlannedRun
from testbench.docker import METER_IMAGE, remove, run_detached
from testbench.handin import FIRST_HANDIN_TAR
from testbench.harness import get_harness
from testbench.harness.common import json_lines
from testbench.run import RunContext, run_one
from testbench.scenario import load_scenario
from testbench.usage import Price, load_prices
from testbench.user import READER_SCHEMA, USER_MODEL, project_files, read_user_log

BRAINSTORM = REPO_ROOT / "scenarios/brainstorm-react-todo"
OPENING = (BRAINSTORM / "opening.md").read_text()
FAKE_PORT = 9999
PAIRS = {
    "claude-code": Pair("claude-code", "2.1.321", "claude-opus-5-5", "high"),
    "codex": Pair("codex", "0.166.0", "gpt-6.1-sol", "high"),
    "agy": Pair("agy", "1.5.13", "gemini-4-neon-high", "high"),
    "kimi": Pair("kimi", "2.4.1", "kimi-for-coding", "high"),
    "pi": Pair("pi", "1.5.2", "z-ai/glm-5.3", "high", provider="openrouter"),
}
_, REPO_PRICES = load_prices(REPO_ROOT / "prices.toml")
USER_KEY = "not-a-real-key"
USER_PRICE = Price(4.0, 0.20, 5.0, 20.0)

WRITE_APP = {"tool": {"name": "Write", "input": {
    "file_path": "/work/src/App.jsx", "content": "export default function App() {}\n"}}}
# Codex writes files from its `exec` tool, a script that runs a command.
WRITE_APP_CODEX = {"tool": {"name": "exec", "input": (
    'await tools.exec_command({cmd: "mkdir -p src && touch src/App.jsx"});')}}
WRITE_DESIGN = {"tool": {"name": "Write", "input": {
    "file_path": "/work/docs/superpowers/specs/design.md", "content": "# Design\n"}}}
ASK_MENU = {"tool": {"name": "AskUserQuestion", "input": {"questions": [{
    "question": "What is it for?", "header": "Purpose", "multiSelect": False,
    "options": [{"label": "Learning", "description": "Keep it small"},
                {"label": "Daily use", "description": "Save todos"}]}]}}}
ASK_ASYNC = {"tool": {"name": "request_user_input_async", "namespace": "functions",
                      "input": {"questions": [{"title": "What is it for?"}]}}}
SLEEP_8S = {"tool": {"name": "sleep", "namespace": "clock", "input": {"duration_ms": 8000}}}
SLEEP_60S = {"tool": {"name": "Bash", "input": {"command": "sh -c 'sleep 60'"}}}
SPAWN = {"tool": {"name": "spawn_agent", "namespace": "collaboration", "input": {
    "task_name": "helper", "message": "Say hello.", "fork_turns": "none"}}}


def user_lines(folder: Path) -> list[str]:
    """The text of each user line the run saved in harness.stdout, in order."""
    return [line["text"] for line in json_lines(folder / "harness.stdout")
            if line.get("type") == "testbench.user"]


def last_user_text(request: dict[str, Any]) -> str:
    """The text of the last text block in the last user message of an Anthropic request."""
    message = [m for m in request["body"]["messages"] if m["role"] == "user"][-1]
    content = message["content"]
    if isinstance(content, str):
        return content
    return [block["text"] for block in content if block.get("type") == "text"][-1]


def said_to_codex(request: dict[str, Any]) -> list[str]:
    """The text of each user message in the input of a Codex model call, in order."""
    return [part["text"] for item in request["body"]["input"] if item.get("role") == "user"
            for part in item.get("content") or [] if isinstance(part.get("text"), str)]


def session_thread(stream: list[dict[str, Any]]) -> str:
    """The Codex session's own thread: the one in the first answer that holds a thread."""
    return next(line["result"]["thread"]["id"] for line in stream
                if isinstance(line.get("result"), dict) and "thread" in line["result"])


def said_by(stream: list[dict[str, Any]], thread: str, words: str) -> int:
    """The index of the completed Codex agent message in `thread` holding these words."""
    return next(index for index, line in enumerate(stream)
                if line.get("method") == "item/completed"
                and line["params"].get("threadId") == thread
                and line["params"]["item"].get("text") == words)


def session_clients() -> list[str]:
    """The command lines of this test process's children that are a session's `docker exec`."""
    found = subprocess.run(["pgrep", "-P", str(os.getpid())], capture_output=True, text=True)
    commands = []
    for pid in found.stdout.split():
        command = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True,
                                 text=True).stdout.strip()
        if "docker exec -i" in command:
            commands.append(command)
    return commands


def said_to_agent(harness: str, request: dict[str, Any]) -> list[str]:
    """The user's words in a model call, trimmed."""
    if harness == "claude-code":
        said = [last_user_text(request)]
    elif harness == "codex":
        said = said_to_codex(request)
    elif harness == "agy":
        said = [
            part["text"]
            for c in request["body"].get("contents", [])
            if isinstance(c, dict) and c.get("role", "user") == "user"
            for part in (c.get("parts") or [])
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
    else:
        said = []
        for m in request["body"].get("messages", []):
            if not isinstance(m, dict) or m.get("role") != "user":
                continue
            content = m.get("content")
            if isinstance(content, str):
                said.append(content)
            elif isinstance(content, list):
                said.extend(
                    b["text"] for b in content if isinstance(b, dict) and isinstance(b.get("text"), str)
                )
    return [words.strip() for words in said]


def _gemini_model(path: str) -> str:
    route = path.split("?", 1)[0]
    if "/models/" in route:
        return route.split("/models/", 1)[1].split(":", 1)[0]
    return ""


def _is_model_request(r: dict[str, Any]) -> bool:
    if r.get("method") != "POST":
        return False
    path = r["path"].split("?", 1)[0]
    return (
        path in ("/v1/messages", "/v1/responses")
        or path.endswith("/chat/completions")
        or ":generateContent" in path
        or ":streamGenerateContent" in path
    )


def provider_requests(fake: str, exclude_aux: bool = False) -> list[dict[str, Any]]:
    """The model calls the fake provider received, in order."""
    log = subprocess.run(["docker", "exec", fake, "cat", "/tmp/requests.jsonl"],
                         capture_output=True, text=True).stdout
    requests = [json.loads(line) for line in log.splitlines() if line.strip()]
    matched = [r for r in requests if _is_model_request(r)]
    if not exclude_aux:
        return matched
    return [
        r for r in matched
        if (r["body"].get("model") or _gemini_model(r["path"])) not in AUX_FLASH_MODELS
    ]


@pytest.fixture
def conversation(tmp_path):
    """Run one conversation scenario and return its record, its run folder and the model
    calls the fake provider received.
    """
    fakes: list[str] = []

    def run(harness: str, *, replies: list[str] | None = None, sheet: str | None = None,
            user_upstream: str | None = None, fake: list[Any] | None = None,
            fake_sub: list[Any] | None = None, arm=NONE_ARM,
            stop_outside: list[str] | None = None, time_limit: int = 120,
            with_checks: bool = False):
        scenario_folder = tmp_path / "scenarios/conversation"
        shutil.copytree(BRAINSTORM / "fixture", scenario_folder / "fixture")
        shutil.copy(BRAINSTORM / "opening.md", scenario_folder / "opening.md")
        toml = f"time_limit_seconds = {time_limit}\n"
        if stop_outside is not None:
            toml += f"stop_when_files_change_outside = {json.dumps(stop_outside)}\n"
        if with_checks:
            (scenario_folder / "checks").mkdir(parents=True, exist_ok=True)
            toml += (
                '[checks]\nimage = "python:3.11-slim-bookworm"\n'
                'command = ["python3", "-c", "print(\'{\\"passed\\": 1, \\"total\\": 1}\')"]\n'
            )
        (scenario_folder / "scenario.toml").write_text(toml)
        user_toml = sheet if sheet is not None else f"replies = {json.dumps(replies)}\n"
        (scenario_folder / "user.toml").write_text(user_toml)

        name = f"tb-test-{uuid4().hex[:8]}-fake"
        fakes.append(name)
        run_detached(METER_IMAGE, name=name, mounts=[(REPO_ROOT / "tests", "/tests", "ro")],
                     env={"FAKE_REPLIES": json.dumps(fake or []),
                          "FAKE_SUBAGENT_REPLIES": json.dumps(fake_sub or []),
                          "FAKE_MAIN_MODEL": PAIRS[harness].model},
                     command=["python", "/tests/fake_provider.py"])
        wait_until_listening(name, FAKE_PORT)
        planned = PlannedRun(batch="conversation", scenario=load_scenario(scenario_folder),
                             arm=arm, pair=PAIRS[harness], repeat=1)
        ctx = RunContext(
            runs_root=tmp_path / "runs",
            keys={
                "ANTHROPIC_API_KEY": USER_KEY,
                "OPENAI_API_KEY": "not-a-real-key",
                "GEMINI_API_KEY": "not-a-real-key",
                "KIMI_MODEL_API_KEY": "not-a-real-key",
                "OPENROUTER_API_KEY": "not-a-real-key",
                "CODEX_API_KEY": "not-a-real-key",
            },
            prices_id=PRICES_ID,
            prices={**PRICES, **REPO_PRICES, USER_MODEL: USER_PRICE},
            superpowers_repo=SUPERPOWERS_REPO,
            cache_root=tmp_path / "cache",
            upstream_override=f"http://{ip_address(name)}:{FAKE_PORT}",
            user_upstream_override=user_upstream,
        )
        record = run_one(planned, ctx)
        assert session_clients() == []
        return record, planned.folder(ctx.runs_root), provider_requests(name, exclude_aux=(harness == "agy"))

    try:
        yield run
    finally:
        for name in fakes:
            remove(name)


@pytest.mark.docker
def test_claude_code_hears_the_script_in_order(conversation, v7_export):
    # the v7.0.2 arm; the fake answers with text every time
    record, folder, requests = conversation("claude-code", replies=["one", "two"], arm=V7_0_2)
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 3)
    assert user_lines(folder) == [OPENING, "one", "two"]
    assert [last_user_text(r).strip() for r in requests] == [OPENING.strip(), "one", "two"]
    # the plugin's start text is given once, not again on a later turn
    assert json.dumps(requests[-1]["body"]).count("You have superpowers") == 1


@pytest.mark.docker
def test_claude_code_question_menu_is_answered_from_the_script(conversation):
    record, folder, requests = conversation("claude-code", replies=["one"],
                                            fake=[ASK_MENU, "Thanks."])
    # "one" is not one of the menu's options, so the CLI words it as the user's own answer
    assert 'The user answered: \\"What is it for?\\"=\\"one\\"' in json.dumps(requests[1]["body"])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 2)


@pytest.mark.docker
def test_claude_code_question_menu_is_refused_when_the_script_has_run_out(conversation):
    record, _, requests = conversation("claude-code", replies=[], fake=[ASK_MENU, "Thanks."])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 1)
    assert "The user is not available to answer." in json.dumps(requests[1]["body"])


@pytest.mark.docker
def test_codex_hears_the_script_in_order(conversation):
    record, folder, requests = conversation("codex", replies=["one", "two"])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 3)
    assert user_lines(folder) == [OPENING, "one", "two"]
    # the model heard each reply, in order
    assert "one" in said_to_codex(requests[1])
    heard = said_to_codex(requests[2])
    assert "one" in heard and "two" in heard and heard.index("one") < heard.index("two")


@pytest.mark.docker
def test_a_codex_sub_agents_turn_end_is_not_answered(conversation):
    record, folder, requests = conversation("codex", replies=["one"],
                                            fake=[SPAWN, SLEEP_8S, "Main done."],
                                            fake_sub=["Sub done."])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 2)
    stream = list(json_lines(folder / "harness.stdout"))
    thread = session_thread(stream)
    assert [line for line in stream if line.get("method") == "turn/completed"
            and line["params"]["threadId"] != thread]
    reply = stream.index({"type": "testbench.user", "text": "one"})
    assert said_by(stream, thread, "Main done.") < reply
    assert [r for r in requests if "x-openai-subagent" in r["headers"]]


@pytest.mark.docker
def test_a_codex_sub_agents_turn_end_does_not_end_the_session(conversation):
    # No timing check: the sub-agent's end wakes the main agent's sleep.
    record, folder, _ = conversation("codex", replies=[], fake=[SPAWN, SLEEP_8S, "Main done."],
                                     fake_sub=["Sub done."])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 1)
    stream = list(json_lines(folder / "harness.stdout"))
    said_by(stream, session_thread(stream), "Main done.")  # raises if the main agent never said it


@pytest.mark.docker
def test_codex_question_is_answered_while_the_turn_runs(conversation):
    record, folder, requests = conversation("codex", replies=["one"],
                                            fake=[ASK_ASYNC, SLEEP_8S, "Thanks."])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 2)
    # one turn: the reply joined it
    assert sum(1 for line in json_lines(folder / "harness.stdout")
               if line.get("method") == "turn/completed") == 1
    # the model's next call holds the reply right after the question tool's answer
    items = requests[-1]["body"]["input"]
    accepted = next(i for i, item in enumerate(items)
                    if item.get("output") == '{"accepted":true}')
    assert items[accepted + 1]["role"] == "user" and "one" in json.dumps(items[accepted + 1])


@pytest.mark.docker
def test_a_changed_project_file_stops_the_session(conversation):
    record, folder, _ = conversation("claude-code", replies=["one"], fake=[WRITE_APP, "Done."],
                                     stop_outside=["docs/superpowers"])
    assert (record.status, record.ended, record.turns) == ("completed", "stopping_point", 1)
    assert "stopped when project files changed" in record.detail
    assert user_lines(folder) == [OPENING]


@pytest.mark.docker
def test_a_committed_file_stops_the_session_while_the_agent_still_works(conversation):
    commit_then_sleep = {"tool": {"name": "Bash", "input": {"command": (
        "mkdir -p src && echo x > src/App.jsx && git add -A && git commit -qm app "
        "&& sh -c 'sleep 40'")}}}
    record, _, _ = conversation("claude-code", replies=["one"], fake=[commit_then_sleep, "Done."],
                                stop_outside=["docs/superpowers"])
    assert (record.status, record.ended, record.turns) == ("completed", "stopping_point", 1)
    assert record.harness_seconds < 30


@pytest.mark.docker
def test_a_design_document_does_not_stop_the_session(conversation):
    record, _, _ = conversation("claude-code", replies=["one"],
                                fake=[WRITE_DESIGN, "Does that look right?", "Thanks."],
                                stop_outside=["docs/superpowers"])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 2)


@pytest.mark.docker
@pytest.mark.parametrize(("harness", "words"), [
    ("claude-code", "the turn ended in an error: API Error: 400"), ("codex", "the turn failed:")])
def test_a_turn_the_provider_rejects_is_a_harness_error(conversation, harness, words):
    record, _, _ = conversation(harness, replies=["one"], fake=[{"error": 400}] * 20)
    assert (record.status, record.ended, record.turns) == ("harness_error", "harness_exit", 1)
    assert words in record.detail and "fake error" in record.detail


@pytest.mark.docker
def test_the_time_limit_covers_the_whole_conversation(conversation):
    record, _, _ = conversation("claude-code", replies=["one"], fake=[SLEEP_60S], time_limit=15)
    assert (record.status, record.ended, record.turns) == ("timed_out", "time_limit", 1)
    assert record.harness_seconds < 25


ASK_FOR_YES = "Thanks. Does this look right to build?"


def sheet_answers(question: str) -> list[str | tuple[int, object]]:
    """What the user's model answers when the agent asks `question`, then asks for a yes
    (`ASK_FOR_YES`), then says "Done.": a reading and a reply for each of the first two, and a
    reading of the finish."""
    return [answer_json(asked=[("why", question)]), "It's just for me.",
            answer_json(approval="Does this look right to build?"), "Yes, go ahead.",
            answer_json(finished="Done.")]


@pytest.fixture
def sheet_conversation(conversation, messages_server):
    """Run a conversation whose user answers from `SHEET_TOML` (three replies at most): call it
    with the harness, the user's model's answers (each a text, or a (status, body) sent as it
    is), the fake
    provider's script and, if wanted, the seconds the user's model takes a call and `looks`,
    whether the user looks at the project. It returns what `conversation` returns, with the
    user's model's requests."""

    def run(harness: str, answers: Sequence[str | tuple[int, object]], fake: list[Any],
            seconds: float = 0.0, looks: bool = False, with_checks: bool = False):
        for entry in answers:
            status, body = entry if isinstance(entry, tuple) else (200, message(text=entry))
            messages_server.answer(status, body)
        messages_server.seconds = seconds
        sheet = SHEET_TOML.replace("max_replies = 2", "max_replies = 3")
        if looks:
            sheet = "looks_at_files = true\n" + sheet
        record, folder, requests = conversation(harness, sheet=sheet,
                                                user_upstream=messages_server.url, fake=fake,
                                                with_checks=with_checks)
        return record, folder, requests, messages_server.requests

    return run


def stream_kinds(folder: Path) -> list[str]:
    """For each saved line that is a user line or a Codex turn's end, which it is, in order."""
    kinds = {"testbench.user": "user"}
    methods = {"turn/completed": "turn end"}
    return [kinds.get(line.get("type")) or methods[line["method"]]
            for line in json_lines(folder / "harness.stdout")
            if line.get("type") in kinds or line.get("method") in methods]


@pytest.mark.docker
def test_a_codex_question_asked_mid_turn_is_answered_from_a_sheet_after_the_turn_ends(
        sheet_conversation):
    # The user's model is slow, so the turn ends while the user is still answering.
    record, folder, _, _ = sheet_conversation(
        "codex", sheet_answers("What is it for?"),
        fake=[ASK_ASYNC, "Waiting for your answer.", ASK_FOR_YES, "Done."], seconds=1.0)
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 3)
    log = read_user_log(folder)
    assert [line["kind"] for line in log] == ["lines", "yes", "finished"]
    # Three turns ended, so the reply started a turn of its own. Lines are saved as the loop
    # reads them, so the first turn's end, written while the user answered, follows the reply.
    assert stream_kinds(folder) == ["user", "user", "turn end", "turn end", "user", "turn end"]
    # the user then heard the first turn's last message and the next turn's, nothing from
    # before the question
    assert log[1]["heard"] == f"Waiting for your answer.\n\n{ASK_FOR_YES}"


@pytest.mark.docker
def test_a_codex_question_asked_mid_turn_is_answered_from_a_sheet_while_the_turn_runs(
        sheet_conversation):
    record, folder, _, _ = sheet_conversation(
        "codex", sheet_answers("What is it for?"), fake=[ASK_ASYNC, SLEEP_8S, ASK_FOR_YES, "Done."])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 3)
    log = read_user_log(folder)
    assert [line["kind"] for line in log] == ["lines", "yes", "finished"]
    # the reply joined the running turn
    assert stream_kinds(folder) == ["user", "user", "turn end", "user", "turn end"]
    assert log[1]["heard"] == ASK_FOR_YES


@pytest.mark.docker
def test_a_claude_code_question_menu_is_answered_from_a_sheet(sheet_conversation):
    record, folder, requests, _ = sheet_conversation(
        "claude-code", sheet_answers("What is it for?"), fake=[ASK_MENU, ASK_FOR_YES, "Done."])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 3)
    log = read_user_log(folder)
    assert [line["kind"] for line in log] == ["lines", "yes", "finished"]
    assert log[0]["heard"] == "What is it for?\n- Learning\n- Daily use"
    assert ('The user answered: \\"What is it for?\\"=\\"It\'s just for me.\\"'
            in json.dumps(requests[1]["body"]))


@pytest.mark.docker
def test_a_user_whose_model_fails_mid_conversation_ends_the_run(sheet_conversation):
    refused = (400, {"type": "error",
                     "error": {"type": "invalid_request_error", "message": "bad"}})
    record, folder, _, _ = sheet_conversation(
        "claude-code", [*sheet_answers("What is this for?")[:2], refused],
        fake=["What is this for?", ASK_FOR_YES, "Done."])
    assert (record.status, record.ended, record.turns) == ("infra_error", "broke", 2)
    assert record.detail == ("the stand-in user could not reply: the reader's call failed: "
                             "the provider answered 400 (invalid_request_error: bad)")
    assert [line["kind"] for line in read_user_log(folder)] == ["lines"]
    assert user_lines(folder) == [OPENING, "It's just for me."]
    # both turns' lines are in the stream, each ending in its result
    assert sum(1 for line in json_lines(folder / "harness.stdout")
               if line.get("type") == "result") == 2
    assert [path.name for path in folder.rglob("*")
            if path.is_file() and USER_KEY.encode() in path.read_bytes()] == []


@pytest.mark.docker
@pytest.mark.parametrize("harness", ["claude-code", "codex"])
def test_a_user_answers_from_a_sheet(sheet_conversation, harness):
    record, folder, requests, calls = sheet_conversation(
        harness, sheet_answers("What is this for?"), fake=["What is this for?", ASK_FOR_YES, "Done."])
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 3)
    assert [line["kind"] for line in read_user_log(folder)] == ["lines", "yes", "finished"]
    said = [OPENING, "It's just for me.", "Yes, go ahead."]
    assert user_lines(folder) == said
    events = get_harness(harness).events(folder)
    assert [e.text for e in events if e.kind == "user"] == said
    # the agent's provider was sent the user's replies, each on the turn after it was asked
    assert "It's just for me." in said_to_agent(harness, requests[1])
    assert "Yes, go ahead." in said_to_agent(harness, requests[2])
    assert len(calls) == 5
    assert all(c.path == "/v1/messages" and c.headers["x-api-key"] == USER_KEY
               for c in calls)
    for reader in (calls[0], calls[2], calls[4]):
        assert reader.body["output_config"]["format"]["schema"] == READER_SCHEMA
    for writer in (calls[1], calls[3]):
        assert "format" not in writer.body["output_config"]
        content = writer.body["messages"][0]["content"]
        assert not [words for words in ("My phone.", "Keep it small.", "Plain.")
                    if words in content]
    # the writer was shown only the parts of each message that its reply answers
    first, second = (c.body["messages"][0]["content"] for c in (calls[1], calls[3]))
    assert "<message>\nWhat is this for?\n</message>" in first
    assert "Does this look right to build?" in second and "Thanks." not in second
    assert read_user_log(folder)[0]["shown"] == "What is this for?"


@pytest.mark.docker
@pytest.mark.parametrize("harness", ["claude-code", "codex"])
def test_a_user_who_looks_sends_a_finished_project_back(sheet_conversation, harness):
    write = WRITE_APP if harness == "claude-code" else WRITE_APP_CODEX
    answers = [answer_json(finished="Done."), look_json(("size", ["src/App.jsx"])),
               "Please keep it small.", answer_json(finished="Done.")]
    record, folder, requests, calls = sheet_conversation(
        harness, answers, fake=[write, "Done.", "Done."], looks=True)
    # the reply was said, and the agent was given a further turn
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 2)
    assert user_lines(folder) == [OPENING, "Please keep it small."]
    assert "Please keep it small." in said_to_agent(harness, requests[-1])
    assert len(calls) == 4
    first, second = read_user_log(folder)
    assert (first["kind"], first["corrected"]) == ("lines", ["size"])
    assert first["look"]["files"] == project_files(folder / "workspace")
    assert "src/App.jsx" in first["look"]["files"]
    assert first["look"]["against"] == {"size": ["src/App.jsx"]}
    # the second finish came with the project's names unchanged, so the user did not look
    assert (second["kind"], second["look"]) == ("finished", None)


def _write_app_call(harness: str, content: str) -> dict[str, Any]:
    if harness == "agy":
        return {"tool": {"name": "write_file", "input": {
            "Path": "/work/src/App.jsx", "Content": content, "Overwrite": True}}}
    if harness == "kimi":
        return {"tool": {"name": "Write", "input": {
            "path": "/work/src/App.jsx", "content": content}}}
    return {"tool": {"name": "write", "input": {
        "path": "/work/src/App.jsx", "content": content}}}


@pytest.mark.docker
@pytest.mark.parametrize("harness", ["agy", "kimi", "pi"])
def test_new_harnesses_complete_two_turn_sheet_conversation_and_capture_first_handin(
    sheet_conversation, harness
):
    v1 = "export const V = 1;\n"
    v2 = "export const V = 2;\n"
    question = "What is this for — personal or team use?"
    answers = [
        answer_json(asked=[("why", question)]),
        "It's just for me.",
        answer_json(finished="Done building v2."),
    ]
    record, folder, requests, _ = sheet_conversation(
        harness,
        answers,
        fake=[_write_app_call(harness, v1), question, _write_app_call(harness, v2), "Done building v2."],
        with_checks=True,
    )
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 2), record.detail
    assert record.first_handin_turn == 1
    assert (folder / "workspace/src/App.jsx").read_text() == v2
    with tarfile.open(folder / FIRST_HANDIN_TAR) as tf:
        member = next(m for m in tf.getmembers() if m.name.lstrip("./") == "src/App.jsx")
        f = tf.extractfile(member)
        assert f is not None and f.read().decode() == v1
    expected_user = [OPENING, "It's just for me."]
    assert user_lines(folder) == expected_user
    assert [e.text for e in get_harness(harness).events(folder) if e.kind == "user"] == expected_user
    assert read_user_log(folder)[0]["heard"] == question
    assert any("It's just for me." in " ".join(said_to_agent(harness, r)) for r in requests[1:])
    assert record.native_tokens is not None
    if harness in ("kimi", "pi"):
        assert record.meter_minus_native_tokens == 0


@pytest.mark.docker
@pytest.mark.parametrize("harness", ["agy", "kimi", "pi"])
@pytest.mark.parametrize("error_turn", [1, 2])
def test_new_harnesses_turn1_and_turn2_http_400_are_harness_errors(
    conversation, harness, error_turn
):
    fake = [*([{"error": 400}] * 20)] if error_turn == 1 else ["First question?", *([{"error": 400}] * 20)]
    record, _, _ = conversation(harness, replies=["Second turn."], fake=fake)
    assert (record.status, record.ended, record.turns) == ("harness_error", "harness_exit", error_turn)
    assert "fake error" in record.detail


@pytest.mark.docker
def test_pi_recovers_from_transient_http_500_retry(conversation):
    record, _, _ = conversation(
        "pi",
        replies=["Thanks."],
        fake=[{"error": 500}, "Recovered okay.", "Turn two done."],
    )
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 2), record.detail


@pytest.mark.docker
def test_kimi_question_menu_is_answered_from_a_sheet(sheet_conversation):
    ask_kimi = {"tool": {"name": "AskUserQuestion", "input": {"questions": [{
        "question": "What is it for?", "header": "Purpose", "multi_select": False,
        "options": [{"label": "Learning", "description": "Keep it small"},
                    {"label": "Daily use", "description": "Save todos"}]}]}}}
    record, folder, requests, _ = sheet_conversation(
        "kimi", sheet_answers("What is it for?"), fake=[ask_kimi, "Okay, tell me.", ASK_FOR_YES, "Done."]
    )
    assert (record.status, record.ended, record.turns) == ("completed", "user_done", 3), record.detail
    log = read_user_log(folder)
    assert [line["kind"] for line in log] == ["lines", "yes", "finished"]
    assert log[0]["heard"] == "What is it for?\n- Learning\n- Daily use"
    assert log[1]["heard"] == f"Okay, tell me.\n\n{ASK_FOR_YES}"
    assert any("It's just for me." in " ".join(said_to_agent("kimi", r)) for r in requests[1:])

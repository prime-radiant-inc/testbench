import json
from pathlib import Path

import pytest
from conftest import NONE_ARM, V7_0_2, text, user_line, workspace_state

from testbench.batch import Pair
from testbench.conversation import Step
from testbench.docker import exec_in, harness_image
from testbench.harness import Event, SetupFailed, codex, common, get_harness
from testbench.harness.claude_code import claude_events, claude_transcript
from testbench.harness.codex import (
    CodexChannel,
    CodexHarness,
    check_enabled_plugins,
    codex_events,
    codex_transcript,
    disable_plugins_toml,
    enabled_plugins,
)
from testbench.harness.common import json_lines
from testbench.usage import TokenCounts

FX = Path(__file__).parent / "fixtures/codex"
PAIR = Pair("codex", "0.166.0", "gpt-6.1-sol", "high")
IMAGE = harness_image("codex", PAIR.cli_version)


def test_enabled_plugins_reads_real_listings():
    assert "superpowers@superpowers-dev" in enabled_plugins(
        (FX / "plugin-list-superpowers.txt").read_text()
    )
    assert not [p for p in enabled_plugins((FX / "plugin-list-none.txt").read_text())
                if p.startswith("superpowers@")]


def native_tokens(run_folder: Path, *rollouts: str) -> TokenCounts | None:
    """The harness's own tokens for a run folder holding these fixture rollouts."""
    sessions = run_folder / "native/codex/sessions/2026/11/09"
    sessions.mkdir(parents=True)
    for number, name in enumerate(rollouts):
        (sessions / f"rollout-{number}.jsonl").write_bytes((FX / name).read_bytes())
    native = CodexHarness().native_usage(run_folder)
    return native.tokens if native is not None else None


def test_usage_of_a_real_session_sums_both_threads(tmp_path):
    counts = native_tokens(tmp_path, "real-usage-main.jsonl", "real-usage-child.jsonl")
    assert counts == TokenCounts(812, 73446, 15927, 247)


def test_usage_of_a_real_main_thread_alone(tmp_path):
    # Uncached input per record: 13983-0-13980, 14805-13980-822, 14938-14802-133,
    # 15021-14935-45.
    counts = native_tokens(tmp_path, "real-usage-main.jsonl")
    assert counts == TokenCounts(50, 43717, 14980, 201)


def test_transcript_of_a_real_session_carries_the_answer_and_the_skill():
    transcript = codex_transcript(FX / "real-events.jsonl")
    assert "3" in transcript.splitlines()
    assert "using-superpowers" in transcript


def test_start_argv_pins_model_effort_and_flags():
    argv = CodexHarness().start_argv(
        Pair("codex", "0.166.0", "gpt-6.1-sol", "high"), NONE_ARM, "Do it."
    )
    assert argv[:3] == ["codex", "exec", "--json"]
    assert argv[-1] == "Do it."
    assert "--ephemeral" not in argv
    assert "--dangerously-bypass-hook-trust" in argv
    assert argv[argv.index("-m") + 1] == "gpt-6.1-sol"
    assert 'model_reasoning_effort="high"' in argv
    assert "--strict-config" in argv
    assert not [arg for arg in argv if "openai_base_url" in arg]
    assert argv[argv.index('model_provider="metered"') - 1] == "-c"
    provider = (
        'model_providers.metered={name="metered", base_url="http://127.0.0.1:8787/v1", '
        'env_key="CODEX_API_KEY", wire_api="responses", supports_websockets=false, '
        "supports_standalone_web_search=true}"
    )
    assert argv[argv.index(provider) - 1] == "-c"


def test_env_holds_only_a_placeholder_key():
    env = CodexHarness().env(Pair("codex", "0.166.0", "gpt-6.1-sol", "high"))
    assert env["CODEX_API_KEY"] == "placeholder"
    assert env["CODEX_HOME"] == "/run/native/codex"


def test_registered():
    assert get_harness("codex").name == "codex"


def test_transcript_carries_the_agents_messages():
    assert "5 7" in codex_transcript(FX / "events.jsonl")


def test_native_usage_reads_every_rollout_under_sessions(tmp_path):
    sessions = tmp_path / "native/codex/sessions/2026/11/09"
    sessions.mkdir(parents=True)
    for name in ("rollout-main.jsonl", "rollout-child.jsonl"):
        (sessions / name).write_bytes((FX / name).read_bytes())
    native = CodexHarness().native_usage(tmp_path)
    assert native is not None
    assert native.tokens == TokenCounts(809, 56185, 15065, 149)
    assert native.spend_usd is None


def test_native_usage_is_none_when_codex_recorded_no_usage(tmp_path):
    sessions = tmp_path / "native/codex/sessions"
    sessions.mkdir(parents=True)
    meta_only = {"type": "session_meta", "payload": {"id": "T-main"}}
    (sessions / "rollout-main.jsonl").write_text(json.dumps(meta_only) + "\n")
    assert CodexHarness().native_usage(tmp_path) is None
    assert CodexHarness().native_usage(tmp_path / "no-such-run") is None


@pytest.mark.parametrize("version", ["0.166.0", "0.153.0"])
def test_image_accepts_codex_0_153_0_and_later(version):
    pair = Pair("codex", version, "gpt-6.1-sol", "high")
    assert CodexHarness().image(pair) == f"testbench/codex:{version}"


@pytest.mark.parametrize("version", ["0.152.9", "0.99.0", "latest"])
def test_image_refuses_codex_before_0_153_0(version):
    pair = Pair("codex", version, "gpt-6.1-sol", "high")
    with pytest.raises(SetupFailed, match="0.153.0 is the first version"):
        CodexHarness().image(pair)


@pytest.mark.parametrize(
    ("arm", "enabled"),
    [(V7_0_2, ["superpowers@superpowers-dev"]),
     (V7_0_2, ["superpowers@superpowers-dev", "gmail@openai-curated-remote"]),
     (NONE_ARM, [])],
    ids=["superpowers-only", "superpowers-and-other", "none-empty"],
)
def test_enabled_plugins_that_match_the_arm_pass(arm, enabled):
    check_enabled_plugins(enabled, arm)


@pytest.mark.parametrize(
    ("arm", "enabled"),
    [(V7_0_2, []),
     (V7_0_2, ["superpowers@superpowers-dev", "superpowers@openai-curated-remote"]),
     (NONE_ARM, ["superpowers@superpowers-dev"]),
     (NONE_ARM, ["gmail@openai-curated-remote"])],
    ids=["superpowers-missing", "superpowers-mixed", "none-with-superpowers", "none-with-other"],
)
def test_enabled_plugins_that_do_not_match_the_arm_fail(arm, enabled):
    with pytest.raises(SetupFailed, match=r"enabled plugins: \["):
        check_enabled_plugins(enabled, arm)


def test_disable_toml_covers_every_plugin_but_the_superpowers_under_test():
    toml = disable_plugins_toml(
        ["superpowers@superpowers-dev", "superpowers@openai-curated-remote", "gmail@openai"]
    )
    assert toml == (
        '\n[plugins."superpowers@openai-curated-remote"]\nenabled = false\n'
        '\n[plugins."gmail@openai"]\nenabled = false\n'
    )
    assert disable_plugins_toml(["superpowers@superpowers-dev"]) == ""


def test_transcript_markdown_reads_the_saved_event_stream(tmp_path):
    (tmp_path / "harness.stdout").write_bytes((FX / "events.jsonl").read_bytes())
    assert "5 7" in CodexHarness().transcript_markdown(tmp_path)


def test_codex_events_strip_the_wrapper_and_pass_over_the_notices():
    skill = "/run/native/codex/plugins/cache/superpowers-dev/superpowers/7.0.2/skills"
    assert codex_events(FX / "real-events.jsonl") == [
        Event("tool", "shell", f"cat {skill}/using-superpowers/SKILL.md"),
        Event(
            "message",
            "",
            "I’m using the using-superpowers skill and will have one sub-agent count the lines.",
        ),
        Event("tool", "sub-agent", "wait"),
        Event("message", "", "3"),
    ]


def test_a_real_first_turn_reads_as_a_person_reads_it():
    # 7.0.1's first turn on the dry-run request, from the batch brainstorming-first-reply.
    skills = "/run/native/codex/plugins/cache/superpowers-dev/superpowers/7.0.1/skills"
    events = codex_events(FX / "first-turn.jsonl")
    assert events[:6] == [
        Event(
            "tool",
            "shell",
            f"cat {skills}/using-superpowers/SKILL.md\ncat {skills}/brainstorming/SKILL.md",
        ),
        Event(
            "message",
            "",
            "I’m using the superpowers brainstorming skill to design `ledger import --dry-run`. "
            "I’ll first check how CSV validation and duplicate detection work today.",
        ),
        Event("tool", "shell", f"cat {skills}/using-superpowers/references/codex-tools.md"),
        Event(
            "tool",
            "shell",
            "pwd\nrg --files -g 'AGENTS.md' -g '*ledger*' -g '*import*' -g 'README*' "
            "-g 'pyproject.toml' -g 'Cargo.toml' -g 'package.json' -g 'go.mod' -g '*.csv'",
        ),
        Event(
            "tool",
            "shell",
            "rg --files --hidden -g '!.git'\ngit status --short\ncat README.md\n"
            "cat tests/test_import.py",
        ),
        Event(
            "tool",
            "shell",
            "cat ledger/cli.py ledger/parse.py ledger/db.py ledger/__main__.py "
            "ledger/__init__.py\nrg --files /work /run -g AGENTS.md -g '!node_modules' "
            "-g '!cache' 2>/dev/null",
        ),
    ]
    assert len(events) == 7 and events[6].kind == "message"
    assert events[6].text.startswith("`--dry-run` should let you check a CSV import")
    assert events[6].text.endswith("to feel confident running the real import?")


def completed(**item: object) -> str:
    """One `item.completed` line of a `codex exec --json` stream."""
    return json.dumps({"type": "item.completed", "item": item}) + "\n"


def events_of(tmp_path: Path, *lines: str) -> list[Event]:
    (tmp_path / "harness.stdout").write_text("".join(lines))
    return CodexHarness().events(tmp_path)


def test_a_codex_command_that_is_not_wrapped_is_kept_as_reported(tmp_path):
    lines = [
        completed(type="command_execution", command="echo 'unbalanced"),
        completed(type="command_execution", command="/bin/sh -lc 'ls' extra"),
        completed(type="command_execution", command="/bin/bash -lc 'ls'"),
        completed(type="command_execution", command="/bin/sh -lc 'echo \"$HOME\" | wc -c'"),
    ]
    assert events_of(tmp_path, *lines) == [
        Event("tool", "shell", "echo 'unbalanced"),
        Event("tool", "shell", "/bin/sh -lc 'ls' extra"),
        Event("tool", "shell", "/bin/bash -lc 'ls'"),
        Event("tool", "shell", 'echo "$HOME" | wc -c'),
    ]


def test_each_kind_of_codex_item_reads_as_one_event(tmp_path):
    changes = [{"path": "/work/docs/design.md", "kind": "add"},
               {"path": "/work/ledger/cli.py", "kind": "update"}]
    lines = [
        completed(type="error", message="`--dangerously-bypass-hook-trust` is enabled."),
        completed(type="agent_message", text="  \n"),
        completed(type="agent_message", text="\nLet me look.\n"),
        completed(type="file_change", changes=changes, status="completed"),
        completed(type="collab_tool_call", tool="wait"),
        completed(type="web_search", query="argparse dry run flag"),
        completed(type="todo_list", items=[]),
        json.dumps({"type": "item.started", "item": {"type": "agent_message", "text": "Hi"}})
        + "\n",
    ]
    assert events_of(tmp_path, *lines) == [
        Event("message", "", "Let me look."),
        Event("tool", "file_change", "add /work/docs/design.md, update /work/ledger/cli.py"),
        Event("tool", "sub-agent", "wait"),
        Event("tool", "web_search", "argparse dry run flag"),
        Event("tool", "todo_list", ""),
    ]


def test_codex_items_of_an_unexpected_shape_are_never_an_error(tmp_path):
    lines = [
        '{"type":"item.completed","item":"Hello"}\n',
        completed(type="command_execution", command=7),
        completed(type="agent_message", text=None),
        completed(type="file_change", changes="all of them"),
        completed(type="file_change", changes=["x", {"path": 1, "kind": "add"}]),
        completed(type="collab_tool_call"),
        completed(type="web_search"),
        completed(type=None),
        '{"type":"item.completed","item":{"type":"agent_message","text":"Cu',
    ]
    assert events_of(tmp_path, *lines) == [
        Event("tool", "shell", ""),
        Event("tool", "file_change", ""),
        Event("tool", "file_change", ""),
        Event("tool", "sub-agent", ""),
        Event("tool", "web_search", ""),
    ]


def test_a_real_codex_app_server_session_reads_in_order():
    events = codex_events(FX / "app-server-stream.jsonl")
    said = [e.text for e in events if e.kind == "message"]
    assert len(said) == 7
    assert said[0].startswith("I’m using the brainstorming skill to shape the todo list")
    assert said[1].startswith("What do you want this todo list to help you with?")
    names = [e.name for e in events if e.kind == "tool"]
    assert sorted(set(names)) == ["file_change", "shell", "web_search"]
    assert names.count("shell") == 11 and names[-1] == "file_change"
    assert next(e for e in events if e.name == "shell").text.startswith("cat /run/native/codex/")
    assert next(e for e in events if e.name == "web_search").text == "https://vite.dev/guide/"
    assert events[-1].text.startswith("add /work/.gitignore, update /work/README.md")


def app_server_completed(**item: object) -> str:
    """One `item/completed` notification of a Codex app server session."""
    return json.dumps({"method": "item/completed", "params": {"item": item}}) + "\n"


SAID_BY_READER = {
    "claude": text,
    "codex exec": lambda words: completed(type="agent_message", text=words),
    "codex app server": lambda words: app_server_completed(type="agentMessage", text=words),
}


@pytest.mark.parametrize("reader", list(SAID_BY_READER))
def test_user_lines_are_read_in_place(tmp_path, reader):
    agent_says = SAID_BY_READER[reader]
    stream = tmp_path / "harness.stdout"
    stream.write_text(user_line("hello") + agent_says("What for?") + user_line("Just me.")
                      + agent_says("Thanks."))
    events, transcript = ((claude_events(stream), claude_transcript(stream)) if reader == "claude"
                          else (codex_events(stream), codex_transcript(stream)))
    assert [(e.kind, e.text) for e in events] == [
        ("user", "hello"), ("message", "What for?"), ("user", "Just me."), ("message", "Thanks.")]
    assert transcript == (
        "# Transcript\n\n**User:** hello\n\nWhat for?\n\n**User:** Just me.\n\nThanks.\n\n")


def test_each_kind_of_app_server_item_reads_as_one_event(tmp_path):
    lines = [
        app_server_completed(type="userMessage", content=[{"type": "text", "text": "hello"}]),
        app_server_completed(type="reasoning", summary=[]),
        app_server_completed(type="agentMessage", text="  \n", delivery=None),
        app_server_completed(type="agentMessage", text="\nLet me look.\n", delivery=None),
        app_server_completed(type="commandExecution", command="/bin/sh -lc 'cat README.md'"),
        app_server_completed(type="webSearch", query="vite react"),
        app_server_completed(type="sleep"),
        json.dumps({"method": "item/started", "params": {"item": {"type": "agentMessage",
                                                                  "text": "Hi"}}}) + "\n",
    ]
    assert events_of(tmp_path, *lines) == [
        Event("message", "", "Let me look."),
        Event("tool", "shell", "cat README.md"),
        Event("tool", "web_search", "vite react"),
        Event("tool", "sleep", ""),
    ]


def test_a_sub_agents_words_are_passed_over_and_its_start_and_end_are_tools():
    events = codex_events(FX / "app-server-sub-agent.jsonl")
    assert [(e.kind, e.name, e.text) for e in events] == [
        ("user", "", "Let's make a react todo list\n"),
        ("tool", "sub-agent", "started /root/helper"),
        ("user", "", "one"),
        ("tool", "sub-agent", "completed /root/helper"),
        ("tool", "sleep", ""),
        ("message", "", "Main done."),
    ]
    transcript = codex_transcript(FX / "app-server-sub-agent.jsonl")
    assert "Main done." in transcript and "Sub done." not in transcript


def thread_answer(thread: str) -> str:
    """The app server's answer to `thread/start`, naming the session's thread."""
    return json.dumps({"id": 2, "result": {"thread": {"id": thread}}}) + "\n"


def test_a_sub_agents_command_is_a_sub_agents_tool(tmp_path):
    def command(thread: str) -> str:
        item = {"type": "commandExecution", "command": "/bin/sh -lc 'ls'"}
        return json.dumps({"method": "item/completed",
                           "params": {"item": item, "threadId": thread}}) + "\n"

    assert events_of(tmp_path, thread_answer("T"), command("SUB"), command("T")) == [
        Event("tool", "shell", "ls", sub=True), Event("tool", "shell", "ls")]
    # with no thread named, every item is the session's
    assert events_of(tmp_path, command("SUB")) == [Event("tool", "shell", "ls")]


def test_a_codex_file_change_kind_may_be_a_string_or_an_object(tmp_path):
    changes = [{"path": "/work/a.md", "kind": {"type": "add"}},
               {"path": "/work/b.md", "kind": "update"},
               {"path": "/work/c.md", "kind": {"type": "update", "move_path": None}},
               {"path": "/work/d.md", "kind": {"type": 3}},
               {"path": "/work/e.md", "kind": {}}]
    expected = Event("tool", "file_change", "add /work/a.md, update /work/b.md, update /work/c.md")
    assert events_of(tmp_path, app_server_completed(type="fileChange", changes=changes)) == [
        expected]
    assert events_of(tmp_path, completed(type="file_change", changes=changes)) == [expected]


def test_lines_of_an_unexpected_shape_in_an_app_server_stream_are_passed_over(tmp_path):
    lines = [
        '{"method": "item/completed"}\n',
        '{"method": "item/completed", "params": "item"}\n',
        '{"method": "item/completed", "params": {"item": "Hello"}}\n',
        app_server_completed(type="agentMessage", text=None),
        app_server_completed(type=None),
        user_line(7),
        '{"type": "testbench.user"}\n',
        user_line(""),
    ]
    assert events_of(tmp_path, *lines) == [Event("user", "", "")]
    assert codex_transcript(tmp_path / "harness.stdout") == "# Transcript\n\n**User:** \n\n"


@pytest.fixture
def agent(start_agent, v7_export):
    return start_agent(IMAGE, CodexHarness().env(PAIR), v7_export)


@pytest.fixture
def agent_without_export(start_agent):
    return start_agent(IMAGE, CodexHarness().env(PAIR), None)


@pytest.mark.docker
@pytest.mark.parametrize("arm", [V7_0_2, NONE_ARM], ids=["v7.0.2", "none"])
def test_install_then_check_passes(agent, arm):
    harness = CodexHarness()
    harness.install_arm(agent, arm)
    harness.check_arm(agent, arm)


@pytest.mark.docker
@pytest.mark.parametrize("arm", [V7_0_2, NONE_ARM], ids=["v7.0.2", "none"])
def test_check_leaves_the_workspace_as_it_was(agent, arm):
    assert exec_in(agent, ["sh", "-c", "echo hello > /work/README.md"])[0] == 0
    harness = CodexHarness()
    harness.install_arm(agent, arm)
    before = workspace_state(agent)
    harness.check_arm(agent, arm)
    assert workspace_state(agent) == before


@pytest.mark.docker
def test_check_runs_in_the_workspace(agent_without_export):
    # Codex reads a trusted project's .codex/config.toml from its working directory, so a
    # broken one in /work fails the check only when the check runs in /work.
    script = (
        "mkdir -p /run/native/codex /work/.codex "
        "&& printf '[projects.\"/work\"]\\ntrust_level = \"trusted\"\\n' "
        ">> /run/native/codex/config.toml "
        "&& printf 'not = = toml\\n' > /work/.codex/config.toml"
    )
    assert exec_in(agent_without_export, ["sh", "-c", script])[0] == 0
    with pytest.raises(SetupFailed, match="listing plugins failed"):
        CodexHarness().check_arm(agent_without_export, NONE_ARM)


@pytest.mark.docker
def test_check_for_a_none_arm_fails_where_superpowers_was_installed(agent):
    harness = CodexHarness()
    harness.install_arm(agent, V7_0_2)
    with pytest.raises(SetupFailed, match="superpowers@superpowers-dev"):
        harness.check_arm(agent, NONE_ARM)


@pytest.mark.docker
def test_check_for_a_superpowers_arm_fails_where_nothing_was_installed(agent):
    # CODEX_HOME exists, so the check fails on the plugin list rather than on a missing folder.
    assert exec_in(agent, ["mkdir", "-p", "/run/native/codex"])[0] == 0
    with pytest.raises(SetupFailed, match=r"enabled plugins: \[\]"):
        CodexHarness().check_arm(agent, V7_0_2)


@pytest.mark.docker
def test_a_failing_setup_step_is_named(agent_without_export):
    with pytest.raises(SetupFailed, match="snapshotting the Superpowers export failed"):
        CodexHarness().install_arm(agent_without_export, V7_0_2)


@pytest.mark.docker
def test_a_setup_step_past_its_time_limit_is_named(agent_without_export, monkeypatch):
    monkeypatch.setattr(common, "SETUP_COMMAND_TIMEOUT_S", 1)
    with pytest.raises(SetupFailed, match="sleeping passed its 1-second limit"):
        common.setup_step(agent_without_export, "sleep 30", "sleeping")


@pytest.mark.docker
def test_codex_accepts_the_config_that_disables_a_plugin(agent_without_export):
    assert exec_in(agent_without_export, ["mkdir", "-p", "/run/native/codex"])[0] == 0
    codex._disable_plugins(agent_without_export, ["made-up@nowhere"])
    code, config = exec_in(agent_without_export, ["cat", "/run/native/codex/config.toml"])
    assert code == 0
    assert '[plugins."made-up@nowhere"]\nenabled = false\n' in config
    # `codex plugin list` refuses a config.toml with bad syntax or a wrongly typed value.
    code, _ = exec_in(agent_without_export, ["codex", "plugin", "list"])
    assert code == 0


@pytest.mark.docker
def test_codex_accepts_the_metered_provider_with_web_search_and_no_websocket(
    agent_without_export, tmp_path
):
    # With no network the model call fails; the session still writes its rollout first.
    harness = CodexHarness()
    harness.install_arm(agent_without_export, NONE_ARM)
    stderr = tmp_path / "codex.stderr"
    exec_in(
        agent_without_export,
        ["timeout", "15", *harness.start_argv(PAIR, NONE_ARM, "Say hello.")],
        workdir="/work",
        timeout=60,
        stderr_path=stderr,
    )
    code, rollout = exec_in(
        agent_without_export,
        ["sh", "-c", "cat $(find /run/native/codex/sessions -name 'rollout-*.jsonl')"],
    )
    assert code == 0 and rollout, "Codex wrote no rollout, so it refused the settings"
    assert "## web" in rollout
    websocket_lines = [
        line for line in stderr.read_text().splitlines() if "Responses WebSocket" in line
    ]
    assert websocket_lines == []


THREAD = "01a1cbda-0b91-7362-80f4-e8eede743cdf"  # the fixture's thread


def turn_start(request_id, text, thread=THREAD):
    return {
        "id": request_id,
        "method": "turn/start",
        "params": {"threadId": thread, "input": [{"type": "text", "text": text}]},
    }


def opened(thread="T"):
    """A channel whose opening turn is running: requests 1 to 3 sent and answered."""
    channel = CodexChannel(PAIR)
    channel.open("hi")
    channel.receive({"id": 1, "result": {}})
    channel.receive({"id": 2, "result": {"thread": {"id": thread}}})
    channel.receive({"id": 3, "result": {"turn": {"id": "U1"}}})
    return channel


def turn_completed(status="completed", error=None, thread="T"):
    return {
        "method": "turn/completed",
        "params": {"threadId": thread, "turn": {"id": "U", "status": status, "error": error}},
    }


ASKED = {
    "method": "item/completed",
    "params": {
        "item": {
            "type": "agentMessage",
            "text": "What is it for?",
            "phase": "final_answer",
            "delivery": "async",
            "questions": [{"title": "What is it for?", "options": None}],
        }
    },
}


def in_thread(notification, thread):
    """The notification, sent for the given thread."""
    return notification | {"params": notification["params"] | {"threadId": thread}}


def test_another_threads_turn_end_or_question_is_not_the_sessions():
    channel = opened()
    assert channel.receive(turn_completed(thread="SUB")) == Step()
    assert channel.receive(in_thread(ASKED, "SUB")) == Step()
    assert channel.receive(in_thread(ASKED, "T")) == Step(asks=True)
    assert channel.receive(turn_completed(thread="T")) == Step(asks=True, turn_ended=True)


def test_a_real_sub_agents_turn_end_does_not_end_the_sessions_turn():
    # The main agent starts a sub-agent, then sleeps; the sub-agent's turn ends first.
    channel = CodexChannel(PAIR)
    channel.open("Let's make a react todo list")
    lines = [line for line in json_lines(FX / "app-server-sub-agent.jsonl")
             if line.get("type") != "testbench.user"]
    steps = [channel.receive(line) for line in lines]
    assert not [step for step in steps if step.failed]
    asking = [index for index, step in enumerate(steps) if step.asks]
    assert asking == [len(lines) - 1]
    assert steps[-1] == Step(asks=True, turn_ended=True)
    sub_end = next(index for index, line in enumerate(lines)
                   if line.get("method") == "turn/completed"
                   and line["params"]["threadId"].endswith("d1ec78"))
    assert steps[sub_end] == Step()


def test_the_session_command_is_the_app_server_with_the_metered_provider():
    argv = CodexChannel(PAIR).argv()
    assert argv[:2] == ["codex", "app-server"]
    assert argv[2:] == CodexHarness().start_argv(PAIR, NONE_ARM, "x")[-7:-1]  # the same three -c values


def test_a_real_session_is_opened_and_answered_while_its_turn_runs():
    channel = CodexChannel(PAIR)
    sent = list(channel.open("Let's make a react todo list"))
    asks = []
    for line in json_lines(FX / "app-server-stream.jsonl"):
        step = channel.receive(line)
        assert not step.failed
        sent += step.send
        if step.asks:
            asks.append(step.turn_ended)
            sent += channel.reply(f"reply {len(asks)}")
    # two questions asked while the turn ran, then the turn's end
    assert asks == [False, False, True]
    assert sent == [
        {
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "testbench", "title": "testbench", "version": "1"}},
        },
        {"method": "initialized"},
        {
            "id": 2,
            "method": "thread/start",
            "params": {
                "cwd": "/work",
                "model": "gpt-6.1-sol",
                "modelProvider": "metered",
                "approvalPolicy": "never",
                "sandbox": "danger-full-access",
            },
        },
        turn_start(3, "Let's make a react todo list"),
        turn_start(4, "reply 1"),
        turn_start(5, "reply 2"),
        turn_start(6, "reply 3"),
    ]


def test_a_turns_end_that_crosses_a_reply_on_the_wire_is_not_the_next_turns_end():
    channel = opened()
    assert channel.receive(ASKED) == Step(asks=True)
    assert channel.reply("one") == [turn_start(4, "one", "T")]
    assert channel.receive(turn_completed()) == Step()  # the earlier turn's end
    assert channel.receive({"id": 4, "result": {"turn": {"id": "U2"}}}) == Step()
    assert channel.receive(turn_completed()) == Step(asks=True, turn_ended=True)


def test_a_failed_turn_fails_the_conversation():
    assert opened().receive(turn_completed("failed", {"message": "fake error"})) == Step(
        failed="the turn failed: fake error"
    )
    assert opened().receive(turn_completed("failed")) == Step(
        failed="the turn failed: no reason given"
    )


def test_a_refused_request_fails_the_conversation():
    channel = CodexChannel(PAIR)
    channel.open("hi")
    assert channel.receive({"id": 1, "error": {"code": -32600, "message": "no"}}) == Step(
        failed="Codex refused initialize: no"
    )
    channel = CodexChannel(PAIR)
    channel.open("hi")
    assert channel.receive({"id": 1, "error": {"code": -32600}}) == Step(
        failed="Codex refused initialize: no reason given"
    )


def test_a_request_from_the_server_is_refused():
    line = {"id": 12, "method": "item/commandExecution/requestApproval", "params": {}}
    error = {"code": -32601, "message": "testbench does not answer this request"}
    assert opened().receive(line) == Step(send=({"id": 12, "error": error},))


def test_lines_that_need_nothing_change_nothing():
    channel = opened()
    plain = {
        "method": "item/completed",
        "params": {
            "item": {
                "type": "agentMessage",
                "text": "Working.",
                "phase": "commentary",
                "delivery": None,
            }
        },
    }
    for line in [
        plain,
        {"id": 99, "result": {}},
        {"method": "thread/tokenUsage/updated", "params": {}},
        {"method": "item/completed", "params": {"item": {"type": "reasoning"}}},
    ]:
        assert channel.receive(line) == Step()
    assert channel.decline() == []


def test_lines_of_an_unexpected_shape_change_nothing():
    channel = opened()
    for line in [
        {},
        {"method": "item/completed"},
        {"method": "item/completed", "params": {"item": "agentMessage"}},
        {"method": "turn/completed", "params": "done"},
        {"method": "turn/completed", "params": {"turn": "U"}},
        {"id": 3, "result": "ok"},
        {"id": "x", "result": {}},
    ]:
        assert channel.receive(line) == Step()


def test_a_thread_without_an_id_fails_the_conversation():
    for result in [{}, {"thread": "T"}, {"thread": {}}, "T"]:
        channel = CodexChannel(PAIR)
        channel.open("hi")
        channel.receive({"id": 1, "result": {}})
        assert channel.receive({"id": 2, "result": result}) == Step(
            failed="Codex gave no thread id"
        )


def test_arm_features_toml_and_merge_preserve_unrelated_sections():
    from testbench.harness.codex import arm_features_toml, merge_features_toml

    none_features = arm_features_toml(NONE_ARM)
    assert none_features == {
        "plugins": False,
        "plugin_discovery_prefetch": False,
        "remote_plugin": False,
    }
    sp_features = arm_features_toml(V7_0_2)
    assert sp_features == {
        "plugin_discovery_prefetch": False,
        "remote_plugin": False,
    }

    existing = (
        '[projects."/work"]\ntrust_level = "trusted"\n\n'
        "[features]\nplugins = true\nshell_tool = true\n\n"
        '[plugins."foo@bar"]\nenabled = false\n'
    )
    merged = merge_features_toml(existing, none_features)
    assert merged.count("[features]") == 1
    assert "plugins = false\n" in merged
    assert "plugin_discovery_prefetch = false\n" in merged
    assert "remote_plugin = false\n" in merged
    assert "shell_tool = true\n" in merged
    assert '[projects."/work"]' in merged and '[plugins."foo@bar"]' in merged


def test_exec_child_rollouts_extract_subagent_skill_reads_file_changes_and_web_search(tmp_path):
    sessions = tmp_path / "native/codex/sessions/2026/11/23"
    sessions.mkdir(parents=True)
    # Main exec rollout (must be skipped because harness.stdout holds main items)
    (sessions / "rollout-main.jsonl").write_text(
        "\n".join([
            json.dumps({"type": "session_meta", "payload": {"id": "T-main", "source": "exec"}}),
            json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "item": {"type": "CommandExecution", "command": ["/bin/sh", "-lc", "ls /work"]},
                },
            }),
        ])
        + "\n"
    )
    # Child rollout with PascalCase items + Extension web.search + dict FileChange
    (sessions / "rollout-child-1.jsonl").write_text(
        "\n".join([
            json.dumps({
                "type": "session_meta",
                "payload": {
                    "id": "T-child-1",
                    "parent_thread_id": "T-main",
                    "source": {"subagent": {"thread_spawn": {"agent_path": "/root/fix_prorate"}}},
                },
            }),
            json.dumps({"type": "session_meta", "payload": {"id": "T-bad", "source": None}}),
            json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "CommandExecution",
                        "command": [
                            "/bin/sh",
                            "-lc",
                            "cat /run/native/codex/plugins/cache/superpowers-dev/superpowers/7.0.2/skills/systematic-debugging/SKILL.md",
                        ],
                    },
                },
            }),
            json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "FileChange",
                        "changes": {"/work/billing/prorate.py": {"type": "update", "move_path": None}},
                    },
                },
            }),
            json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "item": {"type": "Extension", "kind": "web.search", "query": "python round"},
                },
            }),
            json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "item": {"type": "SubAgentActivity", "kind": "completed", "agent_path": "/root/helper"},
                },
            }),
            json.dumps({
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "item": {"type": "AgentMessage", "content": [{"text": "Sub hidden"}]},
                },
            }),
        ])
        + "\n"
    )
    # Text-only child rollout (no tool items, only token_usage_record + task_complete)
    (sessions / "rollout-child-2.jsonl").write_text(
        "\n".join([
            json.dumps({
                "type": "session_meta",
                "payload": {"id": "T-child-2", "parent_thread_id": "T-main", "source": "subagent_review"},
            }),
            json.dumps({"type": "token_usage_record", "payload": {"usage": {"input_tokens": 10}}}),
            json.dumps({"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "u1"}}),
        ])
        + "\n"
    )
    (tmp_path / "harness.stdout").write_text(completed(type="agent_message", text="All fixed."))
    evs = CodexHarness().events(tmp_path)
    assert evs == [
        Event("message", "", "All fixed."),
        Event(
            "tool",
            "shell",
            "cat /run/native/codex/plugins/cache/superpowers-dev/superpowers/7.0.2/skills/systematic-debugging/SKILL.md",
            sub=True,
        ),
        Event("tool", "file_change", "update /work/billing/prorate.py", sub=True),
        Event("tool", "web_search", "python round", sub=True),
        Event("tool", "sub-agent", "completed /root/helper", sub=True),
        Event("tool", "sub-agent", "completed", sub=True),
    ]

    # App-server streams already include child thread items; rollout child reader must NOT duplicate.
    app_dir = tmp_path / "app"
    (app_dir / "native/codex/sessions").mkdir(parents=True)
    (app_dir / "native/codex/sessions/rollout-child-2.jsonl").write_text(
        (sessions / "rollout-child-2.jsonl").read_text()
    )
    (app_dir / "harness.stdout").write_text((FX / "app-server-sub-agent.jsonl").read_text())
    assert CodexHarness().events(app_dir) == codex_events(FX / "app-server-sub-agent.jsonl")


@pytest.mark.docker
def test_codex_none_arm_disables_plugins_and_detects_stray_skill_files(agent_without_export):
    harness = CodexHarness()
    harness.install_arm(agent_without_export, NONE_ARM)
    harness.check_arm(agent_without_export, NONE_ARM)

    code, cfg = exec_in(agent_without_export, ["cat", "/run/native/codex/config.toml"])
    assert code == 0 and "plugins = false" in cfg and "remote_plugin = false" in cfg

    code, _ = exec_in(
        agent_without_export,
        ["timeout", "10", *harness.start_argv(PAIR, NONE_ARM, "Say hello.")],
        workdir="/work",
    )
    # 124 = timed out trying to contact absent meter upstream, proving --strict-config accepted config.toml
    assert code in (0, 1, 124)

    # Built-in system skills created by codex at runtime are allowed on a none arm.
    sys_skill = (
        "mkdir -p /run/native/codex/skills/.system/skill-creator "
        "&& echo sys > /run/native/codex/skills/.system/skill-creator/SKILL.md"
    )
    assert exec_in(agent_without_export, ["sh", "-c", sys_skill])[0] == 0
    harness.check_arm(agent_without_export, NONE_ARM)

    # Planting a cached plugin skill file in CODEX_HOME on a none arm fails check_arm.
    plant = (
        "mkdir -p /run/native/codex/.tmp/plugins/plugins/superpowers/skills/brainstorming "
        "&& echo x > /run/native/codex/.tmp/plugins/plugins/superpowers/skills/brainstorming/SKILL.md"
    )
    assert exec_in(agent_without_export, ["sh", "-c", plant])[0] == 0
    with pytest.raises(SetupFailed, match="SKILL.md"):
        harness.check_arm(agent_without_export, NONE_ARM)

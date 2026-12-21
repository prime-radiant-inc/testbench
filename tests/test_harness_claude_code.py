import json
from pathlib import Path

import pytest
from conftest import NONE_ARM, V7_0_2, text, tool_use, workspace_state

from testbench.batch import Arm, Pair
from testbench.conversation import Step
from testbench.docker import exec_in, harness_image
from testbench.harness import Event, NativeUsage, SetupFailed, claude_code, common, get_harness
from testbench.harness.claude_code import (
    ClaudeChannel,
    ClaudeCodeHarness,
    arm_settings,
    check_init_debug_log,
    claude_events,
    claude_transcript,
    claude_usage,
    superpowers_loaded,
)
from testbench.harness.common import json_lines
from testbench.usage import TokenCounts

FX = Path(__file__).parent / "fixtures/claude"
PAIR = Pair("claude-code", "2.1.321", "claude-opus-5-5", "high")
IMAGE = harness_image("claude-code", PAIR.cli_version)
LOADED_LINE = (
    "2026-11-10T04:49:19.846Z [DEBUG] Read hooks.json for plugin superpowers (enabled=true): "
    "/opt/superpowers/hooks/hooks.json"
)
WORKSPACE_PATH_LINE = (
    "2026-11-10T04:49:10.811Z [DEBUG] Broken symlink or missing file encountered for "
    "settings.json at path: /work/docs/superpowers/plans/x.md"
)


def test_loaded_is_read_from_real_debug_logs():
    assert superpowers_loaded((FX / "init-debug-superpowers.log").read_text())
    assert "superpowers" not in (FX / "init-debug-none.log").read_text().lower()


def test_settings_enable_the_plugin_from_the_mounted_directory():
    s = arm_settings(Arm("v7.0.2", "22f0b463e7a5e579904dd6211a520321035526f7"))
    assert s["enabledPlugins"] == {"superpowers@superpowers-dev": True}
    assert s["extraKnownMarketplaces"]["superpowers-dev"]["source"]["path"] == "/opt/superpowers"
    assert arm_settings(Arm("none", None)) == {}


def test_usage_sums_every_model_and_takes_reported_cost():
    native = claude_usage(FX / "stream.jsonl")
    assert native == NativeUsage(TokenCounts(50, 617512, 63891, 11119), 0.50282425)


def test_no_result_event_means_no_native_usage(tmp_path):
    (tmp_path / "s.jsonl").write_text('{"type":"system","subtype":"init","plugins":[]}\n')
    assert claude_usage(tmp_path / "s.jsonl") is None


def test_usage_of_a_real_session_with_no_plugin_and_one_sub_agent():
    native = claude_usage(FX / "real-stream-none.jsonl")
    assert native == NativeUsage(TokenCounts(10, 59838, 8633, 486), 0.0648926)


def test_usage_of_a_real_session_with_superpowers():
    native = claude_usage(FX / "real-stream-superpowers.jsonl")
    assert native == NativeUsage(TokenCounts(10, 43332, 32125, 487), 0.1790714)


@pytest.mark.parametrize("name", ["real-stream-none.jsonl", "real-stream-superpowers.jsonl"])
def test_transcript_of_a_real_stream_carries_the_answer(name):
    transcript = claude_transcript(FX / name)
    assert transcript.startswith("# Transcript")
    assert "3" in transcript.splitlines()


def test_start_argv_never_uses_bare():
    argv = ClaudeCodeHarness().start_argv(
        Pair("claude-code", "2.1.321", "claude-opus-5-5", "high"), NONE_ARM, "Do it."
    )
    assert "--bare" not in argv and argv[:3] == ["claude", "-p", "Do it."]
    assert argv[argv.index("--effort") + 1] == "high"


def test_env_holds_only_a_placeholder_key():
    env = ClaudeCodeHarness().env(Pair("claude-code", "2.1.321", "claude-opus-5-5", "high"))
    assert env["ANTHROPIC_API_KEY"] == "placeholder"
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8787"


def test_transcript_carries_the_agents_messages():
    assert "Done." in claude_transcript(FX / "stream.jsonl")


def test_registered():
    assert get_harness("claude-code").name == "claude-code"


def test_env_keeps_config_in_the_run_folder_and_stops_the_updater():
    env = ClaudeCodeHarness().env(PAIR)
    assert env["CLAUDE_CONFIG_DIR"] == "/run/native/claude"
    assert env["DISABLE_AUTOUPDATER"] == "1"
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    assert env["IS_SANDBOX"] == "1"


def test_start_argv_pins_model_settings_and_permissions():
    argv = ClaudeCodeHarness().start_argv(PAIR, NONE_ARM, "Do it.")
    assert argv[argv.index("--model") + 1] == "claude-opus-5-5"
    assert argv[argv.index("--settings") + 1] == "/run/native/claude-settings.json"
    assert argv[argv.index("--permission-mode") + 1] == "bypassPermissions"
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--verbose" in argv


@pytest.mark.parametrize(
    ("debug_log", "arm"),
    [((FX / "init-debug-superpowers.log").read_text(), V7_0_2),
     ((FX / "init-debug-none.log").read_text(), NONE_ARM),
     (WORKSPACE_PATH_LINE + "\n", NONE_ARM)],
    ids=["superpowers-loaded", "none-clean", "none-with-a-workspace-path"],
)
def test_debug_logs_that_match_the_arm_pass(debug_log, arm):
    check_init_debug_log(debug_log, arm)


@pytest.mark.parametrize(
    ("debug_log", "arm", "message"),
    [((FX / "init-debug-none.log").read_text(), V7_0_2, "expects Superpowers loaded"),
     (WORKSPACE_PATH_LINE + "\n", V7_0_2, "expects Superpowers loaded"),
     ((FX / "init-debug-superpowers.log").read_text(), NONE_ARM, "expects no Superpowers"),
     (LOADED_LINE + "\n", NONE_ARM, "expects no Superpowers"),
     (LOADED_LINE.upper() + "\n", NONE_ARM, "expects no Superpowers")],
    ids=["superpowers-missing", "superpowers-only-a-path", "none-with-superpowers",
         "none-with-the-hooks-line", "none-with-the-hooks-line-in-capitals"],
)
def test_debug_logs_that_do_not_match_the_arm_fail(debug_log, arm, message):
    with pytest.raises(SetupFailed, match=message):
        check_init_debug_log(debug_log, arm)


def test_a_stream_cut_off_mid_line_still_reads(tmp_path):
    complete = (FX / "stream.jsonl").read_bytes().splitlines(keepends=True)[:2]
    # The stream ends in the middle of a line and of a multi-byte character ("…" is e2 80 a6).
    cut_off = b'{"type":"assistant","message":{"content":[{"type":"text","text":"Wait\xe2\x80'
    (tmp_path / "s.jsonl").write_bytes(b"".join(complete) + cut_off)
    assert claude_usage(tmp_path / "s.jsonl") is None
    assert "Done." in claude_transcript(tmp_path / "s.jsonl")


def test_events_of_an_unexpected_shape_are_passed_over(tmp_path):
    (tmp_path / "s.jsonl").write_text(
        '{"type":"assistant","message":"Hello"}\n'
        '{"type":"assistant","message":{"content":["Hello",{"type":"text","text":"Done."}]}}\n'
    )
    assert claude_transcript(tmp_path / "s.jsonl") == "# Transcript\n\nDone.\n\n"


def test_transcript_keeps_only_text_blocks(tmp_path):
    (tmp_path / "s.jsonl").write_text(
        '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"t1",'
        '"name":"Bash","input":{"command":"ls"}}]}}\n'
        '{"type":"assistant","message":{"role":"assistant"}}\n'
        '{"type":"assistant","message":{"content":[{"type":"text","text":"Done."}]}}\n'
    )
    assert claude_transcript(tmp_path / "s.jsonl") == "# Transcript\n\nDone.\n\n"


USAGE_N = (
    '"n":{"inputTokens":1,"outputTokens":2,"cacheReadInputTokens":3,'
    '"cacheCreationInputTokens":4}'
)


def test_usage_comes_from_the_last_result_event(tmp_path):
    (tmp_path / "s.jsonl").write_text(
        '{"type":"result","total_cost_usd":9.9,"modelUsage":{"n":{"inputTokens":9,'
        '"outputTokens":9,"cacheReadInputTokens":9,"cacheCreationInputTokens":9}}}\n'
        '{"type":"result","total_cost_usd":0.1,"modelUsage":{' + USAGE_N + '}}\n'
    )
    assert claude_usage(tmp_path / "s.jsonl") == NativeUsage(TokenCounts(1, 3, 4, 2), 0.1)


def test_a_result_without_a_cost_gives_tokens_with_unknown_spend(tmp_path):
    (tmp_path / "s.jsonl").write_text('{"type":"result","modelUsage":{' + USAGE_N + '}}\n')
    assert claude_usage(tmp_path / "s.jsonl") == NativeUsage(TokenCounts(1, 3, 4, 2), None)


@pytest.mark.parametrize(
    "unreadable_entry",
    ['"m":"n/a"', '"m":{"inputTokens":1,"outputTokens":2,"cacheReadInputTokens":3}'],
    ids=["not-an-object", "missing-a-token-class"],
)
def test_a_model_entry_that_cannot_be_read_means_no_native_usage(tmp_path, unreadable_entry):
    (tmp_path / "s.jsonl").write_text(
        '{"type":"result","total_cost_usd":0.1,"modelUsage":{'
        + unreadable_entry + "," + USAGE_N + "}}\n"
    )
    assert claude_usage(tmp_path / "s.jsonl") is None


def test_a_result_with_empty_per_model_usage_means_no_native_usage(tmp_path):
    (tmp_path / "s.jsonl").write_text('{"type":"result","total_cost_usd":0.1,"modelUsage":{}}\n')
    assert claude_usage(tmp_path / "s.jsonl") is None


def test_a_result_without_per_model_usage_means_no_native_usage(tmp_path):
    (tmp_path / "s.jsonl").write_text('{"type":"result","total_cost_usd":0.1}\n')
    assert claude_usage(tmp_path / "s.jsonl") is None


def test_native_usage_reads_the_saved_stream(tmp_path):
    (tmp_path / "harness.stdout").write_bytes((FX / "stream.jsonl").read_bytes())
    native = ClaudeCodeHarness().native_usage(tmp_path)
    assert native == NativeUsage(TokenCounts(50, 617512, 63891, 11119), 0.50282425)


def test_native_usage_is_none_without_a_stream(tmp_path):
    assert ClaudeCodeHarness().native_usage(tmp_path) is None


def test_transcript_markdown_reads_the_saved_stream(tmp_path):
    (tmp_path / "harness.stdout").write_bytes((FX / "stream.jsonl").read_bytes())
    assert "Done." in ClaudeCodeHarness().transcript_markdown(tmp_path)


def test_claude_events_keep_a_sub_agents_actions_and_drop_its_words():
    assert claude_events(FX / "real-stream-none.jsonl") == [
        Event("tool", "Agent", "Count lines in README.md"),
        Event("tool", "Bash", "wc -l /work/README.md; tail -c 1 /work/README.md | xxd", sub=True, ok=False),
        Event("tool", "Bash", "tail -c 1 /work/README.md | od -c", sub=True),
        Event("message", "", "3"),
    ]


def test_a_real_first_turn_reads_as_a_person_reads_it():
    # 7.0.2's first turn on the dry-run request, from the batch brainstorming-first-reply.
    events = claude_events(FX / "first-turn.jsonl")
    assert events[:4] == [
        Event("tool", "Skill", "superpowers:brainstorming"),
        Event("message", "", "Let me look at the project first."),
        Event("tool", "Bash", "git ls-files | head -100 && cat README* 2>/dev/null | head -60"),
        Event("tool", "Bash", 'for f in ledger/*.py tests/*.py; do echo "=== $f"; cat "$f"; done'),
    ]
    assert len(events) == 5 and events[4].kind == "message"
    assert events[4].text.startswith("Here's what I understand you want: `ledger import")
    assert events[4].text.endswith("is it something you want to run before every import?")


def test_a_real_claude_conversation_reads_in_order():
    events = claude_events(FX / "conversation-stream.jsonl")
    said = [e.text for e in events if e.kind == "message"]
    assert len(said) == 4
    assert said[0].startswith("The repo is empty apart from a README")
    assert said[1].startswith("Since the goal is learning")
    assert said[3].startswith("I wrote the design to")
    assert [e.name for e in events if e.kind == "tool"] == ["Skill", "Bash", "Bash", "Write"]
    assert not [e for e in events if e.kind == "user"]      # the fixture holds no user lines


def events_of(tmp_path: Path, *lines: str) -> list[Event]:
    (tmp_path / "harness.stdout").write_text("".join(lines))
    return ClaudeCodeHarness().events(tmp_path)


def test_a_real_question_menu_reads_as_a_message():
    events = claude_events(FX / "menu-question-stream.jsonl")
    assert [(e.kind, e.text) for e in events] == [
        ("user", "Let's make a react todo list\n"),
        ("message", "What is this todo list for?\n- Learning\n- Daily use"),
        ("user", "It is just for me."),
        ("message", "Thanks. I will keep it small."),
    ]
    transcript = claude_transcript(FX / "menu-question-stream.jsonl")
    question = "What is this todo list for?\n- Learning\n- Daily use\n\n"
    assert question in transcript
    assert transcript.index(question) < transcript.index("**User:** It is just for me.")


def test_a_menu_shows_each_question_with_its_options(tmp_path):
    menu = {"questions": [
        {"question": "What is it for?", "options": [{"label": "Learning"}, {"label": "Work"}]},
        {"question": "Who uses it?", "header": "Users"},
        {"header": "No question"},
    ]}
    assert events_of(tmp_path, tool_use("AskUserQuestion", menu)) == [
        Event("message", "", "What is it for?\n- Learning\n- Work\n\nWho uses it?")]
    assert claude_transcript(tmp_path / "harness.stdout") == (
        "# Transcript\n\nWhat is it for?\n- Learning\n- Work\n\nWho uses it?\n\n")


def test_a_sub_agents_menu_is_passed_over(tmp_path):
    menu = {"questions": [{"question": "What is it for?", "options": []}]}
    assert events_of(tmp_path, tool_use("AskUserQuestion", menu, parent="t0")) == []


@pytest.mark.parametrize("menu", [{"questions": "What is it for?"}, {"questions": [{}]},
                                  "What is it for?"])
def test_a_menu_with_nothing_readable_stays_a_tool(tmp_path, menu):
    assert events_of(tmp_path, tool_use("AskUserQuestion", menu)) == [
        Event("tool", "AskUserQuestion", json.dumps(menu, separators=(",", ":")))]
    assert claude_transcript(tmp_path / "harness.stdout") == "# Transcript\n\n"


def test_a_user_line_of_an_unexpected_shape_is_passed_over(tmp_path):
    lines = ['{"type": "testbench.user", "text": 7}\n', '{"type": "testbench.user"}\n',
             '{"type": "testbench.user", "text": " "}\n']
    assert events_of(tmp_path, *lines) == [Event("user", "", " ")]
    assert claude_transcript(tmp_path / "harness.stdout") == "# Transcript\n\n**User:**  \n\n"


def test_a_tool_with_none_of_the_named_inputs_shows_its_input(tmp_path):
    assert events_of(tmp_path, tool_use("TodoWrite", {"todos": []})) == [
        Event("tool", "TodoWrite", '{"todos":[]}')
    ]


def test_a_grep_shows_where_it_searched(tmp_path):
    grep = tool_use("Grep", {"pattern": "dry.run", "path": "/work/ledger"})
    assert events_of(tmp_path, grep) == [Event("tool", "Grep", "dry.run in /work/ledger")]


def test_a_pattern_without_a_path_is_shown_alone(tmp_path):
    glob = tool_use("Glob", {"pattern": "**/*.py"})
    assert events_of(tmp_path, glob) == [Event("tool", "Glob", "**/*.py")]


def test_a_tools_text_is_the_first_named_input_that_is_a_string(tmp_path):
    lines = [
        tool_use("Read", {"file_path": "/work/a.py", "command": "ls"}),
        tool_use("Bash", {"command": "ls", "description": "List"}),
        tool_use("Skill", {"skill": "superpowers:brainstorming"}),
        tool_use("Grep", {"file_path": 3, "pattern": "x", "path": "/work"}),
        tool_use("Agent", {"description": "Explore", "prompt": "Look around"}),
        tool_use("Odd", "not an object"),
    ]
    assert events_of(tmp_path, *lines) == [
        Event("tool", "Read", "/work/a.py"),
        Event("tool", "Bash", "ls"),
        Event("tool", "Skill", "superpowers:brainstorming"),
        Event("tool", "Grep", "x in /work"),
        Event("tool", "Agent", "Explore"),
        Event("tool", "Odd", '"not an object"'),
    ]


def test_messages_are_trimmed_and_blank_ones_and_a_sub_agents_are_passed_over(tmp_path):
    lines = [text("  \n"), text("\nHello.\n\n"), text("Sub-agent words", parent="t1")]
    assert events_of(tmp_path, *lines) == [Event("message", "", "Hello.")]


def test_claude_events_marks_failed_tool_results_and_reads_notebook_path(tmp_path):
    lines = [
        json.dumps({
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/opt/superpowers/skills/missing/SKILL.md"}},
                    {"type": "tool_use", "id": "t2", "name": "NotebookEdit", "input": {"notebook_path": "/work/nb.ipynb", "new_source": "x=1"}},
                ]
            },
        }) + "\n",
        json.dumps({
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "is_error": True},
                    {"type": "tool_result", "tool_use_id": "t2", "is_error": False},
                ]
            },
        }) + "\n",
    ]
    assert events_of(tmp_path, *lines) == [
        Event("tool", "Read", "/opt/superpowers/skills/missing/SKILL.md", ok=False),
        Event("tool", "NotebookEdit", "/work/nb.ipynb", ok=True),
    ]


def test_an_event_without_a_parent_is_the_main_agents():
    assert claude_events(FX / "stream.jsonl") == [Event("message", "", "Done.")]


def test_lines_of_an_unexpected_shape_give_no_events(tmp_path):
    lines = [
        '{"type":"assistant","message":"Hello"}\n',
        '{"type":"assistant","message":{"content":"Hello"}}\n',
        '{"type":"assistant","message":{"content":["Hello",{"type":"tool_use","name":7}]}}\n',
        '{"type":"user","message":{"content":[{"type":"text","text":"Hi"}]}}\n',
        '{"type":"assistant","message":{"content":[{"type":"text","text":"Do',
    ]
    assert events_of(tmp_path, *lines) == []


@pytest.fixture
def agent(start_agent, v7_export):
    return start_agent(IMAGE, ClaudeCodeHarness().env(PAIR), v7_export)


@pytest.fixture
def agent_without_export(start_agent):
    return start_agent(IMAGE, ClaudeCodeHarness().env(PAIR), None)


@pytest.mark.docker
@pytest.mark.parametrize("arm", [V7_0_2, NONE_ARM], ids=["v7.0.2", "none"])
def test_install_then_check_passes(agent, arm):
    harness = ClaudeCodeHarness()
    harness.install_arm(agent, arm)
    harness.check_arm(agent, arm)


@pytest.mark.docker
def test_check_for_a_none_arm_fails_where_superpowers_was_installed(agent):
    harness = ClaudeCodeHarness()
    harness.install_arm(agent, V7_0_2)
    with pytest.raises(SetupFailed, match="expects no Superpowers"):
        harness.check_arm(agent, NONE_ARM)


@pytest.mark.docker
def test_check_for_a_superpowers_arm_fails_where_the_none_arm_was_installed(agent):
    harness = ClaudeCodeHarness()
    harness.install_arm(agent, NONE_ARM)
    with pytest.raises(SetupFailed, match="expects Superpowers loaded"):
        harness.check_arm(agent, V7_0_2)


@pytest.mark.docker
@pytest.mark.parametrize("arm", [V7_0_2, NONE_ARM], ids=["v7.0.2", "none"])
def test_check_runs_in_the_workspace_and_leaves_it_as_it_was(agent, arm):
    assert exec_in(agent, ["sh", "-c", "echo hello > /work/README.md"])[0] == 0
    harness = ClaudeCodeHarness()
    harness.install_arm(agent, arm)
    before = workspace_state(agent)
    harness.check_arm(agent, arm)
    assert workspace_state(agent) == before
    code, debug_log = exec_in(agent, ["cat", "/run/native/claude-init-debug.log"])
    assert code == 0
    assert "/work/.claude/settings.json" in debug_log


@pytest.mark.docker
def test_superpowers_still_loads_on_the_launch_after_the_check(agent):
    # The first launch records the marketplace in the config folder; the measured session is
    # a second launch on that folder, so it must load the plugin too.
    harness = ClaudeCodeHarness()
    harness.install_arm(agent, V7_0_2)
    harness.check_arm(agent, V7_0_2)
    harness.check_arm(agent, V7_0_2)


@pytest.mark.docker
def test_a_second_check_reads_only_its_own_debug_log(agent):
    # Claude Code appends to an existing debug file, so the first check's lines would remain.
    harness = ClaudeCodeHarness()
    harness.install_arm(agent, V7_0_2)
    harness.check_arm(agent, V7_0_2)
    harness.install_arm(agent, NONE_ARM)
    harness.check_arm(agent, NONE_ARM)


@pytest.mark.docker
def test_a_failing_setup_step_is_named(agent_without_export):
    # No settings file was written, so `claude --init-only --settings ...` exits non-zero.
    with pytest.raises(SetupFailed, match="starting Claude Code with --init-only failed"):
        ClaudeCodeHarness().check_arm(agent_without_export, NONE_ARM)


@pytest.mark.docker
def test_a_setup_step_past_its_time_limit_is_named(agent_without_export, monkeypatch):
    monkeypatch.setattr(common, "SETUP_COMMAND_TIMEOUT_S", 1)
    monkeypatch.setattr(claude_code, "INIT_SCRIPT", "sleep 30")
    with pytest.raises(
        SetupFailed, match="starting Claude Code with --init-only passed its 1-second limit"
    ):
        ClaudeCodeHarness().check_arm(agent_without_export, NONE_ARM)


def said(text):
    return {
        "type": "user",
        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
    }


def prompt(tool, tool_input, request_id="r1"):
    return {
        "type": "control_request",
        "request_id": request_id,
        "request": {
            "subtype": "can_use_tool",
            "tool_name": tool,
            "input": tool_input,
            "tool_use_id": "t1",
            "requires_user_interaction": True,
        },
    }


def answer(request_id, response):
    return {
        "type": "control_response",
        "response": {"subtype": "success", "request_id": request_id, "response": response},
    }


QUESTIONS = {
    "questions": [
        {
            "question": "What is it for?",
            "header": "Purpose",
            "options": [{"label": "Learning", "description": "x"}],
            "multiSelect": False,
        },
        {"question": "Who uses it?", "header": "Users", "options": [], "multiSelect": False},
    ]
}


def test_the_session_command_takes_messages_and_answers_prompts():
    argv = ClaudeChannel(PAIR).argv()
    assert argv[:2] == ["claude", "-p"] and argv[2].startswith("--")  # no opening in it
    for flag, value in [
        ("--input-format", "stream-json"),
        ("--output-format", "stream-json"),
        ("--permission-prompt-tool", "stdio"),
        ("--model", "claude-opus-5-5"),
        ("--effort", "high"),
        ("--permission-mode", "bypassPermissions"),
        ("--settings", "/run/native/claude-settings.json"),
    ]:
        assert argv[argv.index(flag) + 1] == value
    assert "--verbose" in argv and "--bare" not in argv


def test_a_real_session_ends_three_turns_and_asks_for_nothing_else():
    channel = ClaudeChannel(PAIR)
    steps = [channel.receive(line) for line in json_lines(FX / "conversation-stream.jsonl")]
    assert [s for s in steps if s != Step()] == [Step(asks=True, turn_ended=True)] * 3


def test_the_opening_and_a_reply_are_user_messages():
    channel = ClaudeChannel(PAIR)
    assert channel.open("hi") == [said("hi")] and channel.reply("hi") == [said("hi")]
    assert channel.decline() == []


def test_a_question_menu_is_answered_with_the_reply():
    channel = ClaudeChannel(PAIR)
    # The menu's tool call waits for the answer, so the agent is idle until it comes.
    assert channel.receive(prompt("AskUserQuestion", QUESTIONS)) == Step(asks=True, idle=True)
    answers = {"What is it for?": "Just me.", "Who uses it?": "Just me."}
    assert channel.reply("Just me.") == [
        answer("r1", {"behavior": "allow", "updatedInput": {**QUESTIONS, "answers": answers}})
    ]
    assert channel.reply("next") == [said("next")]  # the menu is no longer waiting


def test_a_question_menu_with_nothing_to_say_is_refused():
    channel = ClaudeChannel(PAIR)
    channel.receive(prompt("AskUserQuestion", QUESTIONS))
    assert channel.decline() == [
        answer("r1", {"behavior": "deny", "message": "The user is not available to answer."})
    ]
    assert channel.decline() == []


def test_a_plan_shown_for_approval_is_approved():
    assert ClaudeChannel(PAIR).receive(prompt("ExitPlanMode", {}, "r2")) == Step(
        send=(answer("r2", {"behavior": "allow", "updatedInput": {}}),)
    )


@pytest.mark.parametrize("request_line", [
    {"type": "control_request", "request_id": "r9", "request": {"subtype": "mcp_message"}},
    {"type": "control_request", "request_id": "r9", "request": "can_use_tool"},
    {"type": "control_request", "request_id": "r9"},
], ids=["another-subtype", "a-request-that-is-not-an-object", "no-request"])
def test_a_request_it_cannot_serve_is_answered_with_an_error(request_line):
    error = {
        "subtype": "error",
        "request_id": "r9",
        "error": "testbench does not answer this request",
    }
    assert ClaudeChannel(PAIR).receive(request_line) == Step(
        send=({"type": "control_response", "response": error},)
    )


def test_a_turn_that_ended_in_an_error_fails_the_conversation():
    failed = {
        "type": "result",
        "subtype": "success",
        "is_error": True,
        "api_error_status": 400,
        "terminal_reason": "api_error",
        "result": "API Error: 400 fake error",
    }
    assert ClaudeChannel(PAIR).receive(failed) == Step(
        failed="the turn ended in an error: API Error: 400 fake error"
    )
    assert ClaudeChannel(PAIR).receive({"type": "result", "is_error": True}) == Step(
        failed="the turn ended in an error: no reason given"
    )


def test_lines_of_an_unexpected_shape_change_nothing():
    channel = ClaudeChannel(PAIR)
    for line in [
        {},
        {"type": "user", "message": "hi"},
        {"type": "assistant"},
    ]:
        assert channel.receive(line) == Step()
    assert channel.reply("hi") == [said("hi")]  # no menu was taken from those lines

import json
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import NONE_ARM, SUPERPOWERS_REPO, V7_0_2

from testbench.batch import Pair, PlannedRun
from testbench.conversation import USER_LINE, Step
from testbench.docker import METER_IMAGE, _client_env, exec_in, remove, run_detached
from testbench.harness import Event, NativeUsage, get_harness
from testbench.harness.common import METER_URL
from testbench.harness.kimi import KIMI_HOME, KimiHarness, installed_plugins_payload
from testbench.observe import opened_skills
from testbench.run import RunContext, run_one
from testbench.scenario import load_scenario
from testbench.usage import TokenCounts, load_prices

PAIR = Pair("kimi", "2.4.1", "kimi-for-coding", "high")


def _ip(container: str) -> str:
    return subprocess.run(
        ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", container],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _wait_tcp(container: str, port: int) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        code, _ = exec_in(
            container,
            ["python", "-c", f"import socket; socket.create_connection(('127.0.0.1', {port})).close()"],
        )
        if code == 0:
            return
        time.sleep(0.1)
    raise AssertionError("fake provider did not start listening")


def test_kimi_env_argv_and_plugin_manifest_validation(tmp_path):
    h = KimiHarness()
    assert get_harness("kimi").name == "kimi"
    env = h.env(PAIR)
    _client_env(env)
    assert env["KIMI_CODE_HOME"] == KIMI_HOME
    assert env["KIMI_MODEL_API_KEY"] == "placeholder"
    assert env["KIMI_MODEL_NAME"] == "kimi-for-coding"
    assert env["KIMI_MODEL_THINKING_EFFORT"] == "high"
    assert env["KIMI_MODEL_PROVIDER_TYPE"] == "kimi"
    assert env["KIMI_MODEL_BASE_URL"] == f"{METER_URL}/v1"

    argv = h.start_argv(PAIR, NONE_ARM, "Fix the bug.")
    assert argv[:3] == ["kimi", "--output-format", "stream-json"]
    assert "--auto" not in argv
    assert "-m" not in argv
    assert argv[-2:] == ["-p", "Fix the bug."]

    ch = h.channel(PAIR, NONE_ARM, tmp_path)
    assert ch.argv() == ["kimi", "acp"]
    [init_req] = ch.open("Hello")
    assert init_req["method"] == "initialize" and init_req["jsonrpc"] == "2.0"

    none_plugins = installed_plugins_payload(has_superpowers=False)
    assert none_plugins["plugins"] == []
    sp_plugins = installed_plugins_payload(has_superpowers=True)
    assert sp_plugins["plugins"][0]["root"] == "/opt/superpowers"
    assert sp_plugins["plugins"][0]["enabled"] is True


def test_kimi_channel_acp_permissions_and_turn_id_wire_polling(tmp_path):
    run_folder = tmp_path / "run"
    wire_dir = run_folder / "native/kimi/sessions/p/s1/agents/main"
    wire_dir.mkdir(parents=True)
    wire = wire_dir / "wire.jsonl"

    ch = KimiHarness().channel(PAIR, NONE_ARM, run_folder)
    [init_req] = ch.open("Build it.")
    step = ch.receive({"jsonrpc": "2.0", "id": init_req["id"], "result": {"protocolVersion": 1}})
    [new_req] = step.send
    assert new_req["method"] == "session/new"

    step = ch.receive({"jsonrpc": "2.0", "id": new_req["id"], "result": {"sessionId": "s1"}})
    [mode_req] = step.send
    assert mode_req["method"] == "session/set_mode" and mode_req["params"]["modeId"] == "yolo"

    # Interleaved notification before set_mode response is ignored cleanly.
    assert ch.receive({"jsonrpc": "2.0", "method": "session/update", "params": {}}) == Step()

    step = ch.receive({"jsonrpc": "2.0", "id": mode_req["id"], "result": {}})
    [prompt_req] = step.send
    assert prompt_req["method"] == "session/prompt"

    # Non-question permission request auto-approves allow_once; unknown method returns -32601.
    perm_step = ch.receive(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "session/request_permission",
            "params": {
                "toolCall": {"title": "Reading file"},
                "options": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow once"}],
            },
        }
    )
    assert perm_step.send == (
        {"jsonrpc": "2.0", "id": 99, "result": {"outcome": {"outcome": "selected", "optionId": "allow_once"}}},
    )
    unk = ch.receive({"jsonrpc": "2.0", "id": 100, "method": "custom/ping"})
    assert unk.send[0]["error"]["code"] == -32601

    # AskUserQuestion pauses via Step(asks=True, idle=True); non-matching free text cancels & queues reply.
    ask_step = ch.receive(
        {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "session/request_permission",
            "params": {
                "toolCall": {
                    "title": "AskUserQuestion",
                    "content": [{"type": "content", "content": {"type": "text", "text": "Which target?"}}],
                },
                "options": [
                    {"optionId": "opt_cli", "kind": "allow_once", "name": "CLI"},
                    {"optionId": "opt_skip", "kind": "reject_once", "name": "Skip"},
                ],
            },
        }
    )
    assert ask_step == Step(asks=True, idle=True)
    assert ch.reply("Build web app") == [
        {"jsonrpc": "2.0", "id": 101, "result": {"outcome": {"outcome": "cancelled"}}}
    ]

    # Interleaved background task turn must NOT shadow user turnId failure detection!
    wire.write_text(
        "\n".join(
            [
                json.dumps({"type": "context.append_loop_event", "event": {"type": "turn.prompt", "turnId": "u0", "origin": {"kind": "user"}, "input": "Build it."}}),
                json.dumps({"type": "context.append_loop_event", "event": {"type": "turn.prompt", "turnId": "bg1", "origin": {"kind": "task"}, "input": "bg"}}),
                json.dumps({"type": "context.append_loop_event", "event": {"type": "turn.ended", "turnId": "bg1", "reason": "failed", "error": {"message": "bg error"}}}),
                json.dumps({"type": "context.append_loop_event", "event": {"type": "turn.ended", "turnId": "u0", "reason": "completed"}}),
            ]
        )
        + "\n"
    )
    done_step = ch.receive({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}})
    [queued_req] = done_step.send
    assert queued_req["method"] == "session/prompt"
    assert queued_req["params"]["prompt"][0]["text"] == "Build web app"

    # Turn 2 fails on wire.jsonl (HTTP 400 still returned end_turn over ACP).
    with wire.open("a") as f:
        f.write(
            "\n".join(
                [
                    json.dumps({"type": "context.append_loop_event", "event": {"type": "turn.prompt", "turnId": "u1", "origin": {"kind": "user"}, "input": "Build web app"}}),
                    json.dumps({"type": "context.append_loop_event", "event": {"type": "turn.ended", "turnId": "u1", "reason": "failed", "error": {"message": "400 terminated"}}}),
                ]
            )
            + "\n"
        )
    fail_step = ch.receive({"jsonrpc": "2.0", "id": queued_req["id"], "result": {"stopReason": "end_turn"}})
    assert fail_step.failed == "the turn ended in an error: 400 terminated"


def test_kimi_channel_top_level_integer_turn_id_correlation(tmp_path):
    run_folder = tmp_path / "run"
    wire = run_folder / "native/kimi/sessions/wd/s1/agents/main/wire.jsonl"
    wire.parent.mkdir(parents=True)
    ch = KimiHarness().channel(PAIR, NONE_ARM, run_folder)
    init_req = ch.open("Build it.")[0]
    new_req = ch.receive({"jsonrpc": "2.0", "id": init_req["id"], "result": {"protocolVersion": 1}}).send[0]
    mode_req = ch.receive({"jsonrpc": "2.0", "id": new_req["id"], "result": {"sessionId": "s1"}}).send[0]
    prompt_req = ch.receive({"jsonrpc": "2.0", "id": mode_req["id"], "result": {}}).send[0]

    wire.write_text(
        "\n".join(
            [
                json.dumps({"type": "turn.prompt", "agentId": "main", "turnId": 0, "origin": {"kind": "user"}, "input": [{"type": "text", "text": "Build it."}]}),
                json.dumps({"type": "context.append_loop_event", "agentId": "main", "event": {"type": "tool.call", "toolCallId": "tc1", "name": "Write", "args": {"path": "/work/a.py"}}}),
                json.dumps({"type": "turn.ended", "agentId": "main", "turnId": 0, "reason": "completed"}),
            ]
        )
        + "\n"
    )
    assert ch.receive({"jsonrpc": "2.0", "id": prompt_req["id"], "result": {"stopReason": "end_turn"}}) == Step(asks=True, turn_ended=True)
    [reply_req] = ch.reply("Second turn.")
    with wire.open("a") as f:
        f.write(
            "\n".join(
                [
                    json.dumps({"type": "turn.prompt", "agentId": "main", "turnId": 1, "origin": {"kind": "user"}, "input": [{"type": "text", "text": "Second turn."}]}),
                    json.dumps({"type": "turn.ended", "agentId": "main", "turnId": 1, "reason": "failed", "error": {"message": "400 fake error"}}),
                ]
            )
            + "\n"
        )
    fail_step = ch.receive({"jsonrpc": "2.0", "id": reply_req["id"], "result": {"stopReason": "end_turn"}})
    assert fail_step.failed == "the turn ended in an error: 400 fake error"
    evs = KimiHarness().events(run_folder)
    assert Event("tool", "Write", "/work/a.py", ok=True) in evs


def test_kimi_events_renders_permission_menu_live_and_reads_wire_tool_names(tmp_path):
    run_folder = tmp_path / "run"
    main_dir = run_folder / "native/kimi/sessions/p/s1/agents/main"
    sub_dir = run_folder / "native/kimi/sessions/p/s1/agents/child-1"
    main_dir.mkdir(parents=True)
    sub_dir.mkdir(parents=True)
    (main_dir / "wire.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "context.append_loop_event", "event": {"type": "turn.prompt", "turnId": "u0", "origin": {"kind": "user"}, "input": [{"type": "text", "text": "Build it."}]}}),
                json.dumps({"type": "context.append_loop_event", "event": {"type": "tool.call", "toolCallId": "tc1", "name": "Skill", "args": {"skill": "brainstorming"}}}),
                json.dumps({"type": "context.append_loop_event", "event": {"type": "tool.result", "toolCallId": "tc1", "result": {"isError": False}}}),
            ]
        )
        + "\n"
    )
    (sub_dir / "wire.jsonl").write_text(
        json.dumps({"type": "context.append_loop_event", "event": {"type": "tool.call", "toolCallId": "sub1", "name": "Shell", "args": {"command": "go test"}}}) + "\n"
    )
    (run_folder / "harness.stdout").write_text(
        "\n".join(
            [
                json.dumps({"type": USER_LINE, "text": "Build it."}),
                json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Sure, "}}}}),
                json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "one question."}}}}),
                json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "tool_call", "toolCallId": "tc_ask", "title": "Asking user questions", "status": "in_progress"}}}),
                json.dumps({
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "session/request_permission",
                    "params": {
                        "toolCall": {
                            "toolCallId": "tc_ask",
                            "title": "AskUserQuestion",
                            "content": [{"type": "content", "content": {"type": "text", "text": "What is it for?"}}],
                        },
                        "options": [
                            {"optionId": "o1", "kind": "allow_once", "name": "Learning"},
                            {"optionId": "o2", "kind": "reject_once", "name": "Skip"},
                        ],
                    },
                }),
            ]
        )
        + "\n"
    )
    evs = KimiHarness().events(run_folder)
    assert Event("user", "", "Build it.") in evs
    assert Event("message", "", "Sure, one question.") in evs
    assert any(e.kind == "message" and "What is it for?\n- Learning" in e.text and "Skip" not in e.text for e in evs)
    assert Event("tool", "Skill", "brainstorming", ok=True) in evs
    assert Event("tool", "Shell", "go test", sub=True, ok=True) in evs
    assert "**User:** Build it." in KimiHarness().transcript_markdown(run_folder)


def test_kimi_events_buckets_acp_children_in_turn_keeps_p_children_and_detects_text_only_children(
    tmp_path,
):
    # 1. Single-turn `kimi -p` with main turn.prompt timestamps and agent-0 child (lexicographically < main)
    p_run = tmp_path / "single"
    p_main = p_run / "native/kimi/sessions/wd/s1/agents/main"
    p_child = p_run / "native/kimi/sessions/wd/s1/agents/agent-0"
    p_main.mkdir(parents=True)
    p_child.mkdir(parents=True)
    (p_main / "wire.jsonl").write_text(
        json.dumps({"time": 1000, "type": "context.append_loop_event", "event": {"type": "turn.prompt", "origin": {"kind": "user"}, "input": "Fix all"}}) + "\n"
        + json.dumps({"time": 1500, "type": "context.append_loop_event", "event": {"type": "content.part", "part": {"type": "text", "text": "Fixed."}}}) + "\n"
    )
    (p_child / "wire.jsonl").write_text(
        json.dumps({"time": 1200, "type": "context.append_loop_event", "event": {"type": "tool.call", "toolCallId": "s1", "name": "Shell", "args": {"command": "pytest"}}}) + "\n"
    )
    (p_run / "harness.stdout").write_text('{"role": "assistant", "content": "Fixed."}\n')
    p_evs = KimiHarness().events(p_run)
    assert Event("tool", "Shell", "pytest", sub=True, ok=True) in p_evs

    # 2. Multi-turn ACP buckets Turn-0 child before Turn-1 user and counts text-only Turn-1 child
    acp_run = tmp_path / "acp"
    a_main = acp_run / "native/kimi/sessions/wd/s1/agents/main"
    a_child0 = acp_run / "native/kimi/sessions/wd/s1/agents/agent-0"
    a_child1 = acp_run / "native/kimi/sessions/wd/s1/agents/agent-1"
    a_main.mkdir(parents=True)
    a_child0.mkdir(parents=True)
    a_child1.mkdir(parents=True)
    (a_main / "wire.jsonl").write_text(
        "\n".join([
            json.dumps({"time": 1000, "type": "context.append_loop_event", "event": {"type": "turn.prompt", "turnId": "u0", "origin": {"kind": "user"}, "input": "T0"}}),
            json.dumps({"time": 2000, "type": "context.append_loop_event", "event": {"type": "turn.prompt", "turnId": "u1", "origin": {"kind": "user"}, "input": "T1"}}),
        ]) + "\n"
    )
    (a_child0 / "wire.jsonl").write_text(
        json.dumps({"time": 1500, "type": "context.append_loop_event", "event": {"type": "tool.call", "toolCallId": "c0", "name": "Read", "args": {"path": "/work/x.py"}}}) + "\n"
    )
    (a_child1 / "wire.jsonl").write_text(
        json.dumps({"time": 2500, "type": "context.append_loop_event", "event": {"type": "turn.ended", "reason": "completed"}}) + "\n"
    )
    (acp_run / "harness.stdout").write_text(
        "\n".join([
            json.dumps({"type": USER_LINE, "text": "T0"}),
            json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "M0"}}}}),
            json.dumps({"type": USER_LINE, "text": "T1"}),
            json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "M1"}}}}),
        ]) + "\n"
    )
    assert KimiHarness().events(acp_run) == [
        Event("user", "", "T0"),
        Event("message", "", "M0"),
        Event("tool", "Read", "/work/x.py", sub=True, ok=True),
        Event("user", "", "T1"),
        Event("message", "", "M1"),
        Event("tool", "sub-agent", "agent-1", sub=True, ok=True),
    ]


def test_kimi_events_and_wire_usage_deduplicate_turns_and_mark_failed_tools(tmp_path):
    h = KimiHarness()
    run_folder = tmp_path / "run"
    main_wire = run_folder / "native/kimi/sessions/proj/sess-1/agents/main"
    sub_wire = run_folder / "native/kimi/sessions/proj/sess-1/agents/agent-1"
    main_wire.mkdir(parents=True)
    sub_wire.mkdir(parents=True)

    (main_wire / "wire.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "context.append_loop_event",
                        "agentId": "main",
                        "event": {
                            "type": "tool.call",
                            "toolCallId": "tc1",
                            "name": "ReadFile",
                            "args": {"path": "/opt/superpowers/skills/brainstorming/SKILL.md"},
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "context.append_loop_event",
                        "agentId": "main",
                        "event": {
                            "type": "tool.result",
                            "toolCallId": "tc1",
                            "result": {"isError": False, "output": "ok"},
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "context.append_loop_event",
                        "agentId": "main",
                        "event": {
                            "type": "tool.call",
                            "toolCallId": "tc2",
                            "name": "Read",
                            "args": {"file_path": "/opt/superpowers/skills/missing/SKILL.md"},
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "context.append_loop_event",
                        "agentId": "main",
                        "event": {
                            "type": "tool.result",
                            "toolCallId": "tc2",
                            "result": {"isError": True, "output": "not found"},
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "context.append_loop_event",
                        "agentId": "main",
                        "event": {
                            "type": "content.part",
                            "part": {"type": "text", "text": "Done reading skill."},
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "usage.record",
                        "usageScope": "turn",
                        "usage": {
                            "inputOther": 100,
                            "inputCacheRead": 400,
                            "inputCacheCreation": 20,
                            "output": 30,
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "usage.record",
                        "usageScope": "session",
                        "usage": {
                            "inputOther": 30,
                            "inputCacheRead": 50,
                            "inputCacheCreation": 0,
                            "output": 10,
                        },
                    }
                ),
            ]
        )
        + "\n"
    )
    (sub_wire / "wire.jsonl").write_text(
        json.dumps(
            {
                "type": "context.append_loop_event",
                "agentId": "agent-1",
                "event": {"type": "tool.call", "toolCallId": "tc-sub", "name": "Shell", "args": {"command": "ls"}},
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "usage.record",
                "usageScope": "turn",
                "usage": {"inputOther": 10, "inputCacheRead": 50, "inputCacheCreation": 0, "output": 5},
            }
        )
        + "\n"
    )

    assert h.marks_subagents is False
    assert h.native_usage(run_folder) == NativeUsage(
        TokenCounts(140, 500, 20, 45), spend_usd=None
    )
    evs = h.events(run_folder)
    assert Event("tool", "ReadFile", "/opt/superpowers/skills/brainstorming/SKILL.md", ok=True) in evs
    assert Event("tool", "Read", "/opt/superpowers/skills/missing/SKILL.md", ok=False) in evs
    assert any(e.kind == "tool" and e.name == "Shell" and e.sub for e in evs)
    assert "Done reading skill." in h.transcript_markdown(run_folder)


@pytest.mark.docker
def test_kimi_end_to_end_run_one_against_containerized_fake_provider(tmp_path):
    if not SUPERPOWERS_REPO.is_dir():
        pytest.skip(f"the Superpowers repository is not at {SUPERPOWERS_REPO}")
    scenario_dir = tmp_path / "scenario"
    (scenario_dir / "fixture").mkdir(parents=True)
    (scenario_dir / "fixture/README.md").write_text("hi\n")
    (scenario_dir / "scenario.toml").write_text("time_limit_seconds = 60\n")
    (scenario_dir / "opening.md").write_text("Open brainstorming SKILL.md and say OK.\n")
    scenario = load_scenario(scenario_dir)
    repo_root = Path(__file__).resolve().parent.parent
    prices_id, prices = load_prices(repo_root / "prices.toml")

    for arm, replies in (
        (NONE_ARM, ["OK without plugin."]),
        (
            V7_0_2,
            [
                {
                    "tool": {
                        "name": "Read",
                        "input": {"path": "/opt/superpowers/skills/brainstorming/SKILL.md"},
                    }
                },
                "OK with plugin.",
            ],
        ),
    ):
        fake = f"tb-kimi-fake-{uuid4().hex[:8]}"
        try:
            run_detached(
                METER_IMAGE,
                name=fake,
                mounts=[(repo_root / "tests", "/tests", "ro")],
                env={
                    "FAKE_REPLIES": json.dumps(replies),
                    "FAKE_CHAT_CHOICES_USAGE": "1",
                },
                command=["python", "/tests/fake_provider.py"],
            )
            _wait_tcp(fake, 9999)
            ctx = RunContext(
                runs_root=tmp_path / f"runs-{arm.name}",
                keys={"KIMI_MODEL_API_KEY": "fake-kimi-key"},
                prices_id=prices_id,
                prices=prices,
                superpowers_repo=SUPERPOWERS_REPO,
                cache_root=tmp_path / "cache",
                upstream_base_override=f"http://{_ip(fake)}:9999",
            )
            planned = PlannedRun("kimi-e2e", scenario, arm, PAIR, 1)
            rec = run_one(planned, ctx)
            assert rec.status == "completed", rec.detail
            assert rec.model_calls >= 1
            assert rec.spend_usd is not None and rec.spend_usd > 0
            assert rec.native_tokens is not None

            _, raw_reqs = exec_in(fake, ["cat", "/tmp/requests.jsonl"])
            reqs = [json.loads(line) for line in raw_reqs.splitlines() if line.strip()]
            assert reqs and reqs[0]["path"].startswith("/coding/v1/chat/completions")
            assert reqs[0]["body"]["model"] == "kimi-for-coding"
            body_dump = json.dumps(reqs[0]["body"])
            assert "Open brainstorming SKILL.md" in body_dump
            folder = planned.folder(ctx.runs_root)
            assert (folder / "transcript.md").read_text().strip() != ""
            evs = KimiHarness().events(folder)
            if arm is V7_0_2:
                assert "using-superpowers" in body_dump or "superpowers" in body_dump.lower()
                assert any(
                    e.kind == "tool" and e.ok and "brainstorming/SKILL.md" in e.text
                    for e in evs
                )
                assert opened_skills(evs) == {"brainstorming"}
            else:
                assert "using-superpowers" not in body_dump
                assert opened_skills(evs) == set()
        finally:
            remove(fake)

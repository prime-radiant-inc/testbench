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
from testbench.harness.pi import PI_DIR, PiHarness, build_models_config
from testbench.observe import opened_skills
from testbench.run import RunContext, run_one
from testbench.scenario import load_scenario
from testbench.usage import TokenCounts, load_prices

OPENROUTER_PAIR = Pair("pi", "1.5.2", "z-ai/glm-5.3", "high", provider="openrouter")
ZAI_PAIR = Pair("pi", "1.5.2", "glm-5.3", "high", provider="zai")
OPENAI_RESP_PAIR = Pair("pi", "1.5.2", "gpt-6.1-sol", "high", provider="openai")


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


def test_pi_env_models_json_compat_and_argv():
    h = PiHarness()
    assert get_harness("pi").name == "pi"
    env = h.env(OPENROUTER_PAIR)
    _client_env(env)
    assert env["PI_CODING_AGENT_DIR"] == PI_DIR
    assert env["PI_OFFLINE"] == "1"
    assert env["PI_TELEMETRY"] == "0"

    m_or = build_models_config(OPENROUTER_PAIR)
    or_entry = m_or["providers"]["metered"]
    assert or_entry["baseUrl"] == f"{METER_URL}/v1"
    assert or_entry["api"] == "openai-completions"
    assert or_entry["models"][0]["compat"] == {"thinkingFormat": "openrouter"}
    assert or_entry["models"][0]["reasoning"] is True

    m_zai = build_models_config(ZAI_PAIR)
    assert m_zai["providers"]["metered"]["api"] == "openai-completions"
    assert m_zai["providers"]["metered"]["models"][0]["compat"] == {"thinkingFormat": "zai"}

    m_resp = build_models_config(OPENAI_RESP_PAIR)
    assert m_resp["providers"]["metered"]["api"] == "openai-responses"

    argv_none = h.start_argv(OPENROUTER_PAIR, NONE_ARM, "Hello")
    assert argv_none[:4] == ["pi", "--print", "--mode", "json"]
    assert argv_none[argv_none.index("--thinking") + 1] == "high"
    assert "/opt/superpowers" not in argv_none
    argv_v7 = h.start_argv(OPENROUTER_PAIR, V7_0_2, "Hello")
    assert "/opt/superpowers" in argv_v7
    assert "/opt/superpowers/skills" in argv_v7

    ch = h.channel(OPENROUTER_PAIR, V7_0_2)
    ch_argv = ch.argv()
    assert ch_argv[:3] == ["pi", "--mode", "rpc"]
    assert "--no-session" not in ch_argv
    assert "/opt/superpowers" in ch_argv
    [open_req] = ch.open("Hi")
    assert open_req["type"] == "prompt" and open_req["message"] == "Hi"
    [reply_req] = ch.reply("Next")
    assert reply_req["type"] == "prompt" and reply_req["streamingBehavior"] == "followUp"
    assert ch.decline() == []


def test_pi_channel_rpc_wake_filtering_dialog_cancel_and_error_reset():
    ch = PiHarness().channel(OPENROUTER_PAIR, NONE_ARM)
    [open_req] = ch.open("Go")
    # Background wake agent_settled BEFORE response acceptance is ignored cleanly.
    assert ch.receive({"type": "agent_settled"}) == Step()
    assert ch.receive({"type": "response", "id": open_req["id"], "command": "prompt", "success": True, "data": {"disposition": "started"}}) == Step()

    # Dialog UI request is auto-cancelled without pausing headless turn.
    ui_step = ch.receive({"type": "extension_ui_request", "id": "ui-1", "method": "confirm", "title": "Sure?"})
    assert ui_step == Step(send=({"type": "extension_ui_response", "id": "ui-1", "cancelled": True},))

    # Retry recovery clears stale turn error; agent_settled then ends turn.
    assert ch.receive({"type": "message_end", "message": {"role": "assistant", "stopReason": "error", "errorMessage": "500 tmp"}}) == Step()
    assert ch.receive({"type": "auto_retry_start"}) == Step()
    assert ch.receive({"type": "agent_settled"}) == Step(asks=True, turn_ended=True)

    # Handled disposition immediately completes turn; unrecovered error fails on settle.
    [r2] = ch.reply("Handled")
    assert ch.receive({"type": "response", "id": r2["id"], "command": "prompt", "success": True, "data": {"disposition": "handled"}}) == Step(asks=True, turn_ended=True)
    [r3] = ch.reply("Fail")
    ch.receive({"type": "response", "id": r3["id"], "command": "prompt", "success": True, "data": {"disposition": "started"}})
    ch.receive({"type": "message_end", "message": {"role": "assistant", "stopReason": "error", "errorMessage": "400 bad"}})
    assert ch.receive({"type": "agent_settled"}).failed == "the turn ended in an error: 400 bad"


def test_pi_events_skips_user_message_end_and_tags_nested_subagents(tmp_path):
    run_folder = tmp_path / "run"
    child = run_folder / "native/pi/sessions/p1/worker/run-0"
    child.mkdir(parents=True)
    (child / "session.jsonl").write_text(
        json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "toolCall", "id": "sub1", "name": "read", "arguments": {"path": "/work/x.go"}},
                        {"type": "text", "text": "Hidden subagent reply."},
                    ],
                },
            }
        )
        + "\n"
    )
    (run_folder / "harness.stdout").write_text(
        "\n".join(
            [
                json.dumps({"type": USER_LINE, "text": "Build it."}),
                json.dumps({"type": "message_end", "message": {"role": "user", "content": [{"type": "text", "text": "Build it."}]}}),
                json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Main reply."}]}}),
            ]
        )
        + "\n"
    )
    evs = PiHarness().events(run_folder)
    assert evs == [
        Event("user", "", "Build it."),
        Event("message", "", "Main reply."),
        Event("tool", "read", "/work/x.go", sub=True, ok=True),
    ]
    assert "**User:** Build it." in PiHarness().transcript_markdown(run_folder)


def test_pi_events_ignores_artifacts_and_unstarted_children_supports_text_children_and_buckets_turns(
    tmp_path,
):
    run_folder = tmp_path / "run"
    sess = run_folder / "native/pi/sessions"
    # Duplicate artifact copy MUST be ignored
    art = sess / "subagent-artifacts"
    art.mkdir(parents=True)
    (art / "w1_transcript.jsonl").write_text(
        json.dumps({"type": "message", "message": {"role": "assistant", "content": [{"type": "toolCall", "id": "dup", "name": "read", "arguments": {"path": "/work/dup.py"}}]}}) + "\n"
    )
    # Failed / unstarted child dir (zero assistant entries) -> ignored
    empty_child = sess / "p1/failed-worker/run-0"
    empty_child.mkdir(parents=True)
    (empty_child / "session.jsonl").write_text(
        json.dumps({"type": "session", "timestamp": "2026-11-20T20:00:05.000Z"}) + "\n"
    )
    # Active child with tools during Turn 1 (ms=1763668802000 -> 2025-11-20T20:00:02Z; use matching scale)
    tool_child = sess / "p1/worker-1/run-0"
    tool_child.mkdir(parents=True)
    (tool_child / "session.jsonl").write_text(
        json.dumps({"type": "message", "timestamp": "2026-11-20T20:00:02.000Z", "message": {"role": "assistant", "timestamp": 1795204802000, "content": [{"type": "toolCall", "id": "c1", "name": "read", "arguments": {"path": "/work/a.py"}}]}}) + "\n"
    )
    # Text-only active child during Turn 2 (assistant message, zero toolCalls)
    text_child = sess / "p1/reviewer/run-0"
    text_child.mkdir(parents=True)
    (text_child / "session.jsonl").write_text(
        json.dumps({"type": "message", "timestamp": "2026-11-20T20:00:12.000Z", "message": {"role": "assistant", "timestamp": 1795204812000, "content": [{"type": "text", "text": "LGTM"}]}}) + "\n"
    )
    (run_folder / "harness.stdout").write_text(
        "\n".join([
            json.dumps({"type": USER_LINE, "text": "Turn 1"}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "timestamp": 1795204801000, "content": [{"type": "text", "text": "Asking."}]}}),
            json.dumps({"type": USER_LINE, "text": "Turn 2"}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "timestamp": 1795204811000, "content": [{"type": "text", "text": "Done."}]}}),
        ])
        + "\n"
    )
    evs = PiHarness().events(run_folder)
    assert evs == [
        Event("user", "", "Turn 1"),
        Event("message", "", "Asking."),
        Event("tool", "read", "/work/a.py", sub=True, ok=True),
        Event("user", "", "Turn 2"),
        Event("message", "", "Done."),
        Event("tool", "sub-agent", "reviewer", sub=True, ok=True),
    ]


def test_pi_events_and_session_native_usage(tmp_path):
    h = PiHarness()
    run_folder = tmp_path / "run"
    sess_dir = run_folder / "native/pi/sessions"
    sess_dir.mkdir(parents=True)
    (sess_dir / "s1.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "message",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "toolCall",
                                    "id": "c1",
                                    "name": "read",
                                    "arguments": {"path": "/opt/superpowers/skills/brainstorming/SKILL.md"},
                                },
                                {
                                    "type": "toolCall",
                                    "id": "c2",
                                    "name": "bash",
                                    "arguments": {"command": "pytest -q"},
                                },
                                {"type": "text", "text": "Done."},
                            ],
                            "usage": {"input": 500, "cacheRead": 200, "cacheWrite": 10, "output": 40, "cost": {"total": 0.0}},
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "message",
                        "message": {"role": "toolResult", "toolCallId": "c1", "isError": False},
                    }
                ),
                json.dumps(
                    {
                        "type": "message",
                        "message": {"role": "toolResult", "toolCallId": "c2", "isError": True},
                    }
                ),
            ]
        )
        + "\n"
    )
    assert h.native_usage(run_folder) == NativeUsage(
        TokenCounts(500, 200, 10, 40), spend_usd=None
    )
    evs = h.events(run_folder)
    assert Event("tool", "read", "/opt/superpowers/skills/brainstorming/SKILL.md", ok=True) in evs
    assert Event("tool", "bash", "pytest -q", ok=False) in evs
    assert Event("message", "", "Done.") in evs


def test_pi_native_usage_counts_assistant_usage_compaction_branch_summary_and_dedups_forks(tmp_path):
    h = PiHarness()
    assert h.marks_subagents is False
    run_folder = tmp_path / "run"
    sess_dir = run_folder / "native/pi/sessions"
    child_dir = sess_dir / "s1/worker/run-0"
    fork_dir = sess_dir / "s1"
    fork_dir.mkdir(parents=True)
    child_dir.mkdir(parents=True)

    shared_entry = {
        "type": "message",
        "id": "aa11bb22",
        "timestamp": "2026-11-20T00:00:01Z",
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "parent"}],
            "usage": {"input": 500, "cacheRead": 200, "cacheWrite": 10, "output": 40},
        },
    }
    tool_rollup = {
        "type": "message",
        "id": "aa11bb23",
        "timestamp": "2026-11-20T00:00:02Z",
        "message": {
            "role": "toolResult",
            "toolName": "bg_wait",
            "usage": {"input": 9999, "cacheRead": 9999, "cacheWrite": 0, "output": 999},
        },
    }
    warming = {
        "type": "usage",
        "id": "aa11bb24",
        "timestamp": "2026-11-20T00:00:03Z",
        "usage": {"input": 20, "cacheRead": 0, "cacheWrite": 100, "output": 5},
    }
    compaction = {
        "type": "compaction",
        "id": "aa11bb25",
        "timestamp": "2026-11-20T00:00:04Z",
        "usage": {"input": 30, "cacheRead": 10, "cacheWrite": 0, "output": 15},
    }
    branch_summary = {
        "type": "branch_summary",
        "id": "aa11bb26",
        "timestamp": "2026-11-20T00:00:05Z",
        "usage": {"input": 10, "cacheRead": 5, "cacheWrite": 0, "output": 3},
    }
    (sess_dir / "main.jsonl").write_text(
        "\n".join(json.dumps(x) for x in (shared_entry, tool_rollup, warming, compaction, branch_summary)) + "\n"
    )
    # Forked file repeats shared_entry with same (id, timestamp) -> deduplicated cleanly.
    (fork_dir / "fork.jsonl").write_text(json.dumps(shared_entry) + "\n")
    # Independent child uses the same 8-hex id with a distinct timestamp -> NOT dropped.
    child_entry = {
        "type": "message",
        "id": "aa11bb22",
        "timestamp": "2026-11-20T00:01:00Z",
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "child"}],
            "usage": {"input": 100, "cacheRead": 50, "cacheWrite": 0, "output": 20},
        },
    }
    (child_dir / "session.jsonl").write_text(json.dumps(child_entry) + "\n")

    assert h.native_usage(run_folder) == NativeUsage(
        TokenCounts(660, 265, 110, 83), spend_usd=None
    )


@pytest.mark.docker
def test_pi_end_to_end_run_one_on_openrouter_and_zai_routes_against_containerized_fake_provider(
    tmp_path,
):
    if not SUPERPOWERS_REPO.is_dir():
        pytest.skip(f"the Superpowers repository is not at {SUPERPOWERS_REPO}")
    scenario_dir = tmp_path / "scenario"
    (scenario_dir / "fixture").mkdir(parents=True)
    (scenario_dir / "fixture/README.md").write_text("hi\n")
    (scenario_dir / "scenario.toml").write_text("time_limit_seconds = 60\n")
    (scenario_dir / "opening.md").write_text("Read brainstorming skill and say OK.\n")
    scenario = load_scenario(scenario_dir)
    repo_root = Path(__file__).resolve().parent.parent
    prices_id, prices = load_prices(repo_root / "prices.toml")

    for pair, key_name, expected_path, arm, replies in (
        (
            OPENROUTER_PAIR,
            "OPENROUTER_API_KEY",
            "/api/v1/chat/completions",
            V7_0_2,
            [{"tool": {"name": "read", "input": {"path": "/opt/superpowers/skills/brainstorming/SKILL.md"}}}, "OK."],
        ),
        (
            ZAI_PAIR,
            "ZHIPU_API_KEY",
            "/api/paas/v4/chat/completions",
            NONE_ARM,
            ["OK without plugin."],
        ),
    ):
        fake = f"tb-pi-fake-{uuid4().hex[:8]}"
        try:
            run_detached(
                METER_IMAGE,
                name=fake,
                mounts=[(repo_root / "tests", "/tests", "ro")],
                env={"FAKE_REPLIES": json.dumps(replies)},
                command=["python", "/tests/fake_provider.py"],
            )
            _wait_tcp(fake, 9999)
            ctx = RunContext(
                runs_root=tmp_path / f"runs-{pair.slug}-{arm.name}",
                keys={key_name: f"fake-{key_name.lower()}"},
                prices_id=prices_id,
                prices=prices,
                superpowers_repo=SUPERPOWERS_REPO,
                cache_root=tmp_path / "cache",
                upstream_base_override=f"http://{_ip(fake)}:9999",
            )
            planned = PlannedRun("pi-e2e", scenario, arm, pair, 1)
            rec = run_one(planned, ctx)
            assert rec.status == "completed", rec.detail
            assert rec.model_calls >= 1
            assert rec.spend_usd is not None and rec.spend_usd > 0
            assert rec.native_tokens is not None

            _, raw_reqs = exec_in(fake, ["cat", "/tmp/requests.jsonl"])
            reqs = [json.loads(line) for line in raw_reqs.splitlines() if line.strip()]
            assert reqs and reqs[0]["path"].startswith(expected_path)
            assert reqs[0]["body"]["model"] == pair.model
            dump = json.dumps(reqs[0]["body"])
            assert "Read brainstorming skill" in dump
            folder = planned.folder(ctx.runs_root)
            assert (folder / "transcript.md").read_text().strip() != ""
            evs = PiHarness().events(folder)
            if arm is V7_0_2:
                assert "using-superpowers" in dump or "superpowers" in dump.lower()
                assert any(
                    e.kind == "tool" and e.ok and "brainstorming/SKILL.md" in e.text
                    for e in evs
                )
                assert opened_skills(evs) == {"brainstorming"}
            else:
                assert "using-superpowers" not in dump
                assert opened_skills(evs) == set()
        finally:
            remove(fake)

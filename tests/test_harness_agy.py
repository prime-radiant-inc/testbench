import json
import time
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import NONE_ARM, SUPERPOWERS_REPO, V7_0_2

from testbench.batch import Pair, PlannedRun
from testbench.conversation import USER_LINE, Step
from testbench.docker import METER_IMAGE, _client_env, exec_in, remove, run_detached
from testbench.harness import Event, NativeUsage, get_harness
from testbench.harness.agy import AgyHarness
from testbench.harness.common import METER_URL
from testbench.observe import opened_skills
from testbench.run import RunContext, run_one
from testbench.scenario import load_scenario
from testbench.usage import TokenCounts, load_prices

PAIR = Pair("agy", "1.5.13", "gemini-4-neon-high", "high")


def _ip(container: str) -> str:
    import subprocess

    return subprocess.run(
        ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", container],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _wait_tcp(container: str, port: int) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        code, _ = exec_in(container, ["python", "-c", f"import socket; socket.create_connection(('127.0.0.1', {port})).close()"])
        if code == 0:
            return
        time.sleep(0.1)
    raise AssertionError("fake provider did not start listening")


def test_agy_env_passes_docker_client_env_guard_and_omits_stream_json_stdin_on_start_argv():
    h = AgyHarness()
    assert get_harness("agy").name == "agy"
    env = h.env(PAIR)
    _client_env(env)
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "1"
    assert env["GEMINI_API_KEY"] == "placeholder"
    assert env["GOOGLE_GEMINI_BASE_URL"] == METER_URL

    argv = h.start_argv(PAIR, NONE_ARM, "Say hi.")
    assert "--input-format" not in argv
    assert argv[argv.index("--gemini_dir") + 1] == "/run/native/gemini"
    assert argv[argv.index("--settings") + 1] == "/run/native/agy-settings.json"
    assert "--print=Say hi." in argv and "--dangerously-skip-permissions" in argv
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-high"
    assert argv[argv.index("--effort") + 1] == "high"

    ch = h.channel(PAIR, NONE_ARM)
    ch_argv = ch.argv()
    assert "--print" not in " ".join(ch_argv)
    assert ch_argv[ch_argv.index("--input-format") + 1] == "stream-json"
    assert ch_argv[ch_argv.index("--output-format") + 1] == "stream-json"
    assert ch.open("hi") == [{"event": "user", "message": {"content": "hi"}}]
    assert ch.reply("next") == [{"event": "user", "message": {"content": "next"}}]
    assert ch.decline() == []
    assert ch.receive({"event": "init", "conversation_id": "c1"}) == Step()
    assert ch.receive({"event": "result", "result": {"status": "SUCCESS"}}) == Step(
        asks=True, turn_ended=True
    )
    err_step = ch.receive({"event": "result", "result": {"status": "ERROR", "error": "bad request"}})
    assert err_step.failed == "the turn ended in an error: bad request"


def test_agy_events_assembles_active_plus_done_deltas_and_preserves_order(tmp_path):
    h = AgyHarness()
    run_folder = tmp_path / "run"
    child_logs = (
        run_folder / "native/gemini/antigravity-cli/brain/sub-conv/.system_generated/logs"
    )
    child_logs.mkdir(parents=True)
    (child_logs / "transcript.jsonl").write_text(
        json.dumps(
            {
                "type": "PLANNER_RESPONSE",
                "content": "Sub-agent hidden text",
                "tool_calls": [{"name": "read_file", "args": {"Path": "/work/sub.txt"}}],
            }
        )
        + "\n"
    )
    (run_folder / "harness.stdout").write_text(
        "\n".join(
            [
                json.dumps({"type": USER_LINE, "text": "Build it."}),
                json.dumps({"event": "init", "conversation_id": "main-1"}),
                json.dumps(
                    {
                        "event": "step_update",
                        "conversation_id": "main-1",
                        "step_update": {
                            "step_index": 0,
                            "step_type": "agent_response",
                            "state": "ACTIVE",
                            "text_delta": "Hello ",
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "conversation_id": "main-1",
                        "step_update": {
                            "step_index": 0,
                            "step_type": "agent_response",
                            "state": "ACTIVE",
                            "text_delta": "world! ",
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "conversation_id": "main-1",
                        "step_update": {
                            "step_index": 0,
                            "step_type": "agent_response",
                            "state": "DONE",
                            "text_delta": "\n",
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "conversation_id": "main-1",
                        "step_update": {
                            "step_index": 1,
                            "step_type": "subagent",
                            "state": "DONE",
                            "tool_name": "invoke_subagent",
                            "tool_info": {"parameters": {"Role": "Helper"}},
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "conversation_id": "main-1",
                        "step_update": {
                            "step_index": 2,
                            "step_type": "agent_response",
                            "state": "DONE",
                            "text_delta": "Approve?",
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "result",
                        "result": {"status": "SUCCESS", "response": "Hello world!\nApprove?"},
                    }
                ),
                json.dumps({"type": USER_LINE, "text": "Yes."}),
                json.dumps(
                    {"event": "result", "result": {"status": "SUCCESS", "response": "Fallback only."}}
                ),
            ]
        )
        + "\n"
    )
    evs = h.events(run_folder)
    assert [e for e in evs if not e.sub] == [
        Event("user", "", "Build it."),
        Event("message", "", "Hello world!"),
        Event("tool", "invoke_subagent", "Helper", ok=True),
        Event("message", "", "Approve?"),
        Event("user", "", "Yes."),
        Event("message", "", "Fallback only."),
    ]
    assert Event("tool", "read_file", "/work/sub.txt", sub=True, ok=True) in evs
    md = h.transcript_markdown(run_folder)
    assert "**User:** Build it." in md and "**User:** Yes." in md
    assert "Sub-agent hidden text" not in md

    # Brain transcript fallback strips <USER_REQUEST> wrapper when harness.stdout is absent.
    fb_run = tmp_path / "fallback"
    fb_logs = fb_run / "native/gemini/antigravity-cli/brain/c1/.system_generated/logs"
    fb_logs.mkdir(parents=True)
    (fb_logs / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>\nRaw ask\n</USER_REQUEST>"}),
                json.dumps({"type": "PLANNER_RESPONSE", "content": "Reply"}),
            ]
        )
        + "\n"
    )
    assert h.events(fb_run) == [
        Event("user", "", "Raw ask"),
        Event("message", "", "Reply"),
    ]


def test_agy_events_and_brain_transcript_native_usage_ignore_symlinks_and_failed_reads(tmp_path):
    h = AgyHarness()
    run_folder = tmp_path / "run"
    brain = run_folder / "native/gemini/antigravity-cli/brain/conv-1/.system_generated/logs"
    brain.mkdir(parents=True)
    # Two PLANNER_RESPONSE lines + one non-planner CHECKPOINT/GENERIC line.
    (brain / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"type": "USER_INPUT", "content": "hi"}),
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "input_tokens": 1000,
                        "cache_read_tokens": 500,
                        "output_tokens": 50,
                        "tool_calls": [
                            {
                                "name": "view_file",
                                "args": {"AbsolutePath": "/opt/superpowers/skills/brainstorming/SKILL.md"},
                            }
                        ],
                    }
                ),
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "input_tokens": 200,
                        "cache_read_tokens": 1400,
                        "output_tokens": 25,
                        "content": "Done.",
                    }
                ),
                json.dumps({"type": "CHECKPOINT", "input_tokens": 9999, "output_tokens": 9999}),
            ]
        )
        + "\n"
    )
    # Full transcript copy in same directory must not double count.
    (brain / "transcript_full.jsonl").write_text(
        json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 50000, "output_tokens": 5000}) + "\n"
    )
    # Symlinked transcript.jsonl outside must be ignored.
    outside = tmp_path / "outside.jsonl"
    outside.write_text(
        json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 88888, "output_tokens": 8888}) + "\n"
    )
    sym_dir = run_folder / "native/gemini/antigravity-cli/brain/conv-sym/.system_generated/logs"
    sym_dir.mkdir(parents=True)
    (sym_dir / "transcript.jsonl").symlink_to(outside)

    native = h.native_usage(run_folder)
    assert native == NativeUsage(TokenCounts(1200, 1900, 0, 75), spend_usd=None)

    (run_folder / "harness.stdout").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "t1",
                                    "name": "view_file",
                                    "input": {
                                        "AbsolutePath": "/opt/superpowers/skills/brainstorming/SKILL.md"
                                    },
                                },
                                {
                                    "type": "tool_use",
                                    "id": "t2",
                                    "name": "read_file",
                                    "input": {"Path": "/opt/superpowers/skills/missing/SKILL.md"},
                                },
                                {
                                    "type": "tool_use",
                                    "id": "t3",
                                    "name": "run_command",
                                    "input": {"CommandLine": "pytest -q"},
                                },
                                {
                                    "type": "tool_use",
                                    "id": "t4",
                                    "name": "invoke_subagent",
                                    "input": {"Role": "Researcher", "Prompt": "check files"},
                                },
                            ]
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "user",
                        "message": {
                            "content": [
                                {"type": "tool_result", "tool_use_id": "t1", "is_error": False},
                                {"type": "tool_result", "tool_use_id": "t2", "is_error": True},
                            ]
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {"content": [{"type": "text", "text": "Finished."}]},
                    }
                ),
            ]
        )
        + "\n"
    )

    evs = h.events(run_folder)
    assert Event("tool", "view_file", "/opt/superpowers/skills/brainstorming/SKILL.md", ok=True) in evs
    assert Event("tool", "read_file", "/opt/superpowers/skills/missing/SKILL.md", ok=False) in evs
    assert any(e.kind == "tool" and e.name == "run_command" and "pytest -q" in e.text for e in evs)
    assert any(e.kind == "tool" and e.name == "invoke_subagent" for e in evs)
    assert Event("message", "", "Finished.") in evs


def test_agy_events_extracts_edit_paths_regardless_of_parameter_order(tmp_path):
    h = AgyHarness()
    run_folder = tmp_path / "run"
    run_folder.mkdir()
    (run_folder / "harness.stdout").write_text(
        "\n".join([
            json.dumps({
                "event": "step_update",
                "conversation_id": "main",
                "step_update": {
                    "step_index": 0,
                    "step_type": "tool",
                    "state": "DONE",
                    "tool_name": "edit_file",
                    "tool_info": {"parameters": {"Instruction": "update prorate", "TargetFile": "/work/billing/prorate.py"}},
                },
            }),
            json.dumps({
                "event": "step_update",
                "conversation_id": "main",
                "step_update": {
                    "step_index": 1,
                    "step_type": "tool",
                    "state": "DONE",
                    "tool_name": "write_to_file",
                    "tool_info": {"parameters": {"CodeContent": "x = 1", "Overwrite": True, "Path": "auth/tokens.py"}},
                },
            }),
        ])
        + "\n"
    )
    assert h.events(run_folder) == [
        Event("tool", "edit_file", "/work/billing/prorate.py", ok=True),
        Event("tool", "write_to_file", "auth/tokens.py", ok=True),
    ]


@pytest.mark.docker
def test_agy_end_to_end_run_one_against_containerized_fake_provider(tmp_path):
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

    for arm, replies in (
        (NONE_ARM, ["OK without plugin."]),
        (V7_0_2, [{"tool_auto_read": "/opt/superpowers/skills/brainstorming/SKILL.md"}, "OK with plugin."]),
    ):
        fake = f"tb-agy-fake-{uuid4().hex[:8]}"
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
                runs_root=tmp_path / f"runs-{arm.name}",
                keys={"GEMINI_API_KEY": "fake-gemini-key"},
                prices_id=prices_id,
                prices=prices,
                superpowers_repo=SUPERPOWERS_REPO,
                cache_root=tmp_path / "cache",
                upstream_base_override=f"http://{_ip(fake)}:9999",
            )
            planned = PlannedRun("agy-e2e", scenario, arm, PAIR, 1)
            rec = run_one(planned, ctx)
            assert rec.status == "completed", rec.detail
            assert rec.model_calls >= 1
            assert rec.spend_usd is not None and rec.spend_usd > 0
            assert rec.native_tokens is not None

            _, raw_reqs = exec_in(fake, ["cat", "/tmp/requests.jsonl"])
            reqs = [json.loads(line) for line in raw_reqs.splitlines() if line.strip()]
            assert reqs
            assert any("generatecontent" in r["path"].lower() for r in reqs)
            assert all(r["headers"].get("x-goog-api-key") == "<hidden>" for r in reqs)
            assert "key=" not in reqs[0]["path"]
            body_dump = json.dumps(reqs[0]["body"])
            assert "Read brainstorming skill" in body_dump
            folder = planned.folder(ctx.runs_root)
            assert (folder / "transcript.md").read_text().strip() != ""
            evs = AgyHarness().events(folder)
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

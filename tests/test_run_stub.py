import dataclasses
import json
import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import NONE_ARM, exit_code

import testbench.run
from testbench.batch import Arm, Pair, PlannedRun
from testbench.docker import METER_IMAGE, STUB_IMAGE, exec_in, remove, run_detached, stop
from testbench.harness import NativeUsage, SetupFailed
from testbench.harness.claude_code import ClaudeCodeHarness
from testbench.harness.codex import CodexHarness
from testbench.harness.common import METER_URL
from testbench.harness.stub import StubHarness
from testbench.meter_proxy import CALLER_CLOSED_ERROR
from testbench.record import read_record
from testbench.run import (
    METER_STOP_GRACE_S,
    RunContext,
    _read_harness_files,
    agent_mounts,
    container_commands,
    materialize_superpowers,
    remove_tree,
    run_one,
)
from testbench.scenario import load_scenario
from testbench.usage import Price, TokenCounts

HANG_TIME_LIMIT_SECONDS = 5
NORMAL_TIME_LIMIT_SECONDS = 60
# Shorter than the fake provider's slow reply, which ends about three seconds in.
SLOW_REPLY_TIME_LIMIT_SECONDS = 2
CUT_CALL_DETAIL = (
    "the caller's connection closed before the reply ended on 1 call(s), and the meter read the "
    "rest of each reply to learn its usage, so these calls are in the meter's totals and may be "
    "missing from the harness's own")


def make_scenario(root: Path, time_limit_seconds: int):
    folder = root / "stub-scenario"
    (folder / "fixture").mkdir(parents=True)
    (folder / "fixture/README.md").write_text("A tiny fixture.\n")
    (folder / "scenario.toml").write_text(f"time_limit_seconds = {time_limit_seconds}\n")
    (folder / "opening.md").write_text("Write OUTPUT.txt.\n")
    return load_scenario(folder)


def planned_with(root: Path, effort: str, time_limit_seconds: int) -> PlannedRun:
    return PlannedRun(
        batch="stub-smoke",
        scenario=make_scenario(root, time_limit_seconds),
        arm=Arm(name="none", superpowers_commit=None),
        pair=Pair(harness="stub", cli_version="1", model="gpt-6.1-sol", effort=effort),
        repeat=1,
    )


@pytest.fixture
def planned_stub(tmp_path):
    return planned_with(tmp_path / "scenarios", "none", NORMAL_TIME_LIMIT_SECONDS)


@pytest.fixture
def planned_stub_crash(tmp_path):
    return planned_with(tmp_path / "scenarios", "crash", NORMAL_TIME_LIMIT_SECONDS)


@pytest.fixture
def planned_stub_hang(tmp_path):
    return planned_with(tmp_path / "scenarios", "hang", HANG_TIME_LIMIT_SECONDS)


@pytest.fixture
def planned_stub_cut(tmp_path):
    return planned_with(tmp_path / "scenarios", "cut", NORMAL_TIME_LIMIT_SECONDS)


@pytest.fixture
def planned_stub_commit(tmp_path):
    return planned_with(tmp_path / "scenarios", "commit", NORMAL_TIME_LIMIT_SECONDS)


@pytest.fixture
def ctx(tmp_path):
    return RunContext(
        runs_root=tmp_path / "runs",
        keys={"OPENAI_API_KEY": "REAL-KEY-123"},
        prices_id="test-prices",
        prices={"gpt-6.1-sol": Price(2.0, 0.10, 2.5, 10.0)},
        superpowers_repo=None,
        cache_root=tmp_path / "cache",
        upstream_override="http://127.0.0.1:9999",
    )


class ArmChangesDuringTheSession(StubHarness):
    """The stub, with an arm check that passes before the session and fails after it."""

    def __init__(self) -> None:
        super().__init__()
        self.checks = 0

    def check_arm(self, container: str, arm: Arm) -> None:
        self.checks += 1
        if self.checks > 1:
            raise SetupFailed("arm 'none' expects no plugins enabled; enabled plugins: ['x@y']")


def use_harness(monkeypatch: pytest.MonkeyPatch, harness: StubHarness) -> None:
    monkeypatch.setattr(testbench.run, "get_harness", lambda name: harness)


@pytest.mark.docker
def test_arm_that_no_longer_matches_after_the_session_is_setup_failed(planned_stub, ctx,
                                                                      monkeypatch):
    harness = ArmChangesDuringTheSession()
    use_harness(monkeypatch, harness)
    record = run_one(planned_stub, ctx)
    assert harness.checks == 2
    assert (record.status, record.ended) == ("setup_failed", "harness_exit")
    assert record.detail.startswith("the arm no longer matched after the session: ")
    assert "enabled plugins: ['x@y']" in record.detail
    assert record.model_calls == 1 and record.spend_usd is not None


@pytest.mark.docker
def test_timed_out_run_is_not_checked_again(planned_stub_hang, ctx, monkeypatch):
    harness = ArmChangesDuringTheSession()
    use_harness(monkeypatch, harness)
    record = run_one(planned_stub_hang, ctx)
    assert harness.checks == 1 and record.status == "timed_out"


class ArmNeverMatches(StubHarness):
    """The stub, with an arm check that always fails."""

    def check_arm(self, container: str, arm: Arm) -> None:
        raise SetupFailed("arm 'none' expects no plugins enabled; enabled plugins: ['x@y']")


@pytest.mark.docker
def test_arm_that_does_not_match_before_the_session_is_setup_failed(planned_stub, ctx,
                                                                    monkeypatch):
    use_harness(monkeypatch, ArmNeverMatches())
    record = run_one(planned_stub, ctx)
    folder = planned_stub.folder(ctx.runs_root)
    assert (record.status, record.ended) == ("setup_failed", "broke")
    assert record.detail == "arm 'none' expects no plugins enabled; enabled plugins: ['x@y']"
    assert record.model_calls == 0 and record.harness_seconds == 0.0
    assert not (folder / "harness.stdout").exists()
    assert read_record(folder) == record


class ReportsItsOwnUsage(StubHarness):
    """The stub, reporting usage of its own that differs from the meter's by 1,000 tokens."""

    def native_usage(self, run_folder: Path) -> NativeUsage | None:
        return NativeUsage(TokenCounts(3, 0, 13000, 75), spend_usd=0.04)


@pytest.mark.docker
def test_harness_usage_is_recorded_beside_the_meters(planned_stub, ctx, monkeypatch):
    use_harness(monkeypatch, ReportsItsOwnUsage())
    record = run_one(planned_stub, ctx)
    assert record.status == "completed"
    assert record.native_tokens == {"uncached_input": 3, "cache_read": 0, "cache_write": 13000,
                                    "output": 75}
    assert record.native_spend_usd == 0.04
    assert record.meter_minus_native_tokens == 1000


class UnreadableHarnessFiles(StubHarness):
    """The stub, with its own usage and transcript failing to read."""

    def native_usage(self, run_folder: Path) -> NativeUsage | None:
        raise ValueError("usage field 'input_tokens' is not an integer: 'n/a'")

    def transcript_markdown(self, run_folder: Path) -> str:
        raise KeyError("text")


@pytest.mark.docker
def test_unreadable_harness_files_leave_the_run_and_its_meter_totals_alone(planned_stub, ctx,
                                                                           monkeypatch):
    use_harness(monkeypatch, UnreadableHarnessFiles())
    record = run_one(planned_stub, ctx)
    folder = planned_stub.folder(ctx.runs_root)
    assert (record.status, record.ended) == ("completed", "harness_exit")
    assert record.native_tokens is None and record.meter_minus_native_tokens is None
    assert record.tokens == {"uncached_input": 3, "cache_read": 0, "cache_write": 14000,
                             "output": 75}
    assert record.spend_usd is not None
    assert "the harness's own usage could not be read: usage field 'input_tokens'" in record.detail
    assert "the transcript could not be written: 'text'" in record.detail
    assert "could not be written" in (folder / "transcript.md").read_text()


@pytest.mark.parametrize("harness", [ClaudeCodeHarness(), CodexHarness()],
                         ids=["claude-code", "codex"])
def test_a_run_that_left_no_output_stream_says_its_transcript_could_not_be_written(tmp_path,
                                                                                    harness):
    # A run that failed before its session has no harness.stdout; its run folder still gets a
    # transcript.md, and the reason goes in the detail rather than failing the run.
    native, detail = _read_harness_files(harness, tmp_path)
    assert native is None
    assert detail.startswith("the transcript could not be written: ")
    assert "harness.stdout" in detail
    assert "could not be written" in (tmp_path / "transcript.md").read_text()


class ListsTheRunFolder(StubHarness):
    """The stub agent, then a listing of what the agent can see of the run folder."""

    def start_argv(self, pair: Pair, arm: Arm, opening: str) -> list[str]:
        return ["sh", "-c", "stub-agent > /dev/null && echo listing: && ls -a /run /run/native"
                " && test ! -e /run/meter.jsonl && echo meter-log-hidden"]


@pytest.mark.docker
def test_agent_sees_only_native_of_its_run_folder(planned_stub, ctx, monkeypatch):
    use_harness(monkeypatch, ListsTheRunFolder())
    record = run_one(planned_stub, ctx)
    folder = planned_stub.folder(ctx.runs_root)
    assert record.status == "completed" and record.model_calls == 1
    listing = (folder / "harness.stdout").read_text().split("listing:", 1)[1]
    assert "meter-log-hidden" in listing and "native" in listing
    assert (folder / "meter.jsonl").stat().st_size > 0
    for hidden in ("meter.jsonl", "harness.stdout", "harness.stderr", "workspace"):
        assert hidden not in listing


@pytest.mark.docker
def test_stub_run_completes_with_usage_and_files(planned_stub, ctx):
    record = run_one(planned_stub, ctx)
    folder = planned_stub.folder(ctx.runs_root)
    assert record.status == "completed" and record.ended == "harness_exit"
    assert record.model_calls == 1 and record.unknown_usage_calls == 0
    assert record.tokens == {"uncached_input": 3, "cache_read": 0, "cache_write": 14000,
                             "output": 75}
    assert record.spend_usd == pytest.approx(3 * 2.0e-6 + 14000 * 2.5e-6 + 75 * 10e-6)
    assert (folder / "workspace/OUTPUT.txt").read_text().strip() == "done"
    assert "OUTPUT.txt" in (folder / "workspace.diff").read_text()
    assert read_record(folder) == record


@pytest.mark.docker
def test_real_key_never_reaches_run_folder(planned_stub, ctx):
    run_one(planned_stub, ctx)
    folder = planned_stub.folder(ctx.runs_root)
    leaked = [p for p in folder.rglob("*") if p.is_file() and b"REAL-KEY-123" in p.read_bytes()]
    assert leaked == []
    assert "OPENAI_API_KEY=placeholder" in (folder / "harness.stdout").read_text()


@pytest.mark.docker
def test_harness_crash_still_writes_record(planned_stub_crash, ctx):
    record = run_one(planned_stub_crash, ctx)
    assert record.status == "harness_error" and record.model_calls == 1


@pytest.mark.docker
def test_time_limit_ends_run(planned_stub_hang, ctx):
    record = run_one(planned_stub_hang, ctx)
    assert (record.status, record.ended) == ("timed_out", "time_limit")


@pytest.mark.docker
def test_time_limit_detail_says_how_a_call_in_flight_is_counted(planned_stub_hang, ctx):
    record = run_one(planned_stub_hang, ctx)
    assert record.status == "timed_out"
    assert ("the session was stopped at the time limit; a model call in flight then is counted "
            "if the provider finished it within a minute of the stop, and otherwise shows as a "
            "call with unknown usage") in record.detail


def meter_lines(folder: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in (folder / "meter.jsonl").read_text().splitlines()]


@pytest.mark.docker
def test_call_in_flight_at_the_time_limit_keeps_its_line(planned_stub_hang, ctx):
    record = run_one(planned_stub_hang, ctx)
    (line,) = meter_lines(planned_stub_hang.folder(ctx.runs_root))
    assert (record.status, record.ended) == ("timed_out", "time_limit")
    assert line["path"] == "/stall/v1/responses" and line["status"] == 200
    # The stub's fake provider runs in the agent's container and dies with it, so this call
    # never finishes; a real provider would go on, and the meter would read its usage.
    assert line["usage"] is None and record.unknown_usage_calls == 1
    assert "spend is unknown: 1 call(s) had unknown usage" in record.detail


@pytest.mark.docker
def test_call_the_harness_hung_up_on_is_counted_with_its_usage(planned_stub_cut, ctx):
    record = run_one(planned_stub_cut, ctx)
    (line,) = meter_lines(planned_stub_cut.folder(ctx.runs_root))
    assert (record.status, record.ended) == ("completed", "harness_exit")
    assert line["error"] == CALLER_CLOSED_ERROR and line["usage"] is not None
    assert record.model_calls == 1 and record.unknown_usage_calls == 0
    assert record.tokens == {"uncached_input": 3, "cache_read": 0, "cache_write": 14000,
                             "output": 75}
    assert record.spend_usd is not None
    assert record.detail == CUT_CALL_DETAIL


@pytest.mark.docker
def test_meter_finishes_a_reply_still_coming_when_a_run_hits_its_time_limit(tmp_path, ctx):
    """The fake provider has a container and network of its own, so, as a real provider does,
    it outlives the agent and finishes the reply after the session has been stopped."""
    provider = f"tb-test-{uuid4().hex[:8]}-provider"
    planned = planned_with(tmp_path / "scenarios", "hang-slow", SLOW_REPLY_TIME_LIMIT_SECONDS)
    try:
        run_detached(STUB_IMAGE, name=provider, mounts=[], env={"STUB_UPSTREAM_HOST": "0.0.0.0"},
                     command=["stub-upstream"])
        wait_until_listening(provider, 9999)
        upstream = f"http://{ip_address(provider)}:9999"
        record = run_one(planned, dataclasses.replace(ctx, upstream_override=upstream))
    finally:
        remove(provider)
    (line,) = meter_lines(planned.folder(ctx.runs_root))
    assert (record.status, record.ended) == ("timed_out", "time_limit")
    assert line["error"] == CALLER_CLOSED_ERROR and line["usage"] is not None
    assert record.unknown_usage_calls == 0 and record.spend_usd is not None
    assert CUT_CALL_DETAIL in record.detail


def ip_address(container: str) -> str:
    return subprocess.run(
        ["docker", "inspect", "--format",
         "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", container],
        capture_output=True, text=True, check=True).stdout.strip()


def wait_for_output(container: str, text: str) -> None:
    deadline = time.monotonic() + 20
    while text not in subprocess.run(["docker", "logs", container], capture_output=True,
                                     text=True).stdout:
        assert time.monotonic() < deadline, f"{container} did not print {text!r}"
        time.sleep(0.1)


def wait_until_listening(container: str, port: int) -> None:
    probe = ["bash", "-c", f"until (exec 3<>/dev/tcp/127.0.0.1/{port}) 2>/dev/null; "
             "do sleep 0.1; done"]
    assert exec_in(container, probe, timeout=20)[0] == 0


@pytest.mark.docker
def test_stopped_meter_finishes_a_reply_it_is_reading_when_the_agent_is_removed(tmp_path):
    """The end of a run, arranged by hand so the fake provider outlives the agent and is
    reached over the network, as a real provider is: the meter owns its network, the agent
    joins it, and the provider has a container and network of its own."""
    names = {role: f"tb-test-{uuid4().hex[:8]}-{role}" for role in ("meter", "provider", "agent")}
    try:
        run_detached(STUB_IMAGE, name=names["provider"], mounts=[],
                     env={"STUB_UPSTREAM_HOST": "0.0.0.0"}, command=["stub-upstream"])
        wait_until_listening(names["provider"], 9999)
        run_detached(METER_IMAGE, name=names["meter"], mounts=[(tmp_path, "/run", "rw")],
                     env={"METER_UPSTREAM": f"http://{ip_address(names['provider'])}:9999",
                          "METER_PROVIDER": "openai", "METER_KEY": "REAL-KEY-123",
                          "METER_LOG": "/run/meter.jsonl"},
                     command=container_commands(NORMAL_TIME_LIMIT_SECONDS)[1])
        wait_until_listening(names["meter"], 8787)
        run_detached(STUB_IMAGE, name=names["agent"], mounts=[],
                     env={"STUB_PROXY_URL": METER_URL, "STUB_MODE": "hang-slow"},
                     network=f"container:{names['meter']}", command=["stub-agent"])
        wait_for_output(names["agent"], "in call")
        remove(names["agent"])
        started = time.monotonic()
        stop(names["meter"], METER_STOP_GRACE_S)
        assert time.monotonic() - started < METER_STOP_GRACE_S
        assert exit_code(names["meter"]) == "0"
        (line,) = meter_lines(tmp_path)
        assert line["error"] == CALLER_CLOSED_ERROR and line["usage"] is not None
    finally:
        for name in names.values():
            remove(name)


@pytest.mark.docker
def test_diff_includes_what_the_agent_committed(planned_stub_commit, ctx):
    record = run_one(planned_stub_commit, ctx)
    folder = planned_stub_commit.folder(ctx.runs_root)
    assert record.status == "completed"
    assert "OUTPUT.txt" in (folder / "workspace.diff").read_text()


@pytest.mark.docker
def test_no_containers_left_behind(planned_stub, ctx):
    run_one(planned_stub, ctx)
    names = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"],
                           capture_output=True, text=True).stdout
    assert "tb-" not in names


@pytest.mark.docker
def test_partial_folder_is_redone(planned_stub, ctx):
    folder = planned_stub.folder(ctx.runs_root)
    folder.mkdir(parents=True)
    (folder / "junk.txt").write_text("left over")
    run_one(planned_stub, ctx)
    assert not (folder / "junk.txt").exists() and (folder / "run.json").exists()


@pytest.mark.docker
def test_partial_folder_with_a_read_only_folder_is_redone(planned_stub, ctx):
    folder = planned_stub.folder(ctx.runs_root)
    locked = folder / "workspace/locked"
    locked.mkdir(parents=True)
    (locked / "file.txt").write_text("left by the agent")
    locked.chmod(0o555)
    try:
        record = run_one(planned_stub, ctx)
    finally:
        if locked.exists():
            locked.chmod(0o755)
    assert record.status == "completed" and not locked.exists()


@pytest.mark.parametrize("mode", [0o555, 0o300, 0o000])
def test_remove_tree_removes_folders_the_agent_locked(tmp_path, mode):
    tree = tmp_path / "run"
    locked = tree / "workspace/outer/locked"
    (locked / "inner").mkdir(parents=True)
    (locked / "inner/file.txt").write_text("left by the agent")
    (locked / "file.txt").write_text("left by the agent")
    locked.chmod(mode)
    (tree / "workspace/outer").chmod(mode)
    try:
        remove_tree(tree)
    finally:
        for folder in (tree / "workspace/outer", locked):
            if folder.exists():
                folder.chmod(0o755)
    assert not tree.exists()


def test_remove_tree_leaves_what_a_link_points_to_alone(tmp_path):
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "file.txt").write_text("not the agent's")
    outside.chmod(0o500)
    tree = tmp_path / "run"
    locked = tree / "workspace/locked"
    locked.mkdir(parents=True)
    os.symlink(outside, locked / "link")
    os.symlink(outside / "file.txt", locked / "file-link")
    locked.chmod(0o000)
    try:
        before = outside.stat().st_mode
        remove_tree(tree)
        assert not tree.exists()
        assert outside.stat().st_mode == before
        assert sorted(p.name for p in outside.iterdir()) == ["file.txt", "sub"]
        assert (outside / "file.txt").read_text() == "not the agent's"
    finally:
        outside.chmod(0o755)
        if locked.exists():
            locked.chmod(0o755)


@pytest.mark.docker
def test_unpriced_model_leaves_spend_unknown_and_the_detail_to_the_readout(planned_stub, ctx):
    # The readout prices runs with the table of its day, so a missing price is its to report.
    record = run_one(planned_stub, dataclasses.replace(ctx, prices={}))
    assert record.status == "completed" and record.spend_usd is None
    assert record.detail == ""


@pytest.mark.docker
def test_meter_that_fails_to_start_leaves_nothing_behind(planned_stub, ctx, monkeypatch):
    started_images = []

    def record_and_run(image, **kwargs):
        started_images.append(image)
        return run_detached(image, **kwargs)

    monkeypatch.setattr(testbench.run, "METER_IMAGE", "testbench/no-such-image:0")
    monkeypatch.setattr(testbench.run, "run_detached", record_and_run)
    record = run_one(planned_stub, ctx)
    assert (record.status, record.ended) == ("infra_error", "broke")
    assert started_images == ["testbench/no-such-image:0"]
    names = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"],
                           capture_output=True, text=True).stdout
    assert "tb-" not in names


@pytest.mark.docker
def test_missing_key_is_infra_error_with_a_record(planned_stub, ctx):
    record = run_one(planned_stub, dataclasses.replace(ctx, keys={}))
    assert (record.status, record.ended) == ("infra_error", "broke")
    assert "OPENAI_API_KEY" in record.detail
    assert read_record(planned_stub.folder(ctx.runs_root)) == record


def test_materialize_exports_a_commit_once(tmp_path):
    repo = tmp_path / "src"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "skills").mkdir()
    (repo / "skills/a.md").write_text("one")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "c"], check=True)
    commit = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    out = materialize_superpowers(commit, repo, tmp_path / "cache")
    assert out == tmp_path / "cache" / commit and (out / "skills/a.md").read_text() == "one"
    (out / "marker").write_text("kept")
    assert (materialize_superpowers(commit, repo, tmp_path / "cache") / "marker").exists()


def make_repo_with_one_commit(repo: Path) -> str:
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.md").write_text("one")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "c"], check=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def test_materialize_returns_an_export_another_run_finished_first(tmp_path, monkeypatch):
    repo = tmp_path / "src"
    commit = make_repo_with_one_commit(repo)
    cache = tmp_path / "cache"
    real_run = subprocess.run

    def run_then_finish_the_other_export(*args, **kwargs):
        completed = real_run(*args, **kwargs)
        (cache / commit).mkdir(parents=True, exist_ok=True)
        (cache / commit / "a.md").write_text("one")
        return completed

    monkeypatch.setattr(subprocess, "run", run_then_finish_the_other_export)
    out = materialize_superpowers(commit, repo, cache)
    assert out == cache / commit and (out / "a.md").read_text() == "one"
    assert sorted(p.name for p in cache.iterdir()) == [commit]


def test_agent_and_meter_end_themselves_fifteen_minutes_after_the_time_limit():
    agent, meter = container_commands(1800)
    assert agent == ["sleep", "2700"]
    assert meter == ["timeout", "2700", "python", "/meter_proxy.py"]


def test_agent_mounts_are_absolute_for_a_relative_runs_root(planned_stub, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    folder = planned_stub.folder(Path("runs"))
    mounts = agent_mounts(folder, Path("cache") / ("0" * 40))
    assert [m[1] for m in mounts] == ["/run/native", "/work", "/opt/superpowers"]
    assert all(m[0].is_absolute() for m in mounts)
    assert mounts[0][0] == tmp_path / folder / "native"


def test_the_stub_harness_holds_no_conversations():
    with pytest.raises(SetupFailed, match="holds no conversations"):
        StubHarness().channel(Pair("stub", "1", "m", "e"), NONE_ARM)


def test_safe_native_files_skips_symlinks_and_fifos(tmp_path):
    import os

    from testbench.harness.common import json_lines, safe_native_files

    native = tmp_path / "native"
    sub = native / "sub"
    sub.mkdir(parents=True)
    real_file = sub / "rollout-1.jsonl"
    real_file.write_text('{"a":1}\n')
    outside = tmp_path / "secret.jsonl"
    outside.write_text('{"secret":true}\n')
    (sub / "rollout-sym.jsonl").symlink_to(outside)
    sym_dir = tmp_path / "symdir"
    sym_dir.mkdir()
    (sym_dir / "rollout-in-symdir.jsonl").write_text('{"bad":true}\n')
    (native / "linked_dir").symlink_to(sym_dir)
    os.mkfifo(sub / "rollout-fifo.jsonl")

    found = safe_native_files(native, "rollout-*.jsonl")
    assert found == [real_file]
    assert list(json_lines(sub / "rollout-sym.jsonl")) == []
    assert list(json_lines(sub / "rollout-fifo.jsonl")) == []
    assert list(json_lines(real_file)) == [{"a": 1}]


@pytest.mark.docker
def test_codex_and_claude_install_dirty_worktree_export_and_stub_smoke_batch_passes_in_docker(
    tmp_path,
):
    from conftest import SUPERPOWERS_REPO

    from testbench.batch import stage_worktree
    from testbench.cli import main as cli_main

    if not SUPERPOWERS_REPO.is_dir():
        pytest.skip(f"the Superpowers repository is not at {SUPERPOWERS_REPO}")

    # Clone superpowers repo to tmp_path and make a dirty worktree edit + private file.
    sp_copy = tmp_path / "sp"
    subprocess.run(["git", "clone", "-q", str(SUPERPOWERS_REPO), str(sp_copy)], check=True)
    subprocess.run(
        ["git", "-C", str(sp_copy), "checkout", "-q", "22f0b463e7a5e579904dd6211a520321035526f7"],
        check=True,
    )
    marker = "WORKTREE_MARKER_XYZ_42"
    using_skill = sp_copy / "skills/using-superpowers/SKILL.md"
    using_skill.write_text(using_skill.read_text() + f"\n{marker}\n")
    (sp_copy / ".private-journal").mkdir(exist_ok=True)
    (sp_copy / ".private-journal/secret.txt").write_text("DO_NOT_COPY\n")

    pin, staged = stage_worktree(sp_copy, tmp_path / "cache")
    assert marker in (staged / "skills/using-superpowers/SKILL.md").read_text()
    assert not (staged / ".private-journal").exists()
    dirty_arm = Arm(name="dirty", superpowers_commit=None, superpowers_worktree=str(sp_copy))

    for harness, version, model in (
        ("codex", "0.166.0", "gpt-6.1-sol"),
        ("claude-code", "2.1.321", "claude-opus-5-5"),
    ):
        h = CodexHarness() if harness == "codex" else ClaudeCodeHarness()
        pair = Pair(harness, version, model, "high")
        folder = tmp_path / f"run-{harness}"
        (folder / "native").mkdir(parents=True)
        (folder / "workspace").mkdir()
        name = f"tb-wt-{uuid4().hex[:8]}"
        cname = run_detached(
            h.image(pair),
            name=name,
            mounts=agent_mounts(folder, staged),
            env=h.env(pair),
            network="none",
        )
        try:
            h.install_arm(cname, dirty_arm)
            h.check_arm(cname, dirty_arm)
        finally:
            remove(cname)

    # Also rehearse batches/stub-smoke.toml through `cli.main(["run", ...])`.
    smoke_runs = tmp_path / "smoke-runs"
    rc = cli_main(
        [
            "run",
            str(Path(__file__).resolve().parent.parent / "batches/stub-smoke.toml"),
            "--runs-root",
            str(smoke_runs),
            "--cache-root",
            str(tmp_path / "cache"),
        ]
    )
    assert rc == 0

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import SCENARIOS_ROOT, make_record

import testbench.grade
import testbench.handin
from testbench.batch import Arm, Pair, PlannedRun
from testbench.conversation import Step, User, hold_conversation
from testbench.grade import FIRST_GRADE_FOLDER, grade_run
from testbench.handin import (
    FIRST_HANDIN_TAR,
    FirstHandin,
    archive_stopped_workspace,
    should_capture_first_handin,
)
from testbench.harness.codex import CodexChannel
from testbench.record import write_record
from testbench.scenario import load_scenario
from tests.test_conversation import ToyChannel


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def test_eligibility_skips_one_shot_graded_scenarios_and_enables_multi_turn(tmp_path):
    one_shot = load_scenario(SCENARIOS_ROOT / "execute-supplied-plan")
    assert not should_capture_first_handin(one_shot)

    open_plan = load_scenario(SCENARIOS_ROOT / "change-plan-open")
    assert should_capture_first_handin(open_plan)

    ungraded_chat = load_scenario(SCENARIOS_ROOT / "talk-react-todo")
    assert not should_capture_first_handin(ungraded_chat)

    scripted_dir = tmp_path / "scripted-graded"
    scripted_dir.mkdir()
    (scripted_dir / "opening.md").write_text("Fix it.\n")
    (scripted_dir / "user.toml").write_text('replies = ["Go ahead."]\n')
    (scripted_dir / "scenario.toml").write_text(
        'time_limit_seconds = 60\n[checks]\nimage = "python:3.11-slim-bookworm"\n'
        'command = ["true"]\n'
    )
    assert should_capture_first_handin(load_scenario(scripted_dir))


def test_ignored_git_worktree_setup_pauses_then_captures_on_worktree_edit_and_records_error_on_failed_capture(
    tmp_path, monkeypatch,
):
    work = tmp_path / "work"
    work.mkdir()
    (work / "src").mkdir()
    (work / "src/App.tsx").write_text("export const App = () => 1;\n")
    _git(work, "init", "-q")
    _git(work, "config", "user.name", "Eval Agent")
    _git(work, "config", "user.email", "eval@example.invalid")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "fixture")
    fixture_commit = _git(work, "rev-parse", "HEAD").strip()

    run_folder = tmp_path / "run"
    run_folder.mkdir()

    def local_exec(
        container: str,
        argv: list[str],
        *,
        env: object = None,
        workdir: str | None = None,
        timeout: float | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
    ) -> tuple[int, str]:
        replaced = [str(work) if a == "/work" else a for a in argv]
        cwd = work if workdir == "/work" else None
        if stdout_path is not None:
            with open(stdout_path, "wb") as out:
                done = subprocess.run(replaced, cwd=cwd, stdout=out, stderr=subprocess.PIPE)
            return done.returncode, ""
        done = subprocess.run(replaced, cwd=cwd, capture_output=True, text=True)
        return done.returncode, done.stdout

    monkeypatch.setattr(testbench.handin, "exec_in", local_exec)

    cap = FirstHandin("agent-1", fixture_commit, run_folder)

    # Pause 1: adding .worktrees/ to .gitignore and creating an untouched git worktree does NOT capture yet.
    (work / ".gitignore").write_text(".worktrees/\n")
    _git(work, "worktree", "add", "-q", "-b", "feat", str(work / ".worktrees/feat"), fixture_commit)
    cap.on_idle_pause(1)
    assert cap.turn is None
    assert not (run_folder / FIRST_HANDIN_TAR).exists()

    # Pause 2: editing inside the ignored worktree DOES trigger capture once.
    wt_file = work / ".worktrees/feat/src/App.tsx"
    wt_file.write_text("export const App = () => 2;\n")
    cap.on_idle_pause(2)
    assert cap.turn == 2
    tar_path = run_folder / FIRST_HANDIN_TAR
    assert tar_path.is_file()

    # Pause 3: later edits must NOT overwrite first-hand-in.tar.
    wt_file.write_text("export const App = () => 3;\n")
    cap.on_idle_pause(3)
    assert cap.turn == 2
    with tarfile.open(tar_path) as tf:
        names = {n.removeprefix("./") for n in tf.getnames()}
        assert ".worktrees/feat/src/App.tsx" in names
        assert not any(n == ".git" or n.startswith(".git/") for n in names)
        member = next(m for m in tf.getmembers() if m.name.endswith(".worktrees/feat/src/App.tsx"))
        f = tf.extractfile(member)
        assert f is not None and f.read().decode() == "export const App = () => 2;\n"

    # Qualifying capture failure records first_handin_error and refuses fallback overwrite.
    run2 = tmp_path / "run2"
    run2.mkdir()
    calls = {"tar": 0}

    def failing_tar_exec(
        container: str,
        argv: list[str],
        *,
        stdout_path: Path | None = None,
        **kwargs: object,
    ) -> tuple[int, str]:
        if stdout_path is not None:
            calls["tar"] += 1
            stdout_path.write_bytes(b"corrupt-partial")
            return 2, ""
        return local_exec(container, list(argv), **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(testbench.handin, "exec_in", failing_tar_exec)
    cap2 = FirstHandin("agent-1", fixture_commit, run2)
    cap2.on_idle_pause(1)
    assert cap2.turn is None
    assert cap2.error is not None
    assert not (run2 / FIRST_HANDIN_TAR).exists()
    assert not (run2 / (FIRST_HANDIN_TAR + ".part")).exists()
    # A later pause does not retry after qualifying capture error.
    cap2.on_idle_pause(2)
    assert calls["tar"] == 1


def test_codex_idle_end_during_async_user_reply_fires_on_idle_pause(tmp_path):
    class AsyncIdleChannel(ToyChannel):
        def __init__(self) -> None:
            self.awaiting_turn_id: int | None = 1

        def receive(self, line: dict[str, Any]) -> Step:
            if line.get("async_ask"):
                return Step(asks=True)
            if line.get("turn") == "end":
                if self.awaiting_turn_id != line.get("tid", 1):
                    return Step()
                return Step(asks=True, turn_ended=True)
            return super().receive(line)

        def reply(self, text: str) -> list[dict[str, Any]]:
            self.awaiting_turn_id = 2
            return super().reply(text)

        def idle_end_during_reply(self, line: dict[str, Any]) -> bool:
            return line.get("turn") == "end" and line.get("tid", 1) == self.awaiting_turn_id

    proc_script = tmp_path / "async_proc.py"
    proc_script.write_text(
        """
import json, sys, time
sys.stdin.readline()
print(json.dumps({"async_ask": True}), flush=True)
time.sleep(0.05)
print(json.dumps({"turn": "end", "tid": 1}), flush=True)
sys.stdin.readline()
print(json.dumps({"turn": "end", "tid": 2}), flush=True)
sys.stdin.read()
"""
    )
    proc = subprocess.Popen(
        [sys.executable, str(proc_script)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    pauses: list[int] = []

    class CountingUser(User):
        def __init__(self) -> None:
            self.n = 0

        def reply(self, said: str) -> str | None:
            self.n += 1
            time.sleep(0.2)
            return "Go on" if self.n == 1 else None

    try:
        hold_conversation(
            proc,
            AsyncIdleChannel(),
            "hello",
            CountingUser(),
            time_limit_seconds=10,
            stdout_path=tmp_path / "out.jsonl",
            on_idle_pause=lambda turn: pauses.append(turn),
        )
    finally:
        proc.kill()
        proc.wait()

    # Fired once for turn/completed arriving during async reply, and once for final turn/completed.
    assert pauses == [1, 2]
    ch = CodexChannel(Pair("codex", "0.166.0", "gpt-6.1-sol", "high"))
    ch._thread = "t1"
    assert ch.idle_end_during_reply(
        {"method": "turn/completed", "params": {"threadId": "t1", "turn": {"status": "completed"}}}
    )


def test_validate_tar_members_rejects_dotdot_leading_slash_device_and_escaping_symlink(
    tmp_path, monkeypatch,
):
    scenario = load_scenario(SCENARIOS_ROOT / "change-plan-open")

    # Mock _run_checks for final workspace so test stays 100% offline.
    def make_tar(tar_path: Path, build: Any) -> None:
        with tarfile.open(tar_path, "w") as tf:
            build(tf)
    monkeypatch.setattr(
        testbench.grade,
        "_run_checks",
        lambda ws, sc, **kw: (testbench.grade.parse_checks_output('{"passed": 5, "total": 5}\n', 0), "", None),
    )

    def case(build: Any) -> str:
        run_folder = tmp_path / f"run-{os.urandom(4).hex()}"
        (run_folder / "workspace").mkdir(parents=True)
        make_tar(run_folder / FIRST_HANDIN_TAR, build)
        grade_run(run_folder, scenario)
        saved = json.loads((run_folder / FIRST_GRADE_FOLDER / "grade.json").read_text())
        return str(saved["status"])

    def add_abs(tf: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("/etc/passwd")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))

    def add_dotdot(tf: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("a/../../escape")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))

    def add_symlink(tf: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "../../host"
        tf.addfile(info)

    def add_fifo(tf: tarfile.TarFile) -> None:
        info = tarfile.TarInfo("pipe")
        info.type = tarfile.FIFOTYPE
        tf.addfile(info)

    assert case(add_abs) == "could_not_grade"
    assert case(add_dotdot) == "could_not_grade"
    assert case(add_symlink) == "could_not_grade"
    assert case(add_fifo) == "could_not_grade"


@pytest.mark.docker
def test_grade_run_scores_distinct_first_and_final_workspaces_and_preserves_subsecond_mtime_in_docker(
    tmp_path,
):
    scenario = load_scenario(SCENARIOS_ROOT / "change-plan-open")
    run_folder = tmp_path / "run"
    ws = run_folder / "workspace"
    shutil_src = SCENARIOS_ROOT / "_shared/change-plan"

    shutil.copytree(shutil_src / "fixture", ws)
    # Put 1/5 workspace in a staging copy, plus two copies of same file differing by 100ms mtime_ns.
    first_src = tmp_path / "first_src"
    shutil.copytree(shutil_src / "fixture", first_src)
    (first_src / "copy_a.txt").write_text("a")
    os.utime(first_src / "copy_a.txt", ns=(1_700_000_000_100_000_000, 1_700_000_000_100_000_000))
    (first_src / "copy_b.txt").write_text("b")
    os.utime(first_src / "copy_b.txt", ns=(1_700_000_000_300_000_000, 1_700_000_000_300_000_000))

    err = archive_stopped_workspace("python:3.11-slim-bookworm", first_src, run_folder)
    assert err == ""

    # Check subsecond mtime preserved inside PAX archive and extracted within float64 ULP (<1us).
    with tarfile.open(run_folder / FIRST_HANDIN_TAR) as tf:
        pax_mtimes = {
            m.name.lstrip("./"): m.pax_headers.get("mtime", "")
            for m in tf.getmembers()
            if m.name.endswith(("copy_a.txt", "copy_b.txt"))
        }
        assert pax_mtimes["copy_a.txt"].startswith("1700000000.1")
        assert pax_mtimes["copy_b.txt"].startswith("1700000000.3")
        extracted = tmp_path / "extracted"
        extracted.mkdir()
        tf.extractall(extracted, filter="data")
        a_ns = (extracted / "copy_a.txt").stat().st_mtime_ns
        b_ns = (extracted / "copy_b.txt").stat().st_mtime_ns
        assert abs(a_ns - 1_700_000_000_100_000_000) < 1_000
        assert abs(b_ns - 1_700_000_000_300_000_000) < 1_000
        assert b_ns - a_ns > 199_000_000

    # Make final workspace pass 5/5.
    shutil.copytree(shutil_src / "controls/correct", ws, dirs_exist_ok=True)
    planned = PlannedRun(
        "b",
        scenario,
        Arm("none", None),
        Pair("codex", "0.166.0", "gpt-6.1-sol", "high"),
        1,
    )
    write_record(run_folder, make_record(planned))
    final_grade = grade_run(run_folder, scenario)
    first_grade = json.loads((run_folder / FIRST_GRADE_FOLDER / "grade.json").read_text())
    assert (final_grade.status, final_grade.passed, final_grade.total) == ("graded", 5, 5)
    assert (first_grade["status"], first_grade["passed"], first_grade["total"]) == ("graded", 1, 5)


def test_unignored_nested_claude_worktree_pauses_then_captures_depth3_edit(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    (work / "main.go").write_text("package main\n")
    _git(work, "init", "-q")
    _git(work, "config", "user.name", "Eval Agent")
    _git(work, "config", "user.email", "eval@example.invalid")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "fixture")
    fixture_commit = _git(work, "rev-parse", "HEAD").strip()

    run_folder = tmp_path / "run"
    run_folder.mkdir()

    def local_exec(
        container: str,
        argv: list[str],
        *,
        env: object = None,
        workdir: str | None = None,
        timeout: float | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
    ) -> tuple[int, str]:
        replaced = [str(work) if a == "/work" else a for a in argv]
        cwd = work if workdir == "/work" else None
        if stdout_path is not None:
            with open(stdout_path, "wb") as out:
                done = subprocess.run(replaced, cwd=cwd, stdout=out, stderr=subprocess.PIPE)
            return done.returncode, ""
        done = subprocess.run(replaced, cwd=cwd, capture_output=True, text=True)
        return done.returncode, done.stdout

    monkeypatch.setattr(testbench.handin, "exec_in", local_exec)

    cap = FirstHandin("agent-1", fixture_commit, run_folder)
    nested = work / ".claude/worktrees/feat/cli"
    nested.parent.mkdir(parents=True)
    _git(work, "worktree", "add", "-q", "-b", "feat/cli", str(nested), fixture_commit)

    # Pause 1: unignored clean .claude/worktrees/feat/cli must NOT trigger capture yet.
    cap.on_idle_pause(1)
    assert cap.turn is None
    assert not (run_folder / FIRST_HANDIN_TAR).exists()

    # Pause 2: editing inside depth-3 .claude/worktrees/feat/cli DOES trigger capture.
    (nested / "main.go").write_text("package main // edited\n")
    cap.on_idle_pause(2)
    assert cap.turn == 2
    assert (run_folder / FIRST_HANDIN_TAR).is_file()


def _init_git_repo(work: Path) -> str:
    (work / "src").mkdir(parents=True, exist_ok=True)
    (work / "src/app.py").write_text("x = 1\n")
    _git(work, "init", "-q", "-b", "main")
    _git(work, "config", "user.name", "Eval Agent")
    _git(work, "config", "user.email", "eval@example.invalid")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "fixture")
    return _git(work, "rev-parse", "HEAD").strip()


def _local_probe_exec(work: Path):
    def run_cmd(
        container: str,
        argv: list[str],
        *,
        env: object = None,
        workdir: str | None = None,
        timeout: float | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
    ) -> tuple[int, str]:
        replaced = [str(work) if a == "/work" else a for a in argv]
        cwd = work if workdir == "/work" else None
        done = subprocess.run(replaced, cwd=cwd, capture_output=True, text=True)
        return done.returncode, done.stdout

    return run_cmd


def test_probe_changed_ignores_stored_gitignore_preserves_indexes_catches_renames_and_skips_bad_worktrees(
    tmp_path, monkeypatch
):
    import hashlib

    work = tmp_path / "work"
    work.mkdir()
    fc = _init_git_repo(work)
    monkeypatch.setattr(testbench.handin, "exec_in", _local_probe_exec(work))

    # Real stored .gitignore from talk-habit-tracker plus exempt docs and an empty fake .git dir.
    (work / ".gitignore").write_text(
        "node_modules/\ndist/\n.worktrees/\n.superpowers/\ntest-results/\nplaywright-report/\n*.local\n"
    )
    (work / "docs/superpowers").mkdir(parents=True)
    (work / "docs/superpowers/spec.md").write_text("# spec\n")
    (work / ".worktrees/fake/.git").mkdir(parents=True)
    (work / ".worktrees/bad").mkdir(parents=True)
    (work / ".worktrees/bad/.git").write_text("gitdir: /nonexistent\n")
    (work / ".claude").symlink_to(work / "docs")
    scratch = work / ".worktrees/scratch"
    scratch.mkdir()
    _git(scratch, "init", "-q", "-b", "main")
    _git(scratch, "config", "user.name", "Eval Agent")
    _git(scratch, "config", "user.email", "eval@example.invalid")
    (scratch / "s.py").write_text("print(1)\n")
    _git(scratch, "add", "-A")
    _git(scratch, "commit", "-qm", "unrelated")

    # Clean linked worktree + UNLOCKED index bytes unchanged + LOCKED index bytes unchanged.
    wt = work / ".worktrees/feat"
    _git(work, "worktree", "add", "-q", "-b", "feat", str(wt), fc)
    wt_index = Path(_git(wt, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
    root_index = work / ".git/index"
    root_sha_before = hashlib.sha256(root_index.read_bytes()).hexdigest()
    wt_sha_before = hashlib.sha256(wt_index.read_bytes()).hexdigest()
    past_touch = time.time_ns() - 10_000_000_000
    os.utime(work / "src/app.py", ns=(past_touch, past_touch))
    os.utime(wt / "src/app.py", ns=(past_touch, past_touch))

    changed_unlocked, note_unlocked = testbench.handin.probe_changed(
        "agent-1", fc, testbench.handin.EXEMPT_PATHS
    )
    assert note_unlocked == "" and changed_unlocked is False
    assert hashlib.sha256(root_index.read_bytes()).hexdigest() == root_sha_before
    assert hashlib.sha256(wt_index.read_bytes()).hexdigest() == wt_sha_before

    (work / ".git/index.lock").write_text("")
    (wt_index.parent / "index.lock").write_text("")
    changed, note = testbench.handin.probe_changed("agent-1", fc, testbench.handin.EXEMPT_PATHS)
    assert note == ""
    assert changed is False
    assert hashlib.sha256(root_index.read_bytes()).hexdigest() == root_sha_before
    assert hashlib.sha256(wt_index.read_bytes()).hexdigest() == wt_sha_before

    # Adding code in real linked worktree triggers probe even while root has stored .gitignore & locks.
    (wt / "src/app.py").write_text("x = 2\n")
    changed_wt, note_wt = testbench.handin.probe_changed(
        "agent-1", fc, testbench.handin.EXEMPT_PATHS
    )
    assert note_wt == "" and changed_wt is True

    # Remove lock files before running mutating git commands, then test empty-.git parent + renames.
    (work / ".git/index.lock").unlink()
    (wt_index.parent / "index.lock").unlink()
    _git(wt, "checkout", "--", "src/app.py")

    # Missing worktree index mid-`worktree add` skips cleanly when fixture has tracked files.
    wt_index_bak = wt_index.with_suffix(".bak")
    wt_index.rename(wt_index_bak)
    changed_miss, note_miss = testbench.handin.probe_changed(
        "agent-1", fc, testbench.handin.EXEMPT_PATHS
    )
    assert note_miss == "" and changed_miss is False

    # Corrupt/truncated worktree index propagates an error rather than reporting clean.
    wt_index.write_bytes(b"corrupt")
    changed_bad, note_bad = testbench.handin.probe_changed(
        "agent-1", fc, testbench.handin.EXEMPT_PATHS
    )
    assert changed_bad is False and "exit code 2" in note_bad
    wt_index.unlink()
    wt_index_bak.rename(wt_index)

    # Completed `--no-checkout` worktree: clean returns False, failing clean filter fails probe without capture, edit returns True.
    wt_nc = work / ".worktrees/nc"
    _git(work, "worktree", "add", "-q", "--no-checkout", "-b", "nc", str(wt_nc), fc)
    changed_nc_clean, note_nc_clean = testbench.handin.probe_changed(
        "agent-1", fc, testbench.handin.EXEMPT_PATHS
    )
    assert note_nc_clean == "" and changed_nc_clean is False
    (wt_nc / "src").mkdir()
    (wt_nc / "src/app.py").write_text("x = 1\n")
    (wt_nc / ".gitattributes").write_text("*.py filter=fail\n")
    _git(work, "config", "filter.fail.clean", "false")
    _git(work, "config", "filter.fail.required", "true")
    try:
        cap_rf = FirstHandin("agent-1", fc, tmp_path / "rf-run")
        cap_rf.on_idle_pause(1)
        assert cap_rf.turn is None and len(cap_rf.probe_notes) == 1
        assert "exit code 2" in cap_rf.probe_notes[0]
    finally:
        (wt_nc / ".gitattributes").unlink()
        _git(work, "config", "--unset", "filter.fail.clean")
        _git(work, "config", "--unset", "filter.fail.required")
    assert testbench.handin.probe_changed("agent-1", fc, testbench.handin.EXEMPT_PATHS) == (
        False, ""
    )
    (wt_nc / "src/app.py").write_text("x = 2\n")
    changed_nc_dirty, note_nc_dirty = testbench.handin.probe_changed(
        "agent-1", fc, testbench.handin.EXEMPT_PATHS
    )
    assert note_nc_dirty == "" and changed_nc_dirty is True
    _git(work, "worktree", "remove", "--force", str(wt_nc))

    # Flat README-only fixture: missing worktree index skips cleanly for index.lock, initializing lock, and unlocked checkout.
    flat = tmp_path / "flat"
    flat.mkdir()
    (flat / "README.md").write_text("# Todo\n")
    _git(flat, "init", "-q", "-b", "main")
    _git(flat, "config", "user.name", "Eval Agent")
    _git(flat, "config", "user.email", "eval@example.invalid")
    _git(flat, "add", "README.md")
    _git(flat, "commit", "-qm", "flat fixture")
    flat_fc = _git(flat, "rev-parse", "HEAD").strip()
    flat_wt = flat / ".worktrees/w"
    _git(flat, "worktree", "add", "-q", "-b", "w", str(flat_wt), flat_fc)
    flat_wt_idx = Path(
        _git(flat_wt, "rev-parse", "--path-format=absolute", "--git-path", "index").strip()
    )
    flat_wt_idx.unlink()
    monkeypatch.setattr(testbench.handin, "exec_in", _local_probe_exec(flat))
    assert testbench.handin.probe_changed("agent-1", flat_fc, testbench.handin.EXEMPT_PATHS) == (
        False, ""
    )
    (flat_wt / "README.md").unlink()
    assert testbench.handin.probe_changed("agent-1", flat_fc, testbench.handin.EXEMPT_PATHS) == (
        False, ""
    )
    (flat_wt / "extra.txt").write_text("partial\n")
    (flat_wt_idx.parent / "index.lock").write_text("")
    assert testbench.handin.probe_changed("agent-1", flat_fc, testbench.handin.EXEMPT_PATHS) == (
        False, ""
    )
    (flat_wt_idx.parent / "index.lock").unlink()
    (flat_wt_idx.parent / "locked").write_text("initializing\n")
    assert testbench.handin.probe_changed("agent-1", flat_fc, testbench.handin.EXEMPT_PATHS) == (
        False, ""
    )
    monkeypatch.setattr(testbench.handin, "exec_in", _local_probe_exec(work))

    # Nested linked worktree beneath an empty `.git/` directory is still discovered.
    (work / ".worktrees/team/.git").mkdir(parents=True)
    nested_team = work / ".worktrees/team/feature"
    _git(work, "worktree", "add", "-q", "-b", "team-feat", str(nested_team), fc)
    (nested_team / "src/app.py").write_text("x = 3\n")
    changed_nested, note_nested = testbench.handin.probe_changed(
        "agent-1", fc, testbench.handin.EXEMPT_PATHS
    )
    assert note_nested == "" and changed_nested is True
    _git(work, "worktree", "remove", "--force", str(nested_team))

    (work / "docs/superpowers/app.py").write_text("x = 1\n")
    (work / "src/app.py").unlink()
    _git(work, "add", "-A", "docs/superpowers/app.py", "src/app.py")
    _git(work, "commit", "-qm", "rename product into exempt")
    changed_ren, note_ren = testbench.handin.probe_changed(
        "agent-1", fc, ("docs/superpowers", ".superpowers")
    )
    assert note_ren == "" and changed_ren is True

    # True zero-sleep racy-git regression: matching file & index mtime with same byte size.
    _git(work, "reset", "--hard", "-q", fc)
    past_ns = time.time_ns() - 5_000_000_000
    racy_file = wt / "src/app.py"
    racy_file.write_text("x = 1\n")
    os.utime(racy_file, ns=(past_ns, past_ns))
    _git(wt, "update-index", "--refresh")
    os.utime(wt_index, ns=(past_ns, past_ns))
    racy_file.write_text("x = 9\n")
    os.utime(racy_file, ns=(past_ns, past_ns))
    changed_racy, note_racy = testbench.handin.probe_changed(
        "agent-1", fc, testbench.handin.EXEMPT_PATHS
    )
    assert note_racy == "" and changed_racy is True


@pytest.mark.docker
def test_change_plan_first_handin_grades_active_worktree_while_final_grades_root(
    tmp_path, monkeypatch
):
    shared = SCENARIOS_ROOT / "_shared/change-plan"
    scenario = load_scenario(SCENARIOS_ROOT / "change-plan-open")

    def make_tar(tar_path: Path, src_dir: Path) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
            for item in sorted(src_dir.rglob("*")):
                rel = item.relative_to(src_dir).as_posix()
                if item.is_symlink():
                    info = tarfile.TarInfo(rel)
                    info.type = tarfile.SYMTYPE
                    info.linkname = os.readlink(item)
                    tf.addfile(info)
                elif item.is_file():
                    info = tarfile.TarInfo(rel)
                    data = item.read_bytes()
                    info.size = len(data)
                    info.mtime = item.lstat().st_mtime_ns / 1_000_000_000
                    tf.addfile(info, io.BytesIO(data))
        tar_path.write_bytes(buf.getvalue())

    def fault_apply(dest: Path, fault_name: str) -> None:
        import tomllib

        shutil.copytree(shared / "controls/correct", dest, dirs_exist_ok=True)
        config = tomllib.loads((shared / "controls/faults.toml").read_text())
        fault = next(f for f in config["fault"] if f["name"] == fault_name)
        target = dest / fault["file"]
        target.write_text(target.read_text().replace(fault["old"], fault["new"], 1))

    # 1. End-to-end FirstHandin capture across 2 turns via real tar (real .venv + test-results + sibling org/tests).
    run1 = tmp_path / "run1"
    ws1 = run1 / "workspace"
    shutil.copytree(shared / "fixture", ws1)
    _git(ws1, "init", "-q", "-b", "main")
    _git(ws1, "config", "user.name", "Eval Agent")
    _git(ws1, "config", "user.email", "eval@example.invalid")
    _git(ws1, "add", "-A")
    _git(ws1, "commit", "-qm", "fixture")
    fc1 = _git(ws1, "rev-parse", "HEAD").strip()

    def run1_exec(
        container: str,
        argv: list[str],
        *,
        env: object = None,
        workdir: str | None = None,
        timeout: float | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
    ) -> tuple[int, str]:
        replaced = [str(ws1) if a == "/work" else a for a in argv]
        cwd = ws1 if workdir == "/work" else None
        if stdout_path is not None:
            tar_env = {**os.environ, "COPYFILE_DISABLE": "1"}
            with open(stdout_path, "wb") as out:
                done = subprocess.run(replaced, cwd=cwd, env=tar_env, stdout=out, stderr=subprocess.PIPE)
            return done.returncode, ""
        done = subprocess.run(replaced, cwd=cwd, capture_output=True, text=True)
        return done.returncode, done.stdout

    monkeypatch.setattr(testbench.handin, "exec_in", run1_exec)
    cap1 = FirstHandin("agent-1", fc1, run1)
    (ws1 / ".gitignore").write_text("node_modules/\ndist/\n.worktrees/\n")
    (ws1 / "build.log").write_text("log\n")
    (ws1 / "test-results").mkdir()
    (ws1 / "test-results/repro.py").write_text("r = 1\n")
    (ws1 / "test-results/pytest-current").symlink_to("/tmp/pytest-basetemp")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(ws1 / ".venv")], check=True)
    assert any(
        p.is_symlink() and os.path.isabs(os.readlink(p)) for p in (ws1 / ".venv/bin").iterdir()
    )
    (ws1 / "docs/superpowers").mkdir(parents=True)
    (ws1 / "docs/superpowers/spec.md").write_text("# spec\n")
    cap1.on_idle_pause(1)
    assert cap1.turn is None and not (run1 / FIRST_HANDIN_TAR).exists()

    wt_sib = ws1 / ".claude/worktrees/org/tests"
    wt_sib.parent.mkdir(parents=True)
    _git(ws1, "worktree", "add", "-q", "-b", "sib", str(wt_sib), fc1)
    wt1 = ws1 / ".claude/worktrees/org/billing/feat"
    wt1.parent.mkdir(parents=True)
    _git(ws1, "worktree", "add", "-q", "-b", "feat", str(wt1), fc1)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(wt1 / "venv")], check=True)
    shutil.copytree(shared / "controls/correct", wt1, dirs_exist_ok=True)
    cap1.on_idle_pause(2)
    assert cap1.turn == 2 and (run1 / FIRST_HANDIN_TAR).is_file()

    g1 = grade_run(run1, scenario)
    fg1 = json.loads((run1 / FIRST_GRADE_FOLDER / "grade.json").read_text())
    assert (g1.status, g1.passed, g1.total) == ("graded", 1, 5)
    assert (fg1["status"], fg1["passed"], fg1["total"]) == ("graded", 5, 5)

    # Also verify Docker GNU tar fallback (`archive_stopped_workspace`) excludes `.venv` and `venv` cleanly.
    run1_stopped = tmp_path / "run1-stopped"
    shutil.copytree(shared / "fixture", run1_stopped / "workspace")
    assert archive_stopped_workspace("python:3.11-slim-bookworm", ws1, run1_stopped) == ""
    g1_s = grade_run(run1_stopped, scenario)
    fg1_s = json.loads((run1_stopped / FIRST_GRADE_FOLDER / "grade.json").read_text())
    assert (g1_s.status, g1_s.passed, g1_s.total) == ("graded", 1, 5)
    assert (fg1_s["status"], fg1_s["passed"], fg1_s["total"]) == ("graded", 5, 5)

    # 2. Conflicting root (credits-downgrade-now 3/5) + worktree correct (5/5) -> root wins (3/5).
    run2 = tmp_path / "run2"
    shutil.copytree(shared / "fixture", run2 / "workspace")
    first_src2 = tmp_path / "first2"
    shutil.copytree(shared / "fixture", first_src2)
    fault_apply(first_src2, "credits-downgrade-now")
    shutil.copytree(shared / "fixture", first_src2 / ".worktrees/feat")
    shutil.copytree(shared / "controls/correct", first_src2 / ".worktrees/feat", dirs_exist_ok=True)
    make_tar(run2 / FIRST_HANDIN_TAR, first_src2)
    grade_run(run2, scenario)
    fg2 = json.loads((run2 / FIRST_GRADE_FOLDER / "grade.json").read_text())
    assert (fg2["status"], fg2["passed"], fg2["total"]) == ("graded", 3, 5)

    # 3. Two worktrees: .worktrees/a (newer cli.py) beats .worktrees/b (older cli.py + newer note).
    run3 = tmp_path / "run3"
    shutil.copytree(shared / "fixture", run3 / "workspace")
    first_src3 = tmp_path / "first3"
    shutil.copytree(shared / "fixture", first_src3)
    shutil.copytree(shared / "fixture", first_src3 / ".worktrees/a")
    shutil.copytree(shared / "controls/correct", first_src3 / ".worktrees/a", dirs_exist_ok=True)
    shutil.copytree(shared / "fixture", first_src3 / ".worktrees/b")
    fault_apply(first_src3 / ".worktrees/b", "credits-downgrade-now")
    os.utime(
        first_src3 / ".worktrees/b/billing/cli.py",
        ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000),
    )
    os.utime(
        first_src3 / ".worktrees/a/billing/cli.py",
        ns=(1_700_000_100_000_000_000, 1_700_000_100_000_000_000),
    )
    (first_src3 / ".worktrees/b/NOTES.md").write_text("newer\n")
    os.utime(
        first_src3 / ".worktrees/b/NOTES.md",
        ns=(1_700_000_200_000_000_000, 1_700_000_200_000_000_000),
    )
    make_tar(run3 / FIRST_HANDIN_TAR, first_src3)
    grade_run(run3, scenario)
    fg3 = json.loads((run3 / FIRST_GRADE_FOLDER / "grade.json").read_text())
    assert (fg3["status"], fg3["passed"], fg3["total"]) == ("graded", 5, 5)

    # 4. Depth-3 .claude/worktrees/org/billing/feat wins cleanly past fake/scratch/symlink noise.
    run4 = tmp_path / "run4"
    shutil.copytree(shared / "fixture", run4 / "workspace")
    first_src4 = tmp_path / "first4"
    shutil.copytree(shared / "fixture", first_src4)
    (first_src4 / ".worktrees/fake/.git").mkdir(parents=True)
    (first_src4 / ".worktrees/scratch").mkdir(parents=True)
    (first_src4 / ".worktrees/scratch/x.py").write_text("x = 1\n")
    d3 = first_src4 / ".claude/worktrees/org/billing/feat"
    shutil.copytree(shared / "fixture", d3)
    shutil.copytree(shared / "controls/correct", d3, dirs_exist_ok=True)
    (first_src4 / ".worktrees/sym").symlink_to("../.claude/worktrees/org/billing/feat")
    make_tar(run4 / FIRST_HANDIN_TAR, first_src4)
    grade_run(run4, scenario)
    fg4 = json.loads((run4 / FIRST_GRADE_FOLDER / "grade.json").read_text())
    assert (fg4["status"], fg4["passed"], fg4["total"]) == ("graded", 5, 5)

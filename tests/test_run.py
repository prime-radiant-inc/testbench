import pytest
from conftest import NONE_ARM, PRICES, PRICES_ID, SCENARIOS_ROOT

from testbench import run
from testbench.batch import Pair, PlannedRun
from testbench.conversation import Talk
from testbench.run import TIME_LIMIT_DETAIL, RunContext, agent_seconds, outcome_of, run_one
from testbench.scenario import load_scenario
from testbench.user import SheetUser


@pytest.mark.parametrize(("talk", "status", "detail"), [
    (Talk("user_done", 3, 0), "completed", ""),
    (Talk("user_done", 3, None), "completed", "still running 30 seconds after"),
    (Talk("user_done", 3, 1), "harness_error", "the harness exited with code 1"),
    (Talk("stopping_point", 2, None), "completed", "stopped when project files changed"),
    (Talk("time_limit", 1, None), "timed_out", TIME_LIMIT_DETAIL),
    (Talk("harness_exit", 1, None, "the turn failed: fake error"), "harness_error",
     "the turn failed: fake error"),
])
def test_what_a_conversation_makes_of_the_run(talk, status, detail):
    found_status, found_detail = outcome_of(talk)
    assert found_status == status and detail in found_detail


def test_a_stopped_conversation_says_its_totals_may_lack_the_turn_in_progress():
    assert outcome_of(Talk("stopping_point", 2, None)) == (
        "completed",
        "the session was stopped when project files changed; the harness's own totals may not "
        "include the turn in progress")
    assert outcome_of(Talk("time_limit", 1, None)) == (
        "timed_out",
        TIME_LIMIT_DETAIL + "; the harness's own totals may not include the turn in progress")


def test_a_conversation_the_user_ended_cleanly_has_no_detail():
    assert outcome_of(Talk("user_done", 3, 0)) == ("completed", "")


def test_a_conversation_whose_user_broke_is_an_infra_error():
    assert outcome_of(Talk("broke", 2, None, "why")) == ("infra_error", "why")


@pytest.mark.parametrize(("elapsed", "talk", "seconds"), [
    (10.0, Talk("user_done", 2, 0, user_seconds=4.0), 6.0),
    (10.0, None, 10.0),
    (1.0, Talk("user_done", 2, 0, user_seconds=5.0), 0.0),
])
def test_the_agents_time_leaves_out_the_time_spent_waiting_on_the_user(elapsed, talk, seconds):
    assert agent_seconds(elapsed, talk) == seconds


@pytest.mark.parametrize(("keys", "prices", "missing"), [
    ({"OPENAI_API_KEY": "stub-key"}, {**PRICES, "claude-opus-5-5": PRICES["gpt-6.1-sol"]},
     "no ANTHROPIC_API_KEY was given for the stand-in user"),
    ({"OPENAI_API_KEY": "stub-key", "ANTHROPIC_API_KEY": "stub-key"}, PRICES,
     "no price is known for claude-opus-5-5, the stand-in user's model"),
], ids=["no key", "no price"])
def test_a_sheet_scenario_is_refused_before_any_container_starts(tmp_path, monkeypatch, keys,
                                                                 prices, missing):
    started: list[str] = []
    monkeypatch.setattr(run, "run_detached", lambda *args, **kwargs: started.append("started"))
    planned = PlannedRun(batch="sheet", scenario=load_scenario(SCENARIOS_ROOT / "talk-react-todo"),
                         arm=NONE_ARM, pair=Pair("stub", "1", "gpt-6.1-sol", "ok"), repeat=1)
    ctx = RunContext(runs_root=tmp_path / "runs", keys=keys, prices_id=PRICES_ID, prices=prices,
                     superpowers_repo=None, cache_root=tmp_path / "cache")
    record = run_one(planned, ctx)
    assert started == []
    assert (record.status, record.ended) == ("infra_error", "broke")
    assert missing in record.detail


def test_a_sheet_users_files_are_those_of_the_runs_workspace(tmp_path):
    scenario = load_scenario(SCENARIOS_ROOT / "talk-react-todo")
    ctx = RunContext(runs_root=tmp_path / "runs", keys={"ANTHROPIC_API_KEY": "stub-key"},
                     prices_id=PRICES_ID, prices={"claude-opus-5-5": PRICES["gpt-6.1-sol"]},
                     superpowers_repo=None, cache_root=tmp_path / "cache")
    folder = tmp_path / "run"
    for name in ("src/App.jsx", "README.md"):
        path = folder / "workspace" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    user = run._conversation_user(scenario, ctx, folder)
    assert isinstance(user, SheetUser) and user.files is not None
    assert user.files() == ["README.md", "src/App.jsx"]


def test_none_arm_records_note_when_superpowers_skill_leaks_and_tolerates_bad_events(
    tmp_path, monkeypatch
):
    from testbench.batch import Arm
    from testbench.harness import Event
    from testbench.usage import ZERO, TokenCounts

    class FakeHarness:
        name = "codex"
        marks_subagents = False

        def __init__(self, events_fn):
            self._events_fn = events_fn

        def image(self, pair):
            return "testbench/codex:0.166.0"

        def native_usage(self, run_folder):
            return None

        def transcript_markdown(self, run_folder):
            return "# Transcript\n"

        def events(self, run_folder):
            return self._events_fn(run_folder)

    def fake_session(planned, ctx, harness, folder, outcome):
        outcome.status = "completed"
        outcome.ended = "harness_exit"

    monkeypatch.setattr(run, "_run_session", fake_session)
    monkeypatch.setattr(run, "read_meter_log", lambda p: run.MeterTotals(calls=1, unknown_usage_calls=0, rejected_calls=0, tokens=TokenCounts(1, 0, 0, 1), subagent_tokens=ZERO, by_model={}, caller_closed_calls=0, peak_concurrent_calls=1, non_token_billable_calls=0, model_seconds=1.0))
    monkeypatch.setattr(run, "total_spend", lambda totals, prices: (0.01, ()))

    scenario = load_scenario(SCENARIOS_ROOT / "trigger-none-typo")
    ctx = RunContext(
        runs_root=tmp_path / "runs",
        keys={"OPENAI_API_KEY": "stub"},
        prices_id=PRICES_ID,
        prices=PRICES,
        superpowers_repo=None,
        cache_root=tmp_path / "cache",
    )

    monkeypatch.setattr(
        run,
        "get_harness",
        lambda name: FakeHarness(
            lambda _: [Event("tool", "shell", "cat /run/native/codex/plugins/superpowers/skills/brainstorming/SKILL.md", sub=True)]
        ),
    )
    leaked = run_one(PlannedRun("leak", scenario, Arm("none", None), Pair("codex", "0.166.0", "gpt-6.1-sol", "high"), 1), ctx)
    assert leaked.status == "completed"
    assert "none arm opened Superpowers skill(s): brainstorming" in leaked.detail

    # Must not turn completed session into infra_error if harness.events raises.
    monkeypatch.setattr(run, "get_harness", lambda name: FakeHarness(lambda _: (_ for _ in ()).throw(RuntimeError("boom"))))
    safe = run_one(PlannedRun("safe", scenario, Arm("none", None), Pair("codex", "0.166.0", "gpt-6.1-sol", "high"), 2), ctx)
    assert safe.status == "completed"


def test_effective_exempt_preserves_empty_tuple_and_defaults_none():
    talk_empty = load_scenario(SCENARIOS_ROOT / "brainstorm-dry-run-flag")
    assert run._effective_exempt(talk_empty) == run.EXEMPT_PATHS
    talk_sp = load_scenario(SCENARIOS_ROOT / "talk-react-todo")
    assert run._effective_exempt(talk_sp) == ("docs/superpowers", ".superpowers")
    from dataclasses import replace

    explicit_empty = replace(talk_sp, stop_when_files_change_outside=())
    assert run._effective_exempt(explicit_empty) == ()


def test_project_changed_returns_reusable_callback_detecting_worktree_and_renames(
    tmp_path, monkeypatch
):
    import subprocess

    import testbench.handin

    work = tmp_path / "work"
    work.mkdir()
    (work / "src").mkdir()
    (work / "src/app.py").write_text("a = 1\n")
    env = {
        "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], env=env, check=True)
    subprocess.run(["git", "-C", str(work), "add", "-A"], env=env, check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-qm", "fixture"], env=env, check=True)
    fc = subprocess.check_output(["git", "-C", str(work), "rev-parse", "HEAD"], text=True).strip()

    def local_exec(container, argv, *, workdir=None, timeout=None, **kw):
        replaced = [str(work) if a == "/work" else a for a in argv]
        done = subprocess.run(replaced, cwd=work, capture_output=True, text=True)
        return done.returncode, done.stdout

    monkeypatch.setattr(testbench.handin, "exec_in", local_exec)
    probe = run._project_changed("agent-1", fc, ("docs/superpowers", ".superpowers"))
    assert callable(probe)

    (work / ".gitignore").write_text(".worktrees/\nnode_modules/\ndist/\n")
    (work / "docs/superpowers").mkdir(parents=True)
    (work / "docs/superpowers/plan.md").write_text("# plan\n")
    wt = work / ".worktrees/feat"
    subprocess.run(
        ["git", "-C", str(work), "worktree", "add", "-q", "-b", "feat", str(wt), fc],
        env=env,
        check=True,
    )
    assert probe() is False

    (wt / "src/app.py").write_text("a = 2\n")
    assert probe() is True

    subprocess.run(["git", "-C", str(wt), "checkout", "--", "src/app.py"], env=env, check=True)
    assert probe() is False

    (work / "docs/superpowers/app.py").write_text("a = 1\n")
    (work / "src/app.py").unlink()
    subprocess.run(
        ["git", "-C", str(work), "add", "-A", "docs/superpowers/app.py", "src/app.py"],
        env=env, check=True,
    )
    subprocess.run(["git", "-C", str(work), "commit", "-qm", "rename"], env=env, check=True)
    assert probe() is True


@pytest.mark.docker
def test_commit_fixture_and_write_workspace_diff_in_docker(tmp_path):
    from uuid import uuid4

    from testbench.docker import confirm_removed, run_detached
    from testbench.observe import changed_paths

    image = "testbench/stub:1"
    run_folder = tmp_path / "run"
    ws = run_folder / "workspace"
    (ws / "worktrees").mkdir(parents=True)
    (ws / "app.py").write_text("x = 1\n")
    (ws / "worktrees/README.md").write_text("tracked\n")
    cname = f"tb-test-diff-{uuid4().hex[:10]}"
    started = False

    def in_c(script: str) -> str:
        code, out = run.exec_in(cname, ["python3", "-I", "-c", script], workdir="/work")
        assert code == 0, out
        return out

    try:
        run_detached(
            image,
            name=cname,
            mounts=[run._mount(ws, "/work", "rw")],
            env={},
            network="none",
            command=["sleep", "120"],
        )
        started = True
        fc = run._commit_fixture(cname)
        code, branch = run.exec_in(
            cname, ["git", "symbolic-ref", "--short", "HEAD"], workdir="/work"
        )
        assert code == 0 and branch.strip() == "main"
        wt_setup = (
            f"git update-index --split-index && "
            f"git worktree add -q -b w1 .claude/worktrees/w {fc} && "
            f"git add .claude/worktrees/w && "
            f"git worktree add -q -b old .worktrees/old {fc} && "
            f"git worktree add -q -b new .worktrees/new {fc}"
        )
        wt_code, _ = run.exec_in(cname, ["sh", "-c", wt_setup], workdir="/work")
        assert wt_code == 0

        # Doc-only root + unignored scratch repo + pre-staged gitlink + colon file:
        # keeps tracked worktrees/README.md, skips scratch repo, avoids sharedindex.*.
        shared_cmd = (
            "from pathlib import Path; "
            "print('\\n'.join(sorted(p.name for p in Path('/work/.git').glob('sharedindex.*'))))"
        )
        shared_before = set(in_c(shared_cmd).splitlines())
        in_c(
            "import subprocess\n"
            "from pathlib import Path\n"
            "w = Path('/work')\n"
            "(w / '.gitignore').write_text('node_modules/\\ndist/\\n')\n"
            "(w / ':minutes.txt').write_text('m\\n')\n"
            "(w / 'docs').mkdir(exist_ok=True)\n"
            "(w / 'docs/spec.md').write_text('spec\\n')\n"
            "s = w / '.worktrees/scratch'\n"
            "s.mkdir(parents=True)\n"
            "subprocess.run(['git', 'init', '-q', '-b', 'main', str(s)], check=True)\n"
            "(s / 'uncommitted.txt').write_text('u\\n')\n"
        )
        err0 = run._write_workspace_diff(image, run_folder, fc, ("docs", ".superpowers"))
        assert err0 == ""
        assert changed_paths(run_folder) == [".gitignore", ":minutes.txt", "docs/spec.md"]
        assert set(in_c(shared_cmd).splitlines()) == shared_before

        # Mutate worktrees inside container (eliminates host->VirtioFS metadata race).
        shas = in_c(
            "import hashlib, os\n"
            "from pathlib import Path\n"
            "w = Path('/work')\n"
            "(w / ':minutes.txt').unlink()\n"
            "old, new = w / '.worktrees/old', w / '.worktrees/new'\n"
            "(old / 'app.py').unlink()\n"
            "os.utime(old, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))\n"
            "(new / 'feat.py').write_text('y = 2\\n')\n"
            "os.utime(new / 'feat.py', ns=(1_700_000_100_000_000_000, 1_700_000_100_000_000_000))\n"
            "(w / '.git/index.lock').write_text('')\n"
            "(w / '.git/worktrees/new/index.lock').write_text('')\n"
            "print(hashlib.sha256((w / '.git/index').read_bytes()).hexdigest(), "
            "hashlib.sha256((w / '.git/worktrees/new/index').read_bytes()).hexdigest())\n"
        ).strip().split()
        err1 = run._write_workspace_diff(image, run_folder, fc, ("docs", ".superpowers"))
        assert err1 == ""
        assert changed_paths(run_folder) == ["feat.py"]
        shas_after = in_c(
            "import hashlib; from pathlib import Path; w = Path('/work'); "
            "print(hashlib.sha256((w / '.git/index').read_bytes()).hexdigest(), "
            "hashlib.sha256((w / '.git/worktrees/new/index').read_bytes()).hexdigest())"
        ).strip().split()
        assert shas_after == shas
        assert set(in_c(shared_cmd).splitlines()) == shared_before

        # Deletion-only worktree alone works without FileNotFoundError.
        in_c("from pathlib import Path; Path('/work/.worktrees/new/feat.py').unlink()")
        err_del = run._write_workspace_diff(image, run_folder, fc, ("docs", ".superpowers"))
        assert err_del == ""
        assert changed_paths(run_folder) == ["app.py"]
        assert (run_folder / "workspace.diff").is_file()

        # Unreadable changed file in selected worktree returns stderr detail and unlinks diff.
        in_c(
            "from pathlib import Path; "
            "p = Path('/work/.worktrees/new/secret.py'); "
            "p.write_text('s = 1\\n'); p.chmod(0o000)"
        )
        err_fail = run._write_workspace_diff(image, run_folder, fc, ("docs", ".superpowers"))
        assert err_fail != "" and ":" in err_fail
        assert not (run_folder / "workspace.diff").exists()
        in_c(
            "from pathlib import Path; "
            "p = Path('/work/.worktrees/new/secret.py'); p.chmod(0o644); p.unlink()"
        )

        # Corrupt worktree index propagates exit code 2 and leaves no empty diff.
        in_c(
            "from pathlib import Path; "
            "p = Path('/work/.git/worktrees/new/index'); "
            "p.with_suffix('.bak').write_bytes(p.read_bytes()); p.write_bytes(b'bad')"
        )
        err_corrupt = run._write_workspace_diff(image, run_folder, fc, ("docs", ".superpowers"))
        assert "exit code 2" in err_corrupt
        assert not (run_folder / "workspace.diff").exists()
        in_c(
            "from pathlib import Path; "
            "p = Path('/work/.git/worktrees/new/index'); "
            "p.write_bytes(p.with_suffix('.bak').read_bytes()); p.with_suffix('.bak').unlink()"
        )

        # Completed `--no-checkout` worktree recovers edited app.py even with leftover index.lock.
        in_c(
            "import subprocess; from pathlib import Path; w = Path('/work'); "
            "subprocess.run(['git', 'worktree', 'remove', '--force', '.worktrees/old'], "
            "cwd=w, check=True); "
            "subprocess.run(['git', 'worktree', 'remove', '--force', '.worktrees/new'], "
            "cwd=w, check=True); "
            "(w / '.git/index.lock').unlink(); "
            f"subprocess.run(['git', 'worktree', 'add', '-q', '--no-checkout', '-b', 'nc', "
            f"'.worktrees/nc', '{fc}'], cwd=w, check=True); "
            "(w / '.git/worktrees/nc/index.lock').write_text(''); "
            "(w / '.worktrees/nc/app.py').write_text('x = 9\\n')"
        )
        err_nc = run._write_workspace_diff(image, run_folder, fc, ("docs", ".superpowers"))
        assert err_nc == ""
        assert changed_paths(run_folder) == ["app.py"]
    finally:
        if started:
            confirm_removed(cname)


def test_conversation_user_wires_design_documents_reader_from_stop_folders(tmp_path):
    from conftest import SHEET_TOML

    from testbench.scenario import load_scenario
    from testbench.usage import Price
    from testbench.user import USER_MODEL, SheetUser

    sdir = tmp_path / "scenario"
    sdir.mkdir()
    (sdir / "scenario.toml").write_text(
        'time_limit_seconds = 600\nstop_when_files_change_outside = ["docs/superpowers"]\n'
    )
    (sdir / "opening.md").write_text("Build a tracker.\n")
    (sdir / "user.toml").write_text("reads_designs = true\n" + SHEET_TOML)
    scenario = load_scenario(sdir)

    run_folder = tmp_path / "run"
    ws_doc = run_folder / "workspace/docs/superpowers/specs/design.md"
    ws_doc.parent.mkdir(parents=True)
    ws_doc.write_text("# Draft\nEnterprise multi-tenant suite.\n")

    ctx = run.RunContext(
        runs_root=tmp_path / "runs",
        keys={"ANTHROPIC_API_KEY": "sk-test"},
        prices={USER_MODEL: Price(4.0, 0.2, 5.0, 20.0)},
        prices_id="test",
        superpowers_repo=None,
        cache_root=tmp_path / "cache",
    )
    user = run._conversation_user(scenario, ctx, run_folder)
    assert isinstance(user, SheetUser)
    assert user.designs is not None
    assert user.designs() == {
        "docs/superpowers/specs/design.md": "# Draft\nEnterprise multi-tenant suite.\n"
    }

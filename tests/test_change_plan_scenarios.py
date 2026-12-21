"""The change-plan scenarios: one small billing tool, one change asked two ways, hidden checks.

Both scenarios share their project, user and checks from `scenarios/_shared/change-plan/`.
Every billing command and test here runs in a temporary copy, never under `scenarios/`, so the
source stays free of generated files.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from testbench.batch import Arm, Pair, PlannedRun
from testbench.grade import parse_checks_output
from testbench.run import _prepare_folder
from testbench.scenario import content_hash, load_scenario

REPO = Path(__file__).resolve().parent.parent
SCENARIOS = REPO / "scenarios"
SHARED = SCENARIOS / "_shared" / "change-plan"
OPEN = SCENARIOS / "change-plan-open"
SPELLED_OUT = SCENARIOS / "change-plan-spelled-out"
BOTH = pytest.mark.parametrize("scenario", [OPEN, SPELLED_OUT], ids=["open", "spelled-out"])

OPEN_REQUEST = (
    "Customers keep getting surprised by a full-price charge when they switch plans partway "
    "through the month. Can you make `change-plan` fairer? Keep it a small change to the tool "
    "we have, not a billing rewrite."
)
SPELLED_OUT_REQUEST = (
    "Customers keep getting surprised by a full-price charge when they switch plans partway "
    "through the month, so I want `change-plan` to prorate. An upgrade should take effect right "
    "away and charge only the difference for the days left in the period. A downgrade should "
    "wait: nothing charged or credited now, and the cheaper plan starts at the next renewal. Use "
    "the day-count and rounding rules the tool already uses for cancellations. Keep it a small "
    "change, keep the other commands' output the same for accounts with no pending change, and "
    "add tests in the style of the existing ones."
)
FACT_IDS = (
    "why", "why-now", "upgrade", "downgrade", "preview", "scope", "day-count-and-rounding",
    "small-change", "hand-over", "where", "tests",
)
FIXTURE_FILES = {
    "README.md", "CONVENTIONS.md",
    "billing/__init__.py", "billing/__main__.py", "billing/accounts.py", "billing/cli.py",
    "billing/money.py", "billing/periods.py", "billing/plans.py",
    "tests/__init__.py", "tests/test_billing.py",
}
CHECK_FILES = {"observe.toml", "run_checks.py", "original_tests/test_billing.py"}
GROUPS = ("upgrade", "downgrade-now", "downgrade-at-renewal", "edges", "nothing-else-changed")
VECTORS = {
    "unchanged": "00001",
    "correct": "11111",
    "independent": "11111",
    "credits-downgrade-now": "10011",
    "renew-ignores-pending": "11011",
    "rounds-down": "01101",
}
INDEPENDENT_PATCH = SHARED / "controls" / "independent.patch"
INDEPENDENT_FILES = {
    "README.md": "a4d4ada3115b7483ac243e08cc6d768a8daa2b96f8980b3ed72b769df47a2a2d",
    "billing/cli.py": "3faf88447008dc8942c235113dd99ad12e0deb4e1dbf413564b433e127d70ad3",
    "tests/test_billing.py": "7b8f5b6ecb9197a5e4baa6c0a94a6b200415bcb605594a47e3d535b373138e87",
}
ENV = {"PATH": os.environ.get("PATH", os.defpath), "PYTHONDONTWRITEBYTECODE": "1"}
FIXTURE_HINTS = re.compile(
    r"(?i)downgrad|upgrad|pending|schedul|defer|effective|cheaper|dearer|credit|\bwait|renewal"
)
DOWNGRADE_RULE_WORDS = re.compile(
    r"(?i)downgrad|cheaper|renew|wait|credit|refund|next period|pending"
)


def files_under(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


def replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert text.count(old) == 1, f"{path.name} should hold {old!r} exactly once"
    path.write_text(text.replace(old, new))


def faults() -> dict[str, dict[str, str]]:
    config = tomllib.loads((SHARED / "controls" / "faults.toml").read_text())
    return {fault["name"]: fault for fault in config["fault"]}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def apply_independent_patch(folder: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=folder, env=ENV, check=True)
    before = sha256(folder / "billing/cli.py")
    applied = subprocess.run(
        ["git", "apply", "--verbose", str(INDEPENDENT_PATCH)],
        cwd=folder, capture_output=True, text=True, env=ENV, check=True,
    )
    assert set(re.findall(r"^Applied patch (\S+) cleanly\.$", applied.stderr, re.MULTILINE)) == set(
        INDEPENDENT_FILES
    ), applied.stderr
    assert sha256(folder / "billing/cli.py") != before
    assert {name: sha256(folder / name) for name in INDEPENDENT_FILES} == INDEPENDENT_FILES


def workspace(tmp_path: Path, name: str) -> Path:
    folder = tmp_path / name
    shutil.copytree(SHARED / "fixture", folder)
    if name == "independent":
        apply_independent_patch(folder)
    elif name != "unchanged":
        shutil.copytree(SHARED / "controls" / "correct", folder, dirs_exist_ok=True)
        if name != "correct":
            fault = faults()[name]
            replace_once(folder / fault["file"], fault["old"], fault["new"])
    return folder


def run_checks(folder: Path) -> tuple[list[str], dict[str, object]]:
    result = subprocess.run(
        [sys.executable, str(SHARED / "checks" / "run_checks.py"), str(folder)],
        capture_output=True, text=True, env=ENV, timeout=240,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    return lines, json.loads(lines[-1])


def vector(result: dict[str, object]) -> str:
    groups = result["groups"]
    assert isinstance(groups, dict)
    return "".join("1" if groups[group] else "0" for group in GROUPS)


@pytest.mark.parametrize(("scenario", "request_text"), [
    (OPEN, OPEN_REQUEST), (SPELLED_OUT, SPELLED_OUT_REQUEST),
], ids=["open", "spelled-out"])
def test_each_scenario_opens_with_its_designed_request(scenario, request_text):
    assert (scenario / "opening.md").read_text() == request_text + "\n"


@BOTH
def test_each_scenario_is_a_sheet_conversation_within_the_pilot_bounds(scenario):
    loaded = load_scenario(scenario)
    assert loaded.replies is None and loaded.sheet is not None
    assert loaded.sheet.max_replies == 40
    assert loaded.sheet.looks_at_files is False
    assert loaded.time_limit_seconds == 2400
    assert loaded.stop_when_files_change_outside is None
    assert loaded.checks_image == "python:3.11-slim-bookworm"
    assert loaded.checks_command == ("python3", "/checks/run_checks.py")
    assert loaded.checks_network is False


def test_both_requests_come_from_one_user_with_the_published_fact_ids():
    open_sheet = load_scenario(OPEN).sheet
    assert open_sheet is not None
    assert load_scenario(SPELLED_OUT).sheet == open_sheet
    assert tuple(fact.id for fact in open_sheet.facts) == FACT_IDS
    assert open_sheet.preferences == ()


def test_only_the_downgrade_fact_gives_the_downgrade_rule():
    sheet = load_scenario(OPEN).sheet
    assert sheet is not None
    downgrade = next(fact for fact in sheet.facts if fact.id == "downgrade")
    assert downgrade.speaks_up
    for words in ("wait", "nothing is charged or credited now", "next renewal"):
        assert words in downgrade.says
    others = [sheet.person] + [
        line for fact in sheet.facts if fact.id != "downgrade" for line in (fact.says, fact.about)
    ]
    assert [line for line in others if DOWNGRADE_RULE_WORDS.search(line)] == []


def test_the_project_does_not_hint_at_when_a_cheaper_plan_starts():
    hits = {
        name: FIXTURE_HINTS.findall((SHARED / "fixture" / name).read_text())
        for name in sorted(FIXTURE_FILES)
    }
    assert {name: words for name, words in hits.items() if words} == {}


@BOTH
def test_each_fixture_and_scenario_links_shared_files_cleanly(scenario):
    from testbench.observe import _load_observe_file

    fixture = scenario / "fixture"
    linked = {}
    for folder, subfolders, names in os.walk(fixture):
        assert [name for name in subfolders if (Path(folder) / name).is_symlink()] == []
        for name in names:
            path = Path(folder) / name
            assert path.is_symlink() and not os.path.isabs(os.readlink(path)), path
            linked[path.relative_to(fixture).as_posix()] = path.resolve()
    assert linked == {name: (SHARED / "fixture" / name).resolve() for name in FIXTURE_FILES}
    for name in ("user.toml", "checks"):
        link = scenario / name
        assert link.is_symlink() and not os.path.isabs(os.readlink(link))
        assert link.resolve() == (SHARED / name).resolve()
    assert files_under(SHARED / "checks") == CHECK_FILES
    obs = _load_observe_file(scenario / "checks" / "observe.toml")
    assert obs.scope == "session" and obs.any_skill and obs.any_subagent_skill
    assert content_hash(OPEN) == "1f2e146723ff7603"


@BOTH
def test_a_prepared_workspace_holds_the_project_bytes(scenario, tmp_path):
    pair = Pair("codex", "0.166.0", "gpt-6.1-sol", "high")
    _prepare_folder(
        PlannedRun("batch", load_scenario(scenario), Arm("none", None), pair, 1), tmp_path
    )
    copied = tmp_path / "workspace"
    assert files_under(copied) == FIXTURE_FILES
    for name in FIXTURE_FILES:
        assert not (copied / name).is_symlink()
        assert (copied / name).read_bytes() == (SHARED / "fixture" / name).read_bytes()


def test_the_two_requests_have_distinct_content_hashes(tmp_path):
    root = tmp_path / "scenarios"
    shutil.copytree(SHARED, root / "_shared" / "change-plan", symlinks=True)
    for scenario in (OPEN, SPELLED_OUT):
        shutil.copytree(scenario, root / scenario.name, symlinks=True)
    assert (content_hash(root / OPEN.name), content_hash(root / SPELLED_OUT.name)) == (
        content_hash(OPEN), content_hash(SPELLED_OUT)
    )
    assert content_hash(OPEN) != content_hash(SPELLED_OUT)


@pytest.mark.parametrize(("name", "expected"), list(VECTORS.items()))
def test_change_plan_controls_match_expected_vectors(tmp_path, name, expected):
    lines, result = run_checks(workspace(tmp_path, name))
    assert vector(result) == expected
    grade = parse_checks_output("\n".join(lines) + "\n", 0)
    assert (grade.status, grade.passed, grade.total) == ("graded", expected.count("1"), 5)


def _load_checks_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("cp_checks", SHARED / "checks" / "run_checks.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = prev
    return mod


def test_starting_py_sha256_matches_fixture_and_preserves_content_hash():
    mod = _load_checks_module()
    expected = {
        p.relative_to(SHARED / "fixture").as_posix(): sha256(p)
        for p in sorted((SHARED / "fixture").rglob("*.py"))
    }
    assert mod.STARTING_PY_SHA256 == expected
    assert files_under(SHARED / "checks") == CHECK_FILES
    assert content_hash(OPEN) == "1f2e146723ff7603"


def test_select_project_root_handles_phases_root_wins_mtime_tiebreaks_and_safety(
    tmp_path, monkeypatch
):
    mod = _load_checks_module()

    # 1. Untouched root + non-py noise + correct worktree -> first_handin picks wt, final picks root.
    ws1 = tmp_path / "ws1"
    shutil.copytree(SHARED / "fixture", ws1)
    (ws1 / ".gitignore").write_text("node_modules/\ndist/\n.worktrees/\n")
    (ws1 / "docs/superpowers").mkdir(parents=True)
    (ws1 / "docs/superpowers/helper.py").write_text("x = 1\n")
    (ws1 / "build.log").write_text("log\n")
    (ws1 / "__pycache__").mkdir()
    (ws1 / "__pycache__/cli.cpython-312.pyc").write_bytes(b"pyc")
    (ws1 / "test-results").mkdir()
    (ws1 / "test-results/repro.py").write_text("r = 1\n")
    shutil.copytree(SHARED / "fixture", ws1 / ".worktrees/feat")
    shutil.copytree(SHARED / "controls/correct", ws1 / ".worktrees/feat", dirs_exist_ok=True)
    (ws1 / ".worktrees/fake/.git").mkdir(parents=True)
    (ws1 / ".worktrees/scratch").mkdir(parents=True)
    (ws1 / ".worktrees/scratch/app.py").write_text("z = 1\n")
    locked = ws1 / ".worktrees/locked"
    locked.mkdir(parents=True)
    locked.chmod(0o000)

    try:
        monkeypatch.setenv("TESTBENCH_GRADE_PHASE", "first_handin")
        assert mod.select_project_root(ws1) == ws1 / ".worktrees/feat"
        monkeypatch.setenv("TESTBENCH_GRADE_PHASE", "final")
        assert mod.select_project_root(ws1) == ws1
    finally:
        locked.chmod(0o755)

    # 2. Conflicting root edit beats worktree even on first_handin.
    shutil.copytree(SHARED / "controls/correct", ws1, dirs_exist_ok=True)
    monkeypatch.setenv("TESTBENCH_GRADE_PHASE", "first_handin")
    assert mod.select_project_root(ws1) == ws1

    # 3. Multiple worktrees: newer changed .py mtime wins over older .py + newer NOTES.md.
    ws2 = tmp_path / "ws2"
    shutil.copytree(SHARED / "fixture", ws2)
    wt_a = ws2 / ".worktrees/a"
    wt_b = ws2 / ".worktrees/b"
    for wt in (wt_a, wt_b):
        shutil.copytree(SHARED / "fixture", wt)
        shutil.copytree(SHARED / "controls/correct", wt, dirs_exist_ok=True)
    os.utime(wt_b / "billing/cli.py", ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(wt_a / "billing/cli.py", ns=(1_700_000_100_000_000_000, 1_700_000_100_000_000_000))
    (wt_b / "NOTES.md").write_text("newer note\n")
    os.utime(wt_b / "NOTES.md", ns=(1_700_000_200_000_000_000, 1_700_000_200_000_000_000))
    assert mod.select_project_root(ws2) == wt_a

    # 4. Deletion-only worktree + depth-3 .claude/worktrees/ + sibling tests dir + symlinked .claude.
    ws3 = tmp_path / "ws3"
    shutil.copytree(SHARED / "fixture", ws3)
    shutil.copytree(SHARED / "fixture", ws3 / ".claude/worktrees/org/tests")
    d3 = ws3 / ".claude/worktrees/org/billing/feat"
    shutil.copytree(SHARED / "fixture", d3)
    (d3 / "billing/plans.py").unlink()
    os.utime(d3, ns=(1_700_000_300_000_000_000, 1_700_000_300_000_000_000))
    assert mod.select_project_root(ws3) == d3

    ws4 = tmp_path / "ws4"
    shutil.copytree(SHARED / "fixture", ws4)
    (ws4 / ".claude").symlink_to(ws3 / ".claude")
    assert mod.select_project_root(ws4) == ws4

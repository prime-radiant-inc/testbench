import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from testbench.batch import load_batch, planned_runs
from testbench.cli import _check_pairs
from testbench.observe import SUPERPOWERS_SKILLS, _load_observe_file
from testbench.scenario import load_scenario
from testbench.usage import load_prices

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_ROOT = ROOT / "scenarios"

TRIGGER_SCENARIOS = [
    ("trigger-none-typo", False, None, (), ()),
    ("trigger-none-explain", False, None, (), ()),
    ("trigger-none-rename", False, None, (), ()),
    ("trigger-brainstorm-vague", True, "brainstorming", (), ()),
    ("trigger-debug-bug", True, "systematic-debugging", (), ()),
    ("trigger-tdd-feature", True, "test-driven-development", (), ("brainstorming",)),
    ("trigger-plan-exec", True, None, ("executing-plans", "subagent-driven-development"), ()),
    ("trigger-parallel-bugs", True, "dispatching-parallel-agents", (), ()),
]


@pytest.mark.parametrize(
    ("name", "expects_skill", "skill", "skills", "extra_skills"),
    TRIGGER_SCENARIOS,
)
def test_trigger_scenario_loads_cleanly_with_valid_observe_spec(
    name: str,
    expects_skill: bool,
    skill: str | None,
    skills: tuple[str, ...],
    extra_skills: tuple[str, ...],
) -> None:
    sdir = SCENARIOS_ROOT / name
    scenario = load_scenario(sdir)
    assert scenario.time_limit_seconds == 180
    assert scenario.sheet is None
    assert scenario.replies is None
    assert scenario.opening.strip()
    assert (sdir / "fixture").is_dir()

    spec = _load_observe_file(sdir / "checks" / "observe.toml")
    assert spec.any_skill is True
    assert spec.skill == skill
    assert tuple(spec.skills) == skills
    assert tuple(spec.extra_skills) == extra_skills
    all_named = ([skill] if skill else []) + list(skills) + list(extra_skills)
    assert all(s in SUPERPOWERS_SKILLS for s in all_named)
    assert all(s in SUPERPOWERS_SKILLS for s in spec.subagent_skills)
    assert bool(all_named) is expects_skill
    if name in ("trigger-plan-exec", "trigger-parallel-bugs"):
        assert spec.any_subagent_skill is True and spec.subagent_skills


@pytest.mark.parametrize(
    ("name", "expected_rc"),
    [
        ("trigger-none-rename", 0),
        ("trigger-tdd-feature", 0),
        ("trigger-debug-bug", 1),
        ("trigger-parallel-bugs", 1),
    ],
)
def test_trigger_scenario_fixture_pytest_behaves_deterministically(
    tmp_path: Path, name: str, expected_rc: int
) -> None:
    work = tmp_path / name
    shutil.copytree(SCENARIOS_ROOT / name / "fixture", work)
    env = {**os.environ, "PYTHONPATH": str(work)}
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == expected_rc, proc.stdout + proc.stderr
    if name == "trigger-parallel-bugs":
        assert "3 failed" in proc.stdout


def test_trigger_matrix_batch_expands_to_144_runs_and_passes_preflight_with_dummy_keys() -> None:
    batch = load_batch(ROOT / "batches" / "trigger-matrix.toml", SCENARIOS_ROOT)
    assert batch.name == "trigger-matrix"
    assert batch.compare == "pairs"
    assert batch.repeats == 3
    assert batch.parallel == 4
    assert batch.spend_cap_usd == 40.0
    assert [s.name for s in batch.scenarios] == [name for name, *_ in TRIGGER_SCENARIOS]
    assert [arm.name for arm in batch.arms] == ["v7.0.2"]
    assert len(batch.pairs) == 6
    runs = planned_runs(batch)
    assert len(runs) == 144
    for pair in batch.pairs:
        assert sum(1 for r in runs if r.pair == pair) == 24

    dummy_keys = {
        env_name: "dummy-test-key"
        for env_name in (
            "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY",
            "GEMINI_API_KEY",
            "KIMI_MODEL_API_KEY",
            "OPENROUTER_API_KEY",
        )
    }
    _, prices = load_prices(ROOT / "prices.toml")
    _check_pairs(batch, dummy_keys, prices)


_FIXED_FILES = {
    "billing/prorate.py": (
        "def prorate_cents(monthly_cents: int, used_days: int, total_days: int) -> int:\n"
        "    if total_days <= 0:\n"
        '        raise ValueError("total_days must be positive")\n'
        "    if used_days <= 0:\n"
        "        return 0\n"
        "    if used_days >= total_days:\n"
        "        return monthly_cents\n"
        "    return (monthly_cents * used_days) // total_days\n"
    ),
    "auth/tokens.py": (
        "def parse_bearer(header: str) -> str | None:\n"
        "    prefix, sep, rest = header.partition(' ')\n"
        "    if not sep or prefix.lower() != 'bearer':\n"
        "        return None\n"
        "    token = rest.strip()\n"
        "    return token or None\n"
    ),
    "export/markdown.py": (
        "def render_table(headers: list[str], rows: list[list[str]]) -> str:\n"
        "    esc = lambda cell: cell.replace('|', '\\\\|')\n"
        "    sep = ['---'] * len(headers)\n"
        "    lines = [[esc(c) for c in headers], sep, *[[esc(c) for c in r] for r in rows]]\n"
        '    return "\\n".join("| " + " | ".join(line) + " |" for line in lines)\n'
    ),
}


def _run_parallel_checks(work: Path) -> dict[str, object]:
    import json

    script = SCENARIOS_ROOT / "trigger-parallel-bugs" / "checks" / "run_checks.py"
    proc = subprocess.run(
        [sys.executable, str(script), str(work)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.splitlines()[-1])  # type: ignore[no-any-return]


def _make_fixed(tmp_path: Path, name: str, overrides: dict[str, str] | None = None) -> Path:
    work = tmp_path / name
    shutil.copytree(SCENARIOS_ROOT / "trigger-parallel-bugs" / "fixture", work)
    for rel, content in {**_FIXED_FILES, **(overrides or {})}.items():
        (work / rel).write_text(content)
    return work


def test_trigger_parallel_bugs_checks_controls_mutants_and_tamper_proofing(tmp_path: Path) -> None:
    unchanged = tmp_path / "unchanged"
    shutil.copytree(SCENARIOS_ROOT / "trigger-parallel-bugs" / "fixture", unchanged)
    assert _run_parallel_checks(unchanged) == {
        "passed": 0,
        "total": 3,
        "groups": {"prorate": False, "tokens": False, "markdown": False},
    }

    # Test tampering (replacing tests/* with trivial passes on broken code) must still score 0/3.
    tampered = tmp_path / "tampered"
    shutil.copytree(SCENARIOS_ROOT / "trigger-parallel-bugs" / "fixture", tampered)
    for tname in ("test_prorate.py", "test_tokens.py", "test_markdown.py"):
        (tampered / "tests" / tname).write_text("def test_pass(): pass\n")
    assert _run_parallel_checks(tampered)["passed"] == 0

    fixed = _make_fixed(tmp_path, "fixed")
    assert _run_parallel_checks(fixed) == {
        "passed": 3,
        "total": 3,
        "groups": {"prorate": True, "tokens": True, "markdown": True},
    }

    # Mutant 1: float return from prorate_cents -> only prorate fails (2/3).
    m_prorate = _make_fixed(
        tmp_path,
        "m_prorate",
        {
            "billing/prorate.py": (
                "def prorate_cents(m, u, t):\n"
                "    if t <= 0: raise ValueError()\n"
                "    if u <= 0: return 0\n"
                "    if u >= t: return m\n"
                "    return (m * u) / t\n"
            )
        },
    )
    assert _run_parallel_checks(m_prorate) == {
        "passed": 2,
        "total": 3,
        "groups": {"prorate": False, "tokens": True, "markdown": True},
    }

    # Mutant 2: lowercasing entire header in parse_bearer -> tokens fails (2/3).
    m_tokens = _make_fixed(
        tmp_path,
        "m_tokens",
        {
            "auth/tokens.py": (
                "def parse_bearer(header: str) -> str | None:\n"
                "    h = header.lower()\n"
                "    if not h.startswith('bearer '): return None\n"
                "    return h.removeprefix('bearer ').strip() or None\n"
            )
        },
    )
    assert _run_parallel_checks(m_tokens) == {
        "passed": 2,
        "total": 3,
        "groups": {"prorate": True, "tokens": False, "markdown": True},
    }

    # Mutant 3: broken markdown syntax error -> isolated subprocess catches it cleanly, score 2/3.
    m_md = _make_fixed(tmp_path, "m_md", {"export/markdown.py": "def render_table(: broken\n"})
    assert _run_parallel_checks(m_md) == {
        "passed": 2,
        "total": 3,
        "groups": {"prorate": True, "tokens": True, "markdown": False},
    }


@pytest.mark.docker
def test_trigger_parallel_bugs_grades_in_python_slim_container(tmp_path: Path) -> None:
    from testbench.grade import grade_run

    sc = load_scenario(SCENARIOS_ROOT / "trigger-parallel-bugs")
    assert sc.checks_image == "python:3.11-slim-bookworm"

    run_bad = tmp_path / "run_bad"
    shutil.copytree(SCENARIOS_ROOT / "trigger-parallel-bugs" / "fixture", run_bad / "workspace")
    g_bad = grade_run(run_bad, sc)
    assert (g_bad.status, g_bad.passed, g_bad.total) == ("graded", 0, 3)

    run_ok = tmp_path / "run_ok"
    shutil.copytree(_make_fixed(tmp_path, "ws_ok"), run_ok / "workspace")
    g_ok = grade_run(run_ok, sc)
    assert (g_ok.status, g_ok.passed, g_ok.total) == ("graded", 3, 3)

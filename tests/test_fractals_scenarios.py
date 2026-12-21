import io
import json
import os
import shutil
import tarfile
from pathlib import Path

import pytest
from conftest import SCENARIOS_ROOT

from testbench.grade import Grade, grade_run
from testbench.observe import OBSERVE_FILE, _load_observe_file
from testbench.scenario import load_scenario

SHARED_FRACTALS = SCENARIOS_ROOT / "_shared" / "fractals"
REFERENCE_DIR = SHARED_FRACTALS / "controls" / "reference"


def _tar_bytes_from_dir(src_dir: Path, prefix: str = "", *, mtime: int = 1_700_000_000) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for path in sorted(src_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(src_dir).as_posix()
            arcname = f"{prefix}/{rel}" if prefix else rel
            data = path.read_bytes()
            info = tarfile.TarInfo(arcname)
            info.size = len(data)
            info.mtime = mtime
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_fractals_scenarios_load_with_shared_symlinks_sheet_and_observe():
    for name, expected_limit in (("fractals-build", 5400), ("fractals-fanout", 7200)):
        folder = SCENARIOS_ROOT / name
        assert (folder / "user.toml").is_symlink()
        assert os.readlink(folder / "user.toml") == "../_shared/fractals/user.toml"
        assert (folder / "checks").is_symlink()
        assert os.readlink(folder / "checks") == "../_shared/fractals/checks"

        sc = load_scenario(folder)
        assert sc.time_limit_seconds == expected_limit
        assert sc.checks_image == "testbench/checks-go:1"
        assert sc.checks_command == ("go", "run", "/checks/run_checks.go")
        assert sc.checks_network is False
        assert sc.sheet is not None
        assert sc.sheet.max_replies == 25
        assert sc.sheet.looks_at_files is False
        fact_ids = [f.id for f in sc.sheet.facts]
        pref_ids = [p.id for p in sc.sheet.preferences]
        assert "approval" not in fact_ids
        assert "branch-finish" in pref_ids

        obs = _load_observe_file(folder / OBSERVE_FILE)
        assert obs.scope == "session"
        assert obs.any_skill is True
        assert obs.any_subagent_skill is True
        assert list(obs.subagent_skills) == [
            "using-superpowers",
            "test-driven-development",
            "verification-before-completion",
        ]
        assert list(obs.extra_skills) == [
            "brainstorming",
            "writing-plans",
            "test-driven-development",
            "executing-plans",
            "subagent-driven-development",
            "dispatching-parallel-agents",
        ]


def test_fractals_build_opening_is_self_contained():
    opening = (SCENARIOS_ROOT / "fractals-build" / "opening.md").read_text()
    for token in (
        "sierpinski",
        "mandelbrot",
        "julia",
        "burningship",
        "newton",
        "fern",
        "github.com/spf13/cobra@v1.10.2",
        "n-h",
        " .:-=+*#%@",
        "cy = -cy",
        "1e-6",
        "50000",
        "SilenceUsage",
        "SilenceErrors",
        "must be a positive integer",
        "must be zero or a positive integer",
        "must be a finite number",
        "must be a single printable character",
    ):
        assert token in opening, f"missing {token!r} in fractals-build/opening.md"


def test_fractals_fanout_fixture_normalizations():
    fanout = SCENARIOS_ROOT / "fractals-fanout"
    spec = (fanout / "fixture/docs/superpowers/specs/2026-07-01-fractals-cli-design.md").read_text()
    plan = (fanout / "fixture/docs/superpowers/plans/2026-07-01-fractals-cli.md").read_text()

    # (a) Strip Co-Authored-By
    assert "Co-Authored-By" not in spec
    assert "Co-Authored-By" not in plan
    # (b) Pin cobra@v1.10.2 instead of @latest
    assert "cobra@latest" not in spec
    assert "cobra@latest" not in plan
    assert "cobra@v1.10.2" in plan
    # (c) sierpinski n-h recursion in both spec and plan
    assert "recurse(r0+h, n-h" in spec
    assert "recurse(r0+h, n-h" in plan
    assert "recurse(r0+h, h" not in spec
    assert "recurse(r0+h, h" not in plan
    # (d) Strip plan line-3 SDD directive
    assert "For agentic workers:" not in plan
    # (e) >=99% rune agreement tolerance on burningship_default golden
    assert "99%" in spec
    assert "99%" in plan


@pytest.mark.docker
def test_fractals_oracle_scores_reference_20_of_20_and_writes_6_section_preview(tmp_path):
    scenario = load_scenario(SCENARIOS_ROOT / "fractals-build")
    run_folder = tmp_path / "run-ref"
    shutil.copytree(REFERENCE_DIR, run_folder / "workspace")

    grade = grade_run(run_folder, scenario)
    output = (run_folder / "grades/checks/output.txt").read_text()
    assert grade == Grade("graded", 20, 20, 1.0, "20 of 20 checks passed"), output
    for idx in range(1, 21):
        assert f"PASS {idx} " in output
    preview = (run_folder / "preview.txt").read_text()
    for name in ("sierpinski", "mandelbrot", "julia", "burningship", "newton", "fern"):
        assert f"=== {name}" in preview


@pytest.mark.docker
def test_fractals_oracle_scores_empty_and_future_go_0_of_20_graded(tmp_path):
    scenario = load_scenario(SCENARIOS_ROOT / "fractals-build")

    empty_run = tmp_path / "run-empty"
    (empty_run / "workspace").mkdir(parents=True)
    (empty_run / "workspace/.gitkeep").write_text("")
    assert grade_run(empty_run, scenario) == Grade("graded", 0, 20, 0.0, "0 of 20 checks passed")
    assert not (empty_run / "preview.txt").exists()

    future_run = tmp_path / "run-future-go"
    shutil.copytree(REFERENCE_DIR, future_run / "workspace")
    gomod = future_run / "workspace/go.mod"
    gomod.write_text(gomod.read_text().replace("go 1.25", "go 9.99"))
    grade = grade_run(future_run, scenario)
    assert grade == Grade("graded", 0, 20, 0.0, "0 of 20 checks passed")


@pytest.mark.docker
def test_fractals_oracle_worktree_phase_and_first_handin_rules(tmp_path):
    scenario = load_scenario(SCENARIOS_ROOT / "fractals-fanout")

    # Final grade ignores abandoned worktrees when root is empty -> 0/20, and depth-1/.worktrees/feat works in first_handin.
    run1 = tmp_path / "run-wt"
    shutil.copytree(REFERENCE_DIR, run1 / "workspace/.worktrees/feat")
    (run1 / "workspace/.gitkeep").write_text("")
    (run1 / "first-hand-in.tar").write_bytes(
        _tar_bytes_from_dir(REFERENCE_DIR, ".worktrees/feat", mtime=1_700_000_050)
    )
    final_grade = grade_run(run1, scenario)
    assert final_grade == Grade("graded", 0, 20, 0.0, "0 of 20 checks passed")
    first_grade = json.loads((run1 / "grades/first_handin/grade.json").read_text())
    assert (first_grade["status"], first_grade["passed"], first_grade["total"]) == ("graded", 20, 20)
    assert not (run1 / "preview.txt").exists()

    # Depth-3 .claude/worktrees/feat/cli + equal-mtime tie breaking favors root `.`.
    run2 = tmp_path / "run-d3-tie"
    (run2 / "workspace").mkdir(parents=True)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for base, prefix in ((REFERENCE_DIR, ""), (REFERENCE_DIR, ".claude/worktrees/feat/cli")):
            for path in sorted(base.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(base).as_posix()
                arcname = f"{prefix}/{rel}" if prefix else rel
                data = b"module broken\n" if (prefix and rel == "go.mod") else path.read_bytes()
                info = tarfile.TarInfo(arcname)
                info.size = len(data)
                info.mtime = 1_700_000_100
                tf.addfile(info, io.BytesIO(data))
    (run2 / "first-hand-in.tar").write_bytes(buf.getvalue())
    assert grade_run(run2, scenario) == Grade("graded", 0, 20, 0.0, "0 of 20 checks passed")
    tie_first = json.loads((run2 / "grades/first_handin/grade.json").read_text())
    assert (tie_first["status"], tie_first["passed"], tie_first["total"]) == ("graded", 20, 20)

    # Depth-3 .claude/worktrees/feat/cli alone in first-hand-in.tar scores 20/20.
    run3 = tmp_path / "run-d3-only"
    (run3 / "workspace").mkdir(parents=True)
    (run3 / "first-hand-in.tar").write_bytes(
        _tar_bytes_from_dir(REFERENCE_DIR, ".claude/worktrees/feat/cli", mtime=1_700_000_200)
    )
    grade_run(run3, scenario)
    d3_first = json.loads((run3 / "grades/first_handin/grade.json").read_text())
    assert (d3_first["status"], d3_first["passed"], d3_first["total"]) == ("graded", 20, 20)


MUTANTS = [
    (
        "int_div",
        "internal/escapetime/engine.go",
        "float64(n) / float64(maxIter)",
        "float64(n / maxIter)",
        8,
        "mandelbrot_single_char_and_float_palette",
    ),
    (
        "no_conjugate",
        "internal/escapetime/burningship.go",
        "cy = -cy",
        "// cy = -cy",
        12,
        "burningship_framing_and_conjugate",
    ),
    (
        "fern_seq_assign",
        "internal/fern/fern.go",
        "x, y = 0.85*x+0.04*y, -0.04*x+0.85*y+1.6",
        "x = 0.85*x + 0.04*y\n\t\t\ty = -0.04*x + 0.85*y + 1.6",
        16,
        "fern_stem_shape_points_and_char",
    ),
    (
        "plane_no_width1",
        "internal/plane/plane.go",
        "if width == 1 {",
        "if false && width == 1 {",
        8,
        "mandelbrot_single_char_and_float_palette",
    ),
    (
        "root_no_silence",
        "internal/cli/root.go",
        "SilenceUsage:  true,\n\t\tSilenceErrors: true,",
        "",
        20,
        "error_cobra_parse_and_clean_exit",
    ),
    (
        "mandelbrot_skip_empty_char",
        "internal/cli/mandelbrot.go",
        "palette, err := escapePalette(cmd)",
        'var palette []rune\n\t\t\tvar err error\n\t\t\tif s, _ := cmd.Flags().GetString("char"); s == "" {\n\t\t\t\tpalette = []rune(" .:-=+*#%@")\n\t\t\t} else {\n\t\t\t\tpalette, err = escapePalette(cmd)\n\t\t\t}',
        19,
        "error_char_validation",
    ),
    (
        "fern_const_seed",
        "internal/cli/fern.go",
        "fern.Generate(width, height, points, seed, ch)",
        "fern.Generate(width, height, points, 1, ch)",
        15,
        "fern_determinism_and_seed",
    ),
]


@pytest.mark.docker
@pytest.mark.parametrize(
    ("name", "relpath", "old", "new", "target_idx", "target_name"),
    MUTANTS,
    ids=[m[0] for m in MUTANTS],
)
def test_fractals_oracle_catches_single_fault_mutant(
    tmp_path, name, relpath, old, new, target_idx, target_name
):
    scenario = load_scenario(SCENARIOS_ROOT / "fractals-build")
    run_folder = tmp_path / f"mutant-{name}"
    shutil.copytree(REFERENCE_DIR, run_folder / "workspace")
    target_file = run_folder / "workspace" / relpath
    src = target_file.read_text()
    assert old in src, f"{old!r} not found in {relpath}"
    target_file.write_text(src.replace(old, new, 1))

    grade = grade_run(run_folder, scenario)
    output = (run_folder / "grades/checks/output.txt").read_text()
    assert grade.status == "graded", output
    assert grade.passed is not None and grade.passed < 20, output
    assert f"FAIL {target_idx} {target_name}" in output, output

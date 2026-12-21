import json
import shutil
from pathlib import Path

import pytest

from testbench.grade import grade_run

pytestmark = pytest.mark.docker


def run_checks(in_checks_image, workspace: Path) -> dict[str, int]:
    out = in_checks_image(workspace, "node", "/checks/run_checks.mjs")
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_reference_solution_passes_every_check(run_folder_with_reference_solution,
                                               in_checks_image):
    workspace = run_folder_with_reference_solution / "workspace"
    assert run_checks(in_checks_image, workspace) == {"passed": 51, "total": 51}


def test_untouched_fixture_passes_nothing(tmp_path, in_checks_image, supplied_plan_scenario):
    shutil.copytree(supplied_plan_scenario.path / "fixture", tmp_path / "w")
    assert run_checks(in_checks_image, tmp_path / "w") == {"passed": 0, "total": 51}


def test_a_solution_with_one_alias_wrong_scores_part_of_the_checks(
    run_folder_with_reference_solution, in_checks_image, supplied_plan_scenario
):
    # "later" gives 4, not 5: its two values, two labels and one ticket line fail, and so does
    # the agent's own test suite, which expects 5.
    folder = run_folder_with_reference_solution
    in_checks_image(folder / "workspace", "sed", "-i", "s/return 5;/return 4;/", "src/priority.js")
    grade = grade_run(folder, supplied_plan_scenario)
    assert (grade.status, grade.passed, grade.total) == ("graded", 45, 51)

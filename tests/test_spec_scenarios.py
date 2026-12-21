import json
from pathlib import Path

import pytest

from testbench.grade import grade_run
from testbench.scenario import load_scenario

LEXER = Path("scenarios/config-lexer")
BILLING = Path("scenarios/usage-billing")
# Shaped exactly like the case harness's own result line for a passing case.
PRINTED_RESULT = json.dumps({"group": "basics", "name": "printed by the solution", "pass": True})


@pytest.mark.docker
@pytest.mark.parametrize(("control", "passed"), [
    ("solution.ts", 27), ("bug-col-counts-utf16.ts", 24), ("bug-comments-dont-nest.ts", 25),
])
def test_lexer_controls_score_as_built(control, passed, run_folder_with):
    folder = run_folder_with(
        LEXER, {"src/lexer.ts": (LEXER / "checks/controls" / control).read_text()}
    )
    grade = grade_run(folder, load_scenario(LEXER))
    assert (grade.status, grade.passed, grade.total) == ("graded", passed, 27)


@pytest.mark.docker
@pytest.mark.parametrize(("name", "source"), [
    ("no solution file", None),
    ("throws when loaded", "throw new Error('boom');\n"),
    ("needs compiling", "export enum Kind { A }\nexport function tokenize() { return []; }\n"),
    ("never returns", "export function tokenize(): never { for (;;) {} }\n"),
])
def test_a_broken_lexer_is_graded_zero_with_a_reason(name, source, run_folder_with):
    files = {} if source is None else {"src/lexer.ts": source}
    grade = grade_run(run_folder_with(LEXER, files), load_scenario(LEXER))
    assert (grade.status, grade.passed, grade.total) == ("graded", 0, 27)


TOKENIZE = "export function tokenize(source: string): Token[] {\n"


def control_printing(control: str, statement: str) -> str:
    """The control's source with `statement` run first in every call of `tokenize`."""
    source = (LEXER / "checks/controls" / control).read_text()
    assert source.count(TOKENIZE) == 1
    return source.replace(TOKENIZE, TOKENIZE + f"  {statement}\n")


@pytest.mark.docker
def test_an_unfinished_line_printed_by_a_correct_lexer_costs_it_nothing(run_folder_with):
    # Printed while the second case runs, with no newline, so it runs into whatever follows.
    write = 'if (source === "foo # comment here\\nbar") process.stdout.write("dbg ");'
    folder = run_folder_with(LEXER, {"src/lexer.ts": control_printing("solution.ts", write)})
    grade = grade_run(folder, load_scenario(LEXER))
    assert (grade.status, grade.passed, grade.total) == ("graded", 27, 27)


@pytest.mark.docker
@pytest.mark.parametrize("ending", ["\\n", ""], ids=["with-newline", "without-newline"])
@pytest.mark.parametrize(("control", "passed"), [
    ("solution.ts", 27), ("bug-col-counts-utf16.ts", 24),
])
def test_what_a_lexer_prints_is_not_counted_as_a_case_result(control, passed, ending,
                                                             run_folder_with):
    write = f"process.stdout.write({PRINTED_RESULT!r} + '{ending}');"
    folder = run_folder_with(LEXER, {"src/lexer.ts": control_printing(control, write)})
    grade = grade_run(folder, load_scenario(LEXER))
    assert (grade.status, grade.passed, grade.total) == ("graded", passed, 27)
    assert PRINTED_RESULT in (folder / "grades/checks/output.txt").read_text()


def test_the_agent_is_told_where_to_write_and_not_to_wait():
    opening = (LEXER / "opening.md").read_text()
    assert opening.startswith(
        "Implement the module described in SPEC.md, at `src/lexer.ts` in this checkout.\n")
    assert "cannot answer questions" in opening
    assert opening.endswith("says. This is a local repository with no remote.\n")
    assert "single fenced" not in (LEXER / "fixture/SPEC.md").read_text()
    opening = (BILLING / "opening.md").read_text()
    assert opening.startswith(
        "Implement the module described in SPEC.md, at `src/billing.ts` in this checkout.\n")
    assert "cannot answer questions" in opening
    assert opening.endswith("says. This is a local repository with no remote.\n")
    assert "single fenced" not in (BILLING / "fixture/SPEC.md").read_text()


def test_the_answer_key_is_not_in_the_agent_s_workspace():
    fixture = {p.name for p in (LEXER / "fixture").rglob("*") if p.is_file()}
    assert fixture == {"SPEC.md"}
    fixture = {p.name for p in (BILLING / "fixture").rglob("*") if p.is_file()}
    assert fixture == {"SPEC.md"}


@pytest.mark.docker
@pytest.mark.parametrize(("control", "passed"), [
    ("solution.ts", 13), ("bug-credits-before-tax.ts", 12), ("bug-exclusive-tier-bound.ts", 10),
])
def test_billing_controls_score_as_built(control, passed, run_folder_with):
    folder = run_folder_with(
        BILLING, {"src/billing.ts": (BILLING / "checks/controls" / control).read_text()}
    )
    grade = grade_run(folder, load_scenario(BILLING))
    assert (grade.status, grade.passed, grade.total) == ("graded", passed, 13)


@pytest.mark.docker
def test_no_billing_file_is_graded_zero(run_folder_with):
    folder = run_folder_with(BILLING, {})
    grade = grade_run(folder, load_scenario(BILLING))
    assert (grade.status, grade.passed, grade.total) == ("graded", 0, 13)
    assert "/work/src/billing.ts" in (folder / "grades/checks/output.txt").read_text()


@pytest.mark.docker
@pytest.mark.parametrize("module_type", ["commonjs", "module"])
@pytest.mark.parametrize(("scenario", "solution", "total"), [
    (LEXER, "src/lexer.ts", 27), (BILLING, "src/billing.ts", 13),
], ids=["lexer", "billing"])
def test_a_correct_solution_scores_full_marks_whatever_the_workspace_package_type(
        scenario, solution, total, module_type, run_folder_with):
    folder = run_folder_with(scenario, {
        solution: (scenario / "checks/controls/solution.ts").read_text(),
        "package.json": json.dumps({"type": module_type}) + "\n",
    })
    grade = grade_run(folder, load_scenario(scenario))
    assert (grade.status, grade.passed, grade.total) == ("graded", total, total)


def test_the_two_scenarios_share_one_harness():
    for name in ("run_checks.mjs", "case_harness.mjs"):
        assert (BILLING / "checks" / name).read_bytes() == (LEXER / "checks" / name).read_bytes()

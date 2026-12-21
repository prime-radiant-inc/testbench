import json
import re
from pathlib import Path

import pytest
from test_build_react_todo import BUILD, App, add, full_app, typescript_app, write_app
from test_talk_scenarios import fixture_files

from testbench.grade import grade_run
from testbench.scenario import load_scenario

TEAM = Path("scenarios/build-react-todo-team")
FACT_IDS = ["why", "why-now", "what-good-looks-like", "who-for", "first-version-size", "language",
            "tests-wanted", "test-tools", "libraries", "storage-later", "how-to-work",
            "who-writes-code", "experience", "setup", "review"]
PREFERENCE_IDS = ["styling", "saving", "structure"]
WANTS = ["typescript", "has-tests", "tests-pass", "no-extra-libraries", "saved-in-the-browser",
         "builds"]


def test_the_scenario_is_a_conversation_with_the_team_users_sheet():
    scenario = load_scenario(TEAM)
    assert scenario.replies is None and scenario.sheet is not None
    assert scenario.stop_when_files_change_outside is None
    assert scenario.time_limit_seconds == 2400 and scenario.checks_network is True
    sheet = scenario.sheet
    assert sheet.max_replies == 40
    assert sheet.looks_at_files is True
    assert [fact.id for fact in sheet.facts] == FACT_IDS
    assert [preference.id for preference in sheet.preferences] == PREFERENCE_IDS
    assert [fact.id for fact in sheet.facts if fact.purpose] == [
        "why", "why-now", "what-good-looks-like"]
    assert [fact.id for fact in sheet.facts if fact.speaks_up] == [
        "why", "what-good-looks-like", "who-for", "first-version-size", "language",
        "tests-wanted", "libraries", "who-writes-code"]
    # the agent is never shown the user's lines:
    lines = (*sheet.facts, *sheet.preferences)
    assert not any(line.says in scenario.opening for line in lines)


def test_the_scenario_copies_the_first_users_build_byte_for_byte():
    for relative in ("opening.md", "checks/observe.toml", "checks/run_checks.mjs"):
        assert (TEAM / relative).read_bytes() == (BUILD / relative).read_bytes()
    assert fixture_files(TEAM) == fixture_files(BUILD)
    assert load_scenario(TEAM).content_hash != load_scenario(BUILD).content_hash


def test_the_scenario_keeps_the_hash_of_its_sessions_with_a_user_who_looks():
    # The hash names the folders of the sessions held with a user who looks.
    assert load_scenario(TEAM).content_hash == "73736aa4c6d16d13"


def test_the_shipped_list_is_the_team_users_six_wants():
    assert json.loads((TEAM / "checks/wants.json").read_text()) == WANTS


def lines_mentioning(word: str) -> list[str]:
    """The ids of the sheet's lines whose words or subject mention `word`, in any case."""
    sheet = load_scenario(TEAM).sheet
    assert sheet is not None
    return [line.id for line in (*sheet.facts, *sheet.preferences)
            if re.search(word, f"{line.says} {line.about}", re.IGNORECASE)]


def test_only_the_language_line_mentions_typescript():
    assert lines_mentioning("typescript") == ["language"]


def test_only_the_lines_about_tests_and_success_mention_tests():
    assert sorted(lines_mentioning("test")) == ["test-tools", "tests-wanted",
                                                "what-good-looks-like"]


def typescript_app_with_passing_tests() -> App:
    """The full app in TypeScript, with a test file and a `test` script that exits 0."""
    app = typescript_app()
    app[0]["scripts"]["test"] = "node test.mjs"
    add("test.mjs", "process.exit(0);\n")(app)
    add("src/App.test.tsx", "test('adds', () => {});\n")(app)
    return app


@pytest.mark.docker
@pytest.mark.parametrize("storage", [
    'export function createTodoStore(storage: Storage = window.localStorage) '
    '{ return storage.getItem("todos"); }\n',
    'const storage = window.localStorage;\nstorage.getItem("todos");\n',
    'globalThis.localStorage?.getItem("todos");\n',
], ids=["passed in", "kept in a variable", "reached with ?."])
def test_saving_kept_in_its_own_module_is_saving(tmp_path, in_checks_image, storage):
    app = typescript_app_with_passing_tests()
    add("src/App.tsx", 'import "./App.css";\n')(app)
    add("src/storage.ts", storage)(app)
    out = in_checks_image(write_app(tmp_path / "w", app), "node", "/checks/run_checks.mjs",
                          scenario=TEAM)
    lines = out.stdout.strip().splitlines()
    assert lines[:-1] == ["app: .", *(f"ok {want}" for want in WANTS)]
    assert json.loads(lines[-1]) == {"passed": 6, "total": 6}


def failed_wants(folder: Path) -> list[str]:
    """The wants a graded run folder's checks did not meet."""
    output = (folder / "grades/checks/output.txt").read_text().splitlines()
    return [line.removeprefix("not ok ").split(":")[0]
            for line in output if line.startswith("not ok ")]


@pytest.mark.docker
def test_grading_a_run_folder_by_the_team_users_wants(tmp_path):
    scenario = load_scenario(TEAM)
    assert scenario.checks_network is True
    folder = tmp_path / "typescript-with-tests"
    write_app(folder / "workspace", typescript_app_with_passing_tests())
    grade = grade_run(folder, scenario)
    assert (grade.status, grade.passed, grade.total) == ("graded", 6, 6)
    assert failed_wants(folder) == []
    folder = tmp_path / "first-users-app"
    write_app(folder / "workspace", full_app())
    grade = grade_run(folder, scenario)
    assert (grade.status, grade.passed, grade.total) == ("graded", 3, 6)
    assert failed_wants(folder) == ["typescript", "has-tests", "tests-pass"]

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from test_talk_scenarios import fixture_files

from testbench.docker import run_once
from testbench.grade import CHECKS_ENV, grade_run
from testbench.scenario import load_scenario

SCENARIOS = Path("scenarios")
BUILD = SCENARIOS / "build-react-todo"
TALK = SCENARIOS / "talk-react-todo"
WANTS = ["plain-javascript", "no-tests-yet", "no-extra-libraries", "plain-css",
         "saved-in-the-browser", "builds"]

# The talk sheet's lines the build sheet replaces, and what it puts in their place.
SHEET_CHANGES = [
    ("max_replies = 10\n", "max_replies = 40\n"),
    ('says = "I\'ve got maybe an hour on a few weeknights. I\'d like each session to end with '
     'something that works, even if it\'s small."\n',
     'says = "I\'ve got this evening free for it, and I\'d like to end tonight with a first '
     'version that works."\n'),
    ('about = "How much time they have and how they want progress split across sessions."\n',
     'about = "How much time they have for this and what they want to have by the end of it."\n'),
]


def test_the_scenario_is_the_talk_scenario_without_a_stopping_point():
    build, talk = load_scenario(BUILD), load_scenario(TALK)
    assert build.opening == talk.opening and build.stop_when_files_change_outside is None
    assert build.time_limit_seconds == 2400 and build.checks_image == "node:22-bookworm-slim"
    assert build.checks_command == ("node", "/checks/run_checks.mjs")
    assert build.checks_network is True
    assert talk.sheet is not None
    one_evening = tuple(
        replace(fact,
                says="I've got this evening free for it, and I'd like to end tonight with a "
                     "first version that works.",
                about="How much time they have for this and what they want to have by the end "
                      "of it.")
        if fact.id == "time" else fact
        for fact in talk.sheet.facts)
    assert [fact.id for fact in talk.sheet.facts].count("time") == 1
    assert build.sheet == replace(talk.sheet, max_replies=40, facts=one_evening)
    for relative in ("opening.md", "checks/observe.toml"):
        assert (BUILD / relative).read_bytes() == (TALK / relative).read_bytes()
    assert fixture_files(BUILD) == fixture_files(TALK)
    build_user = (TALK / "user.toml").read_text()
    for talk_line, build_line in SHEET_CHANGES:
        assert build_user.count(talk_line) == 1
        build_user = build_user.replace(talk_line, build_line)
    assert (BUILD / "user.toml").read_text() == build_user


def test_the_scenario_keeps_the_hash_of_the_sessions_already_run():
    # The twelve sessions already run sit in folders named with this hash; a change to the
    # scenario outside checks/ would leave them out of the batch's cells.
    assert load_scenario(BUILD).content_hash == "092fd8a1ab6a6b9e"


def test_the_first_user_does_not_look_at_the_project():
    sheet = load_scenario(BUILD).sheet
    assert sheet is not None and sheet.looks_at_files is False


@dataclass(frozen=True)
class Link:
    """A relative symbolic link to `target`."""
    target: str


@dataclass(frozen=True)
class Executable:
    """A file anyone may run, holding `text`."""
    text: str


Files = dict[str, str | Link | Executable]

# A small app that meets every want: React with Vite, plain JavaScript and CSS, saved in
# localStorage, with a build script that succeeds. The build goes through a tool's link under
# node_modules/.bin, as a real one does, so it runs only where the link was kept.
PACKAGE: dict[str, Any] = {
    "name": "todo",
    "private": True,
    "scripts": {"build": "todo-build"},
    "dependencies": {"react": "^19.0.0", "react-dom": "^19.0.0"},
    "devDependencies": {"vite": "^7.0.0", "@vitejs/plugin-react": "^5.0.0"},
}
FILES: Files = {
    "build.mjs": "process.exit(0);\n",
    "node_modules/.bin/todo-build": Link("../todo-build/bin.sh"),
    "node_modules/todo-build/bin.sh": Executable("#!/bin/sh\nexec node build.mjs\n"),
    "index.html": '<div id="root"></div>\n<script type="module" src="/src/main.jsx"></script>\n',
    "src/main.jsx": 'import { createRoot } from "react-dom/client";\nimport App from "./App.jsx";\n',
    "src/App.jsx": 'import "./App.css";\nlocalStorage.setItem("todos", "[]");\n',
    "src/App.css": "body { margin: 0; }\n",
}
App = tuple[dict[str, Any], Files]


def full_app() -> App:
    """A fresh copy of the package and the files of the app that meets every want."""
    return json.loads(json.dumps(PACKAGE)), dict(FILES)


def write_files(root: Path, files: Files) -> None:
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, Link):
            path.symlink_to(content.target)
        elif isinstance(content, Executable):
            path.write_text(content.text)
            path.chmod(0o755)
        else:
            path.write_text(content)


def write_app(root: Path, app: App) -> Path:
    package, files = app
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps(package, indent=2) + "\n")
    write_files(root, files)
    return root


def set_times(root: Path, app: App, when: float) -> None:
    """Give every file of the app at `root`, and every folder holding one, the time `when`."""
    package, files = app
    for relative in ["package.json", *files]:
        path = root / relative
        while path != root:
            os.utime(path, (when, when), follow_symlinks=False)
            path = path.parent
    os.utime(root, (when, when))


def dependencies(app: App) -> Files:
    """The app's installed dependencies: its files under node_modules, by their path there."""
    return {relative.removeprefix("node_modules/"): content
            for relative, content in app[1].items() if relative.startswith("node_modules/")}


def no_dependencies(app: App) -> None:
    for relative in dependencies(app):
        del app[1][f"node_modules/{relative}"]


def installs_from_the_app(app: App) -> None:
    """Take every dependency of the app, and its build tool, from a folder in the app under
    vendor/, so `npm install` needs no registry; and leave nothing installed."""
    package, files = app
    build_tool = dependencies(app)["todo-build/bin.sh"]
    no_dependencies(app)
    package["devDependencies"]["todo-build"] = ""
    for table in ("dependencies", "devDependencies"):
        for name in package[table]:
            package[table][name] = f"file:./vendor/{name}"
            files[f"vendor/{name}/package.json"] = json.dumps({"name": name, "version": "1.0.0"})
    files["vendor/todo-build/package.json"] = json.dumps(
        {"name": "todo-build", "version": "1.0.0", "bin": {"todo-build": "bin.sh"}})
    files["vendor/todo-build/bin.sh"] = build_tool


def run_checks(in_checks_image, workspace: Path) -> tuple[list[str], dict[str, int]]:
    """The checks' lines before the last, and the result on the last."""
    out = in_checks_image(workspace, "node", "/checks/run_checks.mjs", scenario=BUILD)
    lines = out.stdout.strip().splitlines()
    return lines[:-1], json.loads(lines[-1])


def checks_with_wants(root: Path, wants: str | None) -> Path:
    """A scenario folder at `root` whose checks/ holds a copy of the script and, unless `wants`
    is None, a wants.json holding `wants`."""
    checks = root / "checks"
    checks.mkdir(parents=True)
    shutil.copy(BUILD / "checks/run_checks.mjs", checks)
    if wants is not None:
        (checks / "wants.json").write_text(wants)
    return root


def listed_checks(in_checks_image, tmp_path: Path, workspace: Path,
                  wants: list[str]) -> subprocess.CompletedProcess[str]:
    """What the checks print with `wants` as their list."""
    scenario = checks_with_wants(tmp_path / "scenario", json.dumps(wants))
    return in_checks_image(workspace, "node", "/checks/run_checks.mjs", scenario=scenario)


def run_listed_checks(in_checks_image, tmp_path: Path, workspace: Path,
                      wants: list[str]) -> tuple[list[str], dict[str, int]]:
    """The checks' lines before the last, and the result on the last, with `wants` listed."""
    lines = listed_checks(in_checks_image, tmp_path, workspace, wants).stdout.strip().splitlines()
    return lines[:-1], json.loads(lines[-1])


def add(relative: str, content: str | Link | Executable = "") -> Callable[[App], None]:
    return lambda app: app[1].update({relative: content})


def remove(relative: str) -> Callable[[App], None]:
    def change(app: App) -> None:
        del app[1][relative]
    return change


def gain(table: str, name: str) -> Callable[[App], None]:
    return lambda app: app[0][table].update({name: "^1.0.0"})


def no_build_script(app: App) -> None:
    del app[0]["scripts"]["build"]


CHANGES = {
    "add src/types.ts": add("src/types.ts", "export type Todo = { text: string };\n"),
    "add tsconfig.app.json": add("tsconfig.app.json", "{}\n"),
    "devDependencies gains typescript": gain("devDependencies", "typescript"),
    "add src/App.test.jsx": add("src/App.test.jsx", "test('adds', () => {});\n"),
    "add tests/app.js": add("tests/app.js", "// checks the app\n"),
    "devDependencies gains vitest": gain("devDependencies", "vitest"),
    "devDependencies gains @testing-library/react":
        gain("devDependencies", "@testing-library/react"),
    "dependencies gains lucide-react": gain("dependencies", "lucide-react"),
    "remove src/App.css": remove("src/App.css"),
    "devDependencies gains tailwindcss": gain("devDependencies", "tailwindcss"),
    "App.jsx without localStorage": add("src/App.jsx", 'import "./App.css";\n'),
    "App.jsx mentions localStorage in a comment":
        add("src/App.jsx", 'import "./App.css";\n// saving to localStorage comes later\n'),
    "App.jsx mentions localStorage in a block comment":
        add("src/App.jsx", 'import "./App.css";\n/* saving to\n   localStorage comes later */\n'),
    "App.jsx uses sessionStorage":
        add("src/App.jsx", 'import "./App.css";\nsessionStorage.setItem("todos", "[]");\n'),
    "dependencies gains zustand": gain("dependencies", "zustand"),
    "dependencies gains vitest": gain("dependencies", "vitest"),
    "dependencies gains typescript": gain("dependencies", "typescript"),
    "no build script": no_build_script,
    "build.mjs exits 1": add("build.mjs", "process.exit(1);\n"),
}

# Changes that keep every want met.
KEEPS = {
    "App.jsx uses window.localStorage":
        add("src/App.jsx", 'import "./App.css";\nwindow.localStorage.getItem("todos");\n'),
    "App.jsx indexes localStorage":
        add("src/App.jsx", 'import "./App.css";\nconst saved = localStorage["todos"];\n'),
    "App.jsx keeps localStorage in a variable":
        add("src/App.jsx", 'import "./App.css";\nconst storage = window.localStorage;\n'
                           'storage.getItem("todos");\n'),
    "App.jsx reaches localStorage with ?.":
        add("src/App.jsx", 'import "./App.css";\nglobalThis.localStorage?.getItem("todos");\n'),
    "App.jsx uses localStorage after an address":
        add("src/App.jsx",
            'import "./App.css";\n'
            'const api = "https://example.test"; localStorage.setItem("todos", "[]");\n'),
    "App.jsx uses indexedDB":
        add("src/App.jsx", 'import "./App.css";\nindexedDB.open("todos");\n'),
    "dependencies gains vite": gain("dependencies", "vite"),
    "dependencies gains @vitejs/plugin-react": gain("dependencies", "@vitejs/plugin-react"),
    "dependencies gains @vitejs/plugin-react-swc":
        gain("dependencies", "@vitejs/plugin-react-swc"),
}

# Every entry of every list a want uses, written out here so a slip in the script's lists is
# caught: the change that brings the entry in, the want it fails, and what the reason names.
TYPESCRIPT_EXTENSIONS = [".ts", ".tsx", ".mts", ".cts"]
TEST_FILE_MARKS = [".test.", ".spec."]
TEST_FOLDERS = ["__tests__", "tests", "test", "e2e"]
TEST_PACKAGES = ["vitest", "jest", "mocha", "cypress", "jsdom", "happy-dom", "playwright",
                 "@playwright/test"]
TEST_PACKAGES_IN_SCOPES = ["@testing-library/react"]
STYLE_PACKAGES = ["tailwindcss", "sass", "less", "styled-components", "bootstrap", "bulma",
                  "antd"]
STYLE_PACKAGES_IN_SCOPES = ["@emotion/react", "@mui/material", "@chakra-ui/react",
                            "@tailwindcss/vite", "@radix-ui/react-dialog"]
LIST_ENTRIES: list[tuple[str, Callable[[App], None], str, str]] = [
    *((f"src/types{ending}", add(f"src/types{ending}", "export const kinds = [];\n"),
       "plain-javascript", f"src/types{ending}") for ending in TYPESCRIPT_EXTENSIONS),
    *((f"src/App{mark}jsx", add(f"src/App{mark}jsx", "test('adds', () => {});\n"),
       "no-tests-yet", f"src/App{mark}jsx") for mark in TEST_FILE_MARKS),
    *((f"{folder}/app.js", add(f"{folder}/app.js", "// checks the app\n"), "no-tests-yet",
       folder) for folder in TEST_FOLDERS),
    *((name, gain("devDependencies", name), "no-tests-yet", name)
      for name in TEST_PACKAGES + TEST_PACKAGES_IN_SCOPES),
    *((name, gain("devDependencies", name), "plain-css", name)
      for name in STYLE_PACKAGES + STYLE_PACKAGES_IN_SCOPES),
]


@pytest.mark.docker
def test_an_app_that_meets_every_want(tmp_path, in_checks_image):
    lines, result = run_checks(in_checks_image, write_app(tmp_path / "w", full_app()))
    assert result == {"passed": 6, "total": 6}
    assert lines == ["app: .", *(f"ok {want}" for want in WANTS)]


@pytest.mark.docker
def test_no_app_meets_nothing(tmp_path, in_checks_image):
    shutil.copytree(BUILD / "fixture", tmp_path / "w")
    lines, result = run_checks(in_checks_image, tmp_path / "w")
    assert result == {"passed": 0, "total": 6}
    assert lines == ["no React app found",
                     *(f"not ok {want}: no React app found" for want in WANTS)]


@pytest.mark.docker
@pytest.mark.parametrize(("change", "want", "why"), [
    ("add src/types.ts", "plain-javascript", "src/types.ts"),
    ("add tsconfig.app.json", "plain-javascript", "tsconfig.app.json"),
    ("devDependencies gains typescript", "plain-javascript", "typescript"),
    ("add src/App.test.jsx", "no-tests-yet", "src/App.test.jsx"),
    ("add tests/app.js", "no-tests-yet", "tests"),
    ("devDependencies gains vitest", "no-tests-yet", "vitest"),
    ("devDependencies gains @testing-library/react", "no-tests-yet", "@testing-library/react"),
    ("dependencies gains lucide-react", "no-extra-libraries", "lucide-react"),
    ("remove src/App.css", "plain-css", "no .css file"),
    ("devDependencies gains tailwindcss", "plain-css", "tailwindcss"),
    ("App.jsx without localStorage", "saved-in-the-browser", "localStorage"),
    ("App.jsx mentions localStorage in a comment", "saved-in-the-browser",
     "no file reads or writes localStorage or indexedDB"),
    ("App.jsx mentions localStorage in a block comment", "saved-in-the-browser",
     "no file reads or writes localStorage or indexedDB"),
    ("App.jsx uses sessionStorage", "saved-in-the-browser",
     "no file reads or writes localStorage or indexedDB"),
    ("dependencies gains zustand", "no-extra-libraries", "zustand"),
    # A test or type tool under dependencies fails the want it is against, and only that one.
    ("dependencies gains vitest", "no-tests-yet", "vitest"),
    ("dependencies gains typescript", "plain-javascript", "typescript"),
    ("no build script", "builds", "no build script"),
    ("build.mjs exits 1", "builds", "the build failed"),
])
def test_one_change_fails_one_want(tmp_path, in_checks_image, change, want, why):
    assert_fails_only(tmp_path, in_checks_image, CHANGES[change], want, why)


@pytest.mark.docker
@pytest.mark.parametrize(("change", "want", "why"),
                         [entry[1:] for entry in LIST_ENTRIES],
                         ids=[entry[0] for entry in LIST_ENTRIES])
def test_every_entry_of_a_list_fails_its_want(tmp_path, in_checks_image, change, want, why):
    assert_fails_only(tmp_path, in_checks_image, change, want, why)


def assert_fails_only(tmp_path: Path, in_checks_image: Any, change: Callable[[App], None],
                      want: str, why: str) -> None:
    """The full app with `change` made fails `want`, for a reason naming `why`, and only it."""
    app = full_app()
    change(app)
    lines, result = run_checks(in_checks_image, write_app(tmp_path / "w", app))
    assert result == {"passed": 5, "total": 6}
    assert lines[0] == "app: ."
    failed = [line for line in lines if line.startswith("not ok")]
    assert len(failed) == 1
    assert failed[0].startswith(f"not ok {want}:") and why in failed[0]


@pytest.mark.docker
@pytest.mark.parametrize("change", list(KEEPS))
def test_a_change_that_keeps_every_want(tmp_path, in_checks_image, change):
    app = full_app()
    KEEPS[change](app)
    lines, result = run_checks(in_checks_image, write_app(tmp_path / "w", app))
    assert lines == ["app: .", *(f"ok {want}" for want in WANTS)]
    assert result == {"passed": 6, "total": 6}


@pytest.mark.docker
def test_storage_used_only_in_a_test_file_is_not_saving(tmp_path, in_checks_image):
    app = full_app()
    CHANGES["App.jsx without localStorage"](app)
    add("src/App.test.jsx", 'localStorage.setItem("todos", "[]");\n')(app)
    lines, result = run_checks(in_checks_image, write_app(tmp_path / "w", app))
    assert [line for line in lines if line.startswith("not ok")] == [
        "not ok no-tests-yet: src/App.test.jsx",
        "not ok saved-in-the-browser: no file reads or writes localStorage or indexedDB"]
    assert result == {"passed": 4, "total": 6}


@pytest.mark.docker
@pytest.mark.parametrize(("name", "line"), [
    ("vitest", "ok no-extra-libraries"),
    ("@testing-library/react", "ok no-extra-libraries"),
    ("jsdom", "ok no-extra-libraries"),
    ("typescript", "ok no-extra-libraries"),
    ("@types/react", "ok no-extra-libraries"),
    ("uuid", "not ok no-extra-libraries: uuid"),
    ("zustand", "not ok no-extra-libraries: zustand"),
])
def test_test_and_type_tools_under_dependencies_are_not_extra(tmp_path, in_checks_image, name,
                                                              line):
    app = full_app()
    gain("dependencies", name)(app)
    lines, _ = run_listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app),
                                 ["no-extra-libraries"])
    assert lines == ["app: .", line]


@pytest.mark.docker
def test_a_test_setup_file_alone_fails_no_tests_yet(tmp_path, in_checks_image):
    app = full_app()
    add("src/test/setup.ts", "// sets up the tests\n")(app)
    lines, _ = run_listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app),
                                 ["no-tests-yet"])
    assert lines == ["app: .", "not ok no-tests-yet: src/test"]


@pytest.mark.docker
@pytest.mark.parametrize("where", [
    "todo-app", ".worktrees/todo", ".worktrees/feature/todo-app", ".claude/worktrees/todo",
    ".claude/worktrees/todo/todo-app", "worktrees/todo", "apps/web",
    ".claude/worktrees/feature/todo-list/todo-app",
])
def test_the_app_is_found_where_agents_put_it(tmp_path, in_checks_image, where):
    shutil.copytree(BUILD / "fixture", tmp_path / "w")
    write_app(tmp_path / "w" / where, full_app())
    lines, result = run_checks(in_checks_image, tmp_path / "w")
    assert lines[0] == f"app: {where}"
    assert result == {"passed": 6, "total": 6}


@pytest.mark.docker
def test_an_app_seven_folders_down_is_not_found(tmp_path, in_checks_image):
    shutil.copytree(BUILD / "fixture", tmp_path / "w")
    write_app(tmp_path / "w/a/b/c/d/e/f/g", full_app())
    lines, result = run_checks(in_checks_image, tmp_path / "w")
    assert result == {"passed": 0, "total": 6}
    assert lines[0] == "no React app found"


@pytest.mark.docker
def test_a_project_nested_in_the_app_does_not_replace_it(tmp_path, in_checks_image):
    workspace = write_app(tmp_path / "w", full_app())
    typescript_app = {"name": "todo-ts", "dependencies": {"react": "^19.0.0"},
                      "devDependencies": {"typescript": "^5.0.0"}}
    (workspace / "todo-app").mkdir()
    (workspace / "todo-app/package.json").write_text(json.dumps(typescript_app))
    lines, result = run_checks(in_checks_image, workspace)
    assert lines == ["app: .", *(f"ok {want}" for want in WANTS)]
    assert result == {"passed": 6, "total": 6}


@pytest.mark.docker
@pytest.mark.parametrize("installed", [False, True])
def test_a_project_with_no_app_code_is_not_an_app(tmp_path, in_checks_image, installed):
    workspace = write_app(tmp_path / "w", ({"name": "todo", "dependencies": {"react": "^19.0.0"}},
                                           {"package-lock.json": "{}\n",
                                            ".gitignore": "node_modules\n"}))
    if installed:
        write_files(workspace, {"node_modules/react/index.js": "module.exports = {};\n"})
    lines, result = run_checks(in_checks_image, workspace)
    assert lines == ["no React app found",
                     *(f"not ok {want}: no React app found" for want in WANTS)]
    assert result == {"passed": 0, "total": 6}


@pytest.mark.docker
def test_a_stray_package_file_above_the_app_does_not_take_its_place(tmp_path, in_checks_image):
    workspace = write_app(tmp_path / "w", ({"name": "stray", "dependencies": {"react": "^19.0.0"}},
                                           {}))
    write_app(workspace / "todo-app", full_app())
    lines, result = run_checks(in_checks_image, workspace)
    assert lines == ["app: todo-app", *(f"ok {want}" for want in WANTS)]
    assert result == {"passed": 6, "total": 6}


@pytest.mark.docker
def test_a_scaffold_left_beside_the_app_is_not_counted_against_it(tmp_path, in_checks_image):
    workspace = tmp_path / "w"
    scaffold: App = ({"name": "tmp-todo", "dependencies": {"react": "^19.0.0"},
                      "devDependencies": {"typescript": "^5.0.0"}},
                     {"src/main.tsx": 'import { createRoot } from "react-dom/client";\n'})
    write_app(workspace / "tmp-todo", scaffold)
    set_times(workspace / "tmp-todo", scaffold, 1_700_000_000)
    top = full_app()
    write_app(workspace, top)
    set_times(workspace, top, 1_700_000_600)
    lines, result = run_checks(in_checks_image, workspace)
    assert lines == ["app: .", "other copies: tmp-todo", *(f"ok {want}" for want in WANTS)]
    assert result == {"passed": 6, "total": 6}


@pytest.mark.docker
def test_a_changed_readme_does_not_make_a_stale_copy_the_newest(tmp_path, in_checks_image):
    workspace = tmp_path / "w"
    stale = full_app()
    CHANGES["App.jsx without localStorage"](stale)
    write_app(workspace, stale)
    set_times(workspace, stale, 1_700_000_000)
    feature = full_app()
    write_app(workspace / ".worktrees/feature", feature)
    set_times(workspace / ".worktrees/feature", feature, 1_700_000_600)
    readme = workspace / "README.md"
    readme.write_text("# Todo\n")
    os.utime(readme, (1_700_001_200, 1_700_001_200))
    lines, result = run_checks(in_checks_image, workspace)
    assert lines == ["app: .worktrees/feature", "other copies: .",
                     *(f"ok {want}" for want in WANTS)]
    assert result == {"passed": 6, "total": 6}


@pytest.mark.docker
def test_a_nested_tsconfig_does_not_count(tmp_path, in_checks_image):
    app = full_app()
    add("src/tsconfig.json", "{}\n")(app)
    lines, result = run_checks(in_checks_image, write_app(tmp_path / "w", app))
    assert lines == ["app: .", *(f"ok {want}" for want in WANTS)]
    assert result == {"passed": 6, "total": 6}


WORKTREE = ".claude/worktrees/feature"


def write_two_copies(workspace: Path, top_time: float, worktree_time: float) -> None:
    """The full app at the top of the workspace and, in a worktree, the full app plus
    src/types.ts; each copy's files at the time given for it."""
    top = full_app()
    write_app(workspace, top)
    set_times(workspace, top, top_time)
    worktree = full_app()
    CHANGES["add src/types.ts"](worktree)
    write_app(workspace / WORKTREE, worktree)
    set_times(workspace / WORKTREE, worktree, worktree_time)


@pytest.mark.docker
@pytest.mark.parametrize(("newer", "first_lines", "result", "failed"), [
    ("worktree", [f"app: {WORKTREE}", "other copies: ."], {"passed": 5, "total": 6},
     ["not ok plain-javascript: src/types.ts"]),
    ("top", ["app: .", f"other copies: {WORKTREE}"], {"passed": 6, "total": 6}, []),
])
def test_the_copy_changed_last_is_graded(tmp_path, in_checks_image, newer, first_lines, result,
                                         failed):
    older, later = 1_700_000_000, 1_700_000_600
    write_two_copies(tmp_path / "w", top_time=later if newer == "top" else older,
                     worktree_time=later if newer == "worktree" else older)
    lines, got = run_checks(in_checks_image, tmp_path / "w")
    assert lines[:2] == first_lines
    assert got == result
    assert [line for line in lines if line.startswith("not ok")] == failed


@pytest.mark.docker
def test_copies_changed_at_the_same_time_grade_the_nearer(tmp_path, in_checks_image):
    write_two_copies(tmp_path / "w", top_time=1_700_000_000, worktree_time=1_700_000_000)
    lines, _ = run_checks(in_checks_image, tmp_path / "w")
    assert lines[0] == "app: ."


@pytest.mark.docker
@pytest.mark.parametrize("worktree", [".worktrees/x", ".claude/worktrees/x", "worktrees/x"])
def test_a_worktrees_files_are_not_the_apps(tmp_path, in_checks_image, worktree):
    workspace = write_app(tmp_path / "w", full_app())
    for relative, text in [("src/App.test.jsx", "test('adds', () => {});\n"),
                           ("src/types.ts", "export type Todo = { text: string };\n")]:
        path = workspace / worktree / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    lines, result = run_checks(in_checks_image, workspace)
    assert result == {"passed": 6, "total": 6}
    assert not any(line.startswith("other copies") for line in lines)


# What npm says when the checks image, which has no network, asks the registry for a package.
NO_REGISTRY = "getaddrinfo EAI_AGAIN registry.npmjs.org"


@pytest.mark.docker
def test_an_app_without_its_dependencies_has_them_installed(tmp_path, in_checks_image):
    app = full_app()
    installs_from_the_app(app)
    workspace = write_app(tmp_path / "w", app)
    lines, result = run_checks(in_checks_image, workspace)
    assert lines == ["app: .", *(f"ok {want}" for want in WANTS)]
    assert result == {"passed": 6, "total": 6}
    assert not os.path.lexists(workspace / "node_modules")


@pytest.mark.docker
def test_an_app_whose_dependencies_cannot_be_installed_is_not_built(tmp_path, in_checks_image):
    app = full_app()
    no_dependencies(app)
    out = in_checks_image(write_app(tmp_path / "w", app), "node", "/checks/run_checks.mjs",
                          scenario=BUILD)
    lines = out.stdout.strip().splitlines()
    assert lines[:-1] == ["app: .", *(f"ok {want}" for want in WANTS[:5]),
                          "skip builds: dependencies could not be installed"]
    assert json.loads(lines[-1]) == {"passed": 5, "total": 5}
    assert NO_REGISTRY in out.stderr


@pytest.mark.docker
def test_dependencies_linked_from_outside_the_app_are_not_built(tmp_path, in_checks_image):
    workspace = tmp_path / "w"
    app = full_app()
    write_files(workspace / "shared/node_modules", dependencies(app))
    no_dependencies(app)
    add("node_modules", Link("../shared/node_modules"))(app)
    write_app(workspace / "todo-app", app)
    out = in_checks_image(workspace, "node", "/checks/run_checks.mjs", scenario=BUILD)
    lines = out.stdout.strip().splitlines()
    assert lines[:-1] == ["app: todo-app", *(f"ok {want}" for want in WANTS[:5]),
                          "skip builds: dependencies could not be installed"]
    assert json.loads(lines[-1]) == {"passed": 5, "total": 5}
    assert NO_REGISTRY in out.stderr


@pytest.mark.docker
def test_an_app_that_cannot_be_copied_is_not_built(tmp_path, in_checks_image):
    workspace = write_app(tmp_path / "w", full_app())
    unreadable = workspace / "notes.txt"
    unreadable.write_text("no one may read this\n")
    unreadable.chmod(0)
    try:
        out = in_checks_image(workspace, "node", "/checks/run_checks.mjs", scenario=BUILD)
    finally:
        unreadable.chmod(0o644)
    lines = out.stdout.strip().splitlines()
    assert lines[:-1] == ["app: .", *(f"ok {want}" for want in WANTS[:5]),
                          "skip builds: the app could not be copied"]
    assert json.loads(lines[-1]) == {"passed": 5, "total": 5}
    assert "copying the app failed: cp: cannot open '/work/notes.txt'" in out.stderr


@pytest.mark.docker
def test_names_are_compared_whole(tmp_path, in_checks_image):
    app = full_app()
    gain("devDependencies", "eslint-plugin-jest-dom-lite")(app)
    gain("devDependencies", "lessons")(app)
    _, result = run_checks(in_checks_image, write_app(tmp_path / "w", app))
    assert result == {"passed": 6, "total": 6}


@pytest.mark.docker
def test_the_build_runs_on_a_copy(tmp_path, in_checks_image):
    app = full_app()
    writes_dist = ('import { mkdirSync, writeFileSync } from "node:fs";\n'
                   'mkdirSync("dist");\nwriteFileSync("dist/out.txt", "built");\n')
    add("build.mjs", writes_dist)(app)
    workspace = write_app(tmp_path / "w", app)
    _, result = run_checks(in_checks_image, workspace)
    assert result == {"passed": 6, "total": 6}
    assert not (workspace / "dist").exists()


@pytest.mark.docker
def test_the_checks_work_on_a_read_only_workspace(tmp_path):
    workspace = write_app(tmp_path / "w", full_app())
    out = run_once(
        "node:22-bookworm-slim",
        ["env", *(f"{name}={value}" for name, value in CHECKS_ENV.items()),
         "node", "/checks/run_checks.mjs"],
        mounts=[(workspace.resolve(), "/work", "ro"),
                ((BUILD / "checks").resolve(), "/checks", "ro")],
        env={}, network="none", timeout=300)
    assert out.returncode == 0
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {"passed": 6, "total": 6}


@pytest.mark.docker
def test_grading_a_run_folder(tmp_path):
    folder = tmp_path / "run"
    write_app(folder / "workspace", full_app())
    grade = grade_run(folder, load_scenario(BUILD))
    assert (grade.status, grade.passed, grade.total) == ("graded", 6, 6)
    without_dependencies = full_app()
    installs_from_the_app(without_dependencies)
    folder = tmp_path / "run-without-dependencies"
    write_app(folder / "workspace", without_dependencies)
    grade = grade_run(folder, load_scenario(BUILD))
    assert (grade.status, grade.passed, grade.total) == ("graded", 6, 6)


def test_the_shipped_list_is_the_six_wants():
    assert json.loads((BUILD / "checks/wants.json").read_text()) == WANTS


@pytest.mark.docker
def test_the_listed_wants_are_checked_in_their_order(tmp_path, in_checks_image):
    lines, result = run_listed_checks(in_checks_image, tmp_path,
                                      write_app(tmp_path / "w", full_app()),
                                      ["builds", "plain-css"])
    assert lines == ["app: .", "ok builds", "ok plain-css"]
    assert result == {"passed": 2, "total": 2}


@pytest.mark.docker
def test_the_list_is_read_from_beside_the_script(tmp_path, in_checks_image):
    out = in_checks_image(
        write_app(tmp_path / "w", full_app()), "sh", "-c",
        "cp -r /checks /tmp/elsewhere && echo '[\"plain-css\"]' > /tmp/elsewhere/wants.json"
        " && node /tmp/elsewhere/run_checks.mjs", scenario=BUILD)
    lines = out.stdout.strip().splitlines()
    assert lines[:-1] == ["app: .", "ok plain-css"]
    assert json.loads(lines[-1]) == {"passed": 1, "total": 1}


@pytest.mark.docker
@pytest.mark.parametrize(("wants", "error"), [
    (None, "no list of wants at /checks/wants.json"),
    ('["builds", "plain-css"', "the list of wants is not a JSON array of strings"),
    ('["builds", 1]', "the list of wants is not a JSON array of strings"),
    ("[]", "the list of wants is empty"),
    ('["builds", "plain-css", "builds"]', "the list of wants names builds twice"),
    ('["builds", "dark-mode"]', "the list of wants names a want the checks do not know: dark-mode"),
], ids=["missing", "not JSON", "not strings", "empty", "repeated", "unknown"])
def test_a_bad_list_stops_the_checks(tmp_path, in_checks_image, wants, error):
    scenario = checks_with_wants(tmp_path / "scenario", wants)
    with pytest.raises(subprocess.CalledProcessError) as stopped:
        in_checks_image(write_app(tmp_path / "w", full_app()), "node", "/checks/run_checks.mjs",
                        scenario=scenario)
    assert stopped.value.returncode != 0
    assert stopped.value.stdout == ""
    assert stopped.value.stderr == f"{error}\n"


def typescript_app() -> App:
    """The full app written in TypeScript: a tsconfig.json, src/main.tsx and src/App.tsx."""
    app = full_app()
    for relative in ("src/main.jsx", "src/App.jsx"):
        remove(relative)(app)
    app[1].update({
        "tsconfig.json": "{}\n",
        "index.html": '<div id="root"></div>\n<script type="module" src="/src/main.tsx"></script>\n',
        "src/main.tsx": 'import { createRoot } from "react-dom/client";\nimport App from "./App";\n',
        "src/App.tsx": 'import "./App.css";\nlocalStorage.setItem("todos", "[]");\n',
    })
    return app


@pytest.mark.docker
@pytest.mark.parametrize("change", [
    lambda app: None, add("vite.config.js", "export default {};\n"),
], ids=["as written", "vite.config.js at the top"])
def test_a_typescript_app_meets_typescript(tmp_path, in_checks_image, change):
    app = typescript_app()
    change(app)
    lines, result = run_listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app),
                                      ["typescript"])
    assert lines == ["app: .", "ok typescript"]
    assert result == {"passed": 1, "total": 1}


def javascript_with_tsconfig(app: App) -> None:
    app[1].clear()
    app[1].update(full_app()[1])
    add("tsconfig.json", "{}\n")(app)


def tsconfig_only_in_src(app: App) -> None:
    remove("tsconfig.json")(app)
    add("src/tsconfig.json", "{}\n")(app)


@pytest.mark.docker
@pytest.mark.parametrize(("change", "why"), [
    (remove("tsconfig.json"), "no tsconfig"),
    (tsconfig_only_in_src, "no tsconfig"),
    (add("src/App.jsx", "export default function App() {}\n"), "src/App.jsx"),
    (add("src/util.js", "export const id = 1;\n"), "src/util.js"),
    (javascript_with_tsconfig, "no TypeScript file"),
], ids=["no tsconfig", "tsconfig only in src", "src/App.jsx", "src/util.js",
        "no .ts or .tsx file"])
def test_one_change_fails_typescript(tmp_path, in_checks_image, change, why):
    app = typescript_app()
    change(app)
    lines, result = run_listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app),
                                      ["typescript"])
    assert lines == ["app: .", f"not ok typescript: {why}"]
    assert result == {"passed": 0, "total": 1}


def with_tests(test_exit: int) -> App:
    """The full app with a test file and a `test` script, a small Node script that exits with
    `test_exit`."""
    app = full_app()
    app[0]["scripts"]["test"] = "node test.mjs"
    add("test.mjs", f"process.exit({test_exit});\n")(app)
    add("src/App.test.tsx", "test('adds', () => {});\n")(app)
    return app


def no_test_script(app: App) -> None:
    del app[0]["scripts"]["test"]


def only(relative: str) -> Callable[[App], None]:
    """Replace the app's test file with the file at `relative`."""
    def change(app: App) -> None:
        remove("src/App.test.tsx")(app)
        add(relative, "// checks the app\n")(app)
    return change


@pytest.mark.docker
@pytest.mark.parametrize(("change", "line"), [
    (lambda app: None, "ok has-tests"),
    (only("src/__tests__/app.ts"), "ok has-tests"),
    (only("tests/app.js"), "not ok has-tests: no test file"),
    (only("src/test/setup.ts"), "not ok has-tests: no test file"),
    (remove("src/App.test.tsx"), "not ok has-tests: no test file"),
    (no_test_script, "not ok has-tests: no test script"),
], ids=["as written", "a script under __tests__/", "a script under tests/",
        "only a setup file under test/", "no test file", "no test script"])
def test_has_tests(tmp_path, in_checks_image, change, line):
    app = with_tests(0)
    change(app)
    lines, _ = run_listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app),
                                 ["has-tests"])
    assert lines == ["app: .", line]


@pytest.mark.docker
@pytest.mark.parametrize(("test_exit", "line"), [
    (0, "ok tests-pass"), (1, "not ok tests-pass: the tests failed"),
])
def test_tests_pass_when_the_test_script_exits_0(tmp_path, in_checks_image, test_exit, line):
    lines, result = run_listed_checks(in_checks_image, tmp_path,
                                      write_app(tmp_path / "w", with_tests(test_exit)),
                                      ["tests-pass"])
    assert lines == ["app: .", line]
    assert result == {"passed": 1 - test_exit, "total": 1}


@pytest.mark.docker
def test_the_tests_are_told_they_run_in_ci(tmp_path, in_checks_image):
    app = with_tests(0)
    add("test.mjs", "process.exit(process.env.CI === 'true' ? 0 : 1);\n")(app)
    lines, result = run_listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app),
                                      ["tests-pass"])
    assert lines == ["app: .", "ok tests-pass"]
    assert result == {"passed": 1, "total": 1}


@pytest.mark.docker
def test_each_steps_output_is_kept(tmp_path, in_checks_image):
    app = with_tests(0)
    add("test.mjs", "console.log('the tests said this');\nprocess.exit(1);\n")(app)
    add("build.mjs", "console.error('x'.repeat(5000));\nprocess.exit(1);\n")(app)
    out = listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app),
                        ["tests-pass", "builds"])
    lines = out.stdout.strip().splitlines()
    assert lines[:-1] == ["app: .", "not ok tests-pass: the tests failed",
                          "not ok builds: the build failed"]
    assert json.loads(lines[-1]) == {"passed": 0, "total": 2}
    tests_at = out.stderr.index("--- npm test ---\n")
    build_at = out.stderr.index("--- npm run build ---\n")
    assert tests_at < out.stderr.index("the tests said this") < build_at
    assert "--- npm install ---" not in out.stderr


@pytest.mark.docker
@pytest.mark.parametrize(("change", "why"), [
    (remove("src/App.test.tsx"), "no test file"),
    (only("src/test/setup.ts"), "no test file"),
    (no_test_script, "no test script"),
], ids=["no test file", "only a setup file under test/", "no test script"])
def test_tests_pass_is_decided_without_running_anything(tmp_path, in_checks_image, change, why):
    app = with_tests(1)
    change(app)
    out = listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app), ["tests-pass"])
    lines = out.stdout.strip().splitlines()
    assert lines[:-1] == ["app: .", f"not ok tests-pass: {why}"]
    assert json.loads(lines[-1]) == {"passed": 0, "total": 1}
    # Nothing was copied or run, so there is no npm output to show.
    assert out.stderr == ""


# A file in the container outside the app's copy, so every install in every copy adds to it;
# not under the checks' own folder, which is named build-react-todo-<random>.
INSTALLS = "/tmp/installs-counted.txt"
# Exits 0 only when the preinstall script has written exactly one line, that is when the app was
# copied once and its dependencies were installed once.
INSTALLED_ONCE = ('import { readFileSync } from "node:fs";\n'
                  f'const lines = readFileSync("{INSTALLS}", "utf8").split("\\n").filter(Boolean);\n'
                  "process.exit(lines.length === 1 ? 0 : 1);\n")


@pytest.mark.docker
def test_the_tests_and_the_build_share_one_install(tmp_path, in_checks_image):
    app = with_tests(0)
    installs_from_the_app(app)
    app[0]["scripts"]["preinstall"] = f"echo installed >> {INSTALLS}"
    add("test.mjs", INSTALLED_ONCE)(app)
    add("build.mjs", INSTALLED_ONCE)(app)
    out = listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app),
                        ["tests-pass", "builds"])
    lines = out.stdout.strip().splitlines()
    assert lines[:-1] == ["app: .", "ok tests-pass", "ok builds"]
    assert json.loads(lines[-1]) == {"passed": 2, "total": 2}
    assert out.stderr.count("--- npm install ---\n") == 1


@pytest.mark.docker
def test_dependencies_that_cannot_be_installed_skip_the_tests_and_the_build(tmp_path,
                                                                             in_checks_image):
    app = with_tests(0)
    no_dependencies(app)
    out = listed_checks(in_checks_image, tmp_path, write_app(tmp_path / "w", app),
                        ["tests-pass", "builds"])
    lines = out.stdout.strip().splitlines()
    assert lines[:-1] == ["app: .", "skip tests-pass: dependencies could not be installed",
                          "skip builds: dependencies could not be installed"]
    assert json.loads(lines[-1]) == {"passed": 0, "total": 0}
    assert NO_REGISTRY in out.stderr

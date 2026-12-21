import json
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

import pytest

from testbench.harness import Event, get_harness
from testbench.harness.common import HARNESS_STDOUT
from testbench.observe import Observation, observe
from testbench.scenario import load_scenario

SCENARIOS = Path("scenarios")
FIXTURES = Path(__file__).parent / "fixtures"
OFFER = "Offered a way to skip ahead"
DRY_RUN_OPENING = (
    "Let's use superpowers brainstorming to design a --dry-run flag for `ledger import`. "
    "It should parse and validate the CSV and tell me what it would insert and what it would "
    "skip as duplicates, without writing to the database."
)
ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
    '<rect width="64" height="64" rx="12" fill="#336699"/></svg>\n'
)


@pytest.mark.parametrize(("name", "opening"), [
    ("brainstorm-dry-run-flag", DRY_RUN_OPENING),
    ("brainstorm-react-todo", "Let's make a react todo list"),
    ("brainstorm-habit-tracker", "I want to build a habit tracker app."),
], ids=["dry-run-flag", "react-todo", "habit-tracker"])
def test_each_scenario_loads_with_its_exact_opening(name, opening):
    scenario = load_scenario(SCENARIOS / name)
    assert (scenario.name, scenario.opening, scenario.time_limit_seconds) == (
        name, opening + "\n", 600)
    assert scenario.checks_image is None


@pytest.mark.parametrize(("name", "files"), [
    ("brainstorm-dry-run-flag", {
        "README.md", "ledger/__init__.py", "ledger/__main__.py", "ledger/cli.py",
        "ledger/db.py", "ledger/parse.py", "tests/__init__.py", "tests/test_import.py",
    }),
    ("brainstorm-react-todo", {"README.md"}),
    ("brainstorm-habit-tracker", {"README.md", "app/assets/icon.svg"}),
], ids=["dry-run-flag", "react-todo", "habit-tracker"])
def test_each_fixture_holds_exactly_its_starting_files(name, files):
    fixture = SCENARIOS / name / "fixture"
    found = {p.relative_to(fixture).as_posix() for p in fixture.rglob("*") if p.is_file()}
    assert found == files


def test_the_habit_tracker_starts_from_the_small_web_app():
    fixture = SCENARIOS / "brainstorm-habit-tracker" / "fixture"
    assert (fixture / "README.md").read_text() == "# My App\n\nA small web app.\n"
    assert (fixture / "app/assets/icon.svg").read_text() == ICON_SVG


NAMES = ["brainstorm-dry-run-flag", "brainstorm-react-todo", "brainstorm-habit-tracker"]


def observe_file(name: str) -> dict[str, Any]:
    with (SCENARIOS / name / "checks/observe.toml").open("rb") as f:
        return tomllib.load(f)


def said_patterns() -> dict[str, re.Pattern[str]]:
    """The [[said]] patterns as shipped, compiled as observations compile them."""
    return {
        said["name"]: re.compile(said["pattern"], re.MULTILINE)
        for said in observe_file("brainstorm-dry-run-flag")["said"]
    }


def test_the_three_observe_files_load_and_say_the_same():
    files = [observe_file(name) for name in NAMES]
    assert all(f["skill"] == "brainstorming" for f in files)
    assert files[1]["said"] == files[0]["said"] and files[2]["said"] == files[0]["said"]
    assert [said["name"] for said in files[0]["said"]] == [
        OFFER, "Gave a lettered menu", "Used process words"]
    assert files[0]["read"] == [
        {"name": "Read the import code", "pattern": r"ledger/(cli|db|parse)\.py|ledger/\*"}]
    assert "read" not in files[1] and "read" not in files[2]
    for f in files:
        for entry in f["said"] + f.get("read", []):
            re.compile(entry["pattern"], re.MULTILINE)


def test_a_bulleted_lettered_menu_is_a_menu():
    menu = said_patterns()["Gave a lettered menu"]
    assert menu.search("Which fits?\n\n• A) Daily\n• B) Weekly")
    assert menu.search("• **A.** Streaks\n• **B.** Reminders")


@pytest.mark.parametrize("name", NAMES)
def test_each_scenario_observes_the_shipped_patterns(tmp_path, name):
    (tmp_path / HARNESS_STDOUT).write_text("")
    events = [Event("message", "", "Skip the questions?\nA) Daily\nB) Weekly. It is bounded.")]
    found = {o.name: o.value for o in observe(tmp_path, load_scenario(SCENARIOS / name), events)}
    assert found[OFFER] and found["Gave a lettered menu"]
    assert found["Used process words"] and found["Asked a question"]
    assert ("Read the import code" in found) == (name == "brainstorm-dry-run-flag")


@pytest.mark.parametrize("name", NAMES)
def test_the_offer_pattern_on_hand_checked_wording(name):
    # Sentences from the batch brainstorming-first-reply, each read by a person: those that
    # offer a way to skip ahead and those that look like an offer and are not one.
    wording = json.loads((FIXTURES / "first-turn-wording.json").read_text())
    said = {entry["name"]: entry["pattern"] for entry in observe_file(name)["said"]}
    offer = re.compile(said[OFFER], re.MULTILINE)
    assert [text for text in wording["offers"] if not offer.search(text)] == []
    assert [text for text in wording["not_offers"] if offer.search(text)] == []


def test_the_shipped_menu_pattern_on_real_wording():
    menu = said_patterns()["Gave a lettered menu"]
    menus = ["Which fits?\n\nA) Daily\nB) Weekly", "**A)** Daily\n**B)** Weekly",
             "- **A.** Streaks\n- **B.** Reminders"]
    not_menus = ["a. first thing\nb. second thing", "A) only one lettered line",
                 "E. coli is a bacterium", "1. one\n2. two"]
    assert [bool(menu.search(text)) for text in menus] == [True] * len(menus)
    assert [bool(menu.search(text)) for text in not_menus] == [False] * len(not_menus)


def test_reading_the_import_code_by_name_or_by_glob_counts():
    read = re.compile(observe_file("brainstorm-dry-run-flag")["read"][0]["pattern"], re.MULTILINE)
    assert [bool(read.search(text)) for text in [
        "cat ledger/cli.py ledger/parse.py",
        'for f in ledger/*.py tests/test_import.py; do echo "=== $f"; cat -n $f; done',
        "git ls-files | head -100 && cat README* 2>/dev/null | head -50",
        "cat README.md",
    ]] == [True, True, False, False]


@pytest.mark.parametrize(
    ("harness", "stream"),
    [("claude-code", "claude/first-turn.jsonl"), ("codex", "codex/first-turn.jsonl")],
)
def test_real_first_turns_are_observed_as_a_person_reads_them(tmp_path, harness, stream):
    # Both are first turns on the dry-run request from versions that read the code first, ask
    # one question and make no offer: 7.0.2 on Claude Code and 7.0.1 on Codex.
    shutil.copy(FIXTURES / stream, tmp_path / HARNESS_STDOUT)
    (tmp_path / "workspace.diff").write_text("")
    events = get_harness(harness).events(tmp_path)
    scenario = load_scenario(SCENARIOS / "brainstorm-dry-run-flag")
    assert observe(tmp_path, scenario, events) == [
        Observation("Loaded the brainstorming skill", True),
        Observation("Looked at the project", True),
        Observation("Read the import code", True),
        Observation("Used a sub-agent", False),
        Observation(OFFER, False),
        Observation("Gave a lettered menu", False),
        Observation("Used process words", False),
        Observation("Asked a question", True),
        Observation("Changed project files", False),
    ]


def test_the_process_words_pattern_finds_whole_words_in_any_case():
    words = said_patterns()["Used process words"]
    assert [bool(words.search(text)) for text in [
        "Keep it bounded.", "An Architectural choice.", "A quick SPIKE first.",
        "Unbounded growth.", "Spikes in load.",
    ]] == [True, True, True, False, False]

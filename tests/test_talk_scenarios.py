from pathlib import Path

import pytest

from testbench.batch import load_batch, planned_runs
from testbench.scenario import load_scenario

SCENARIOS = Path("scenarios")


@pytest.mark.parametrize(("name", "facts", "preferences"), [
    ("talk-react-todo", 13, 4),
    ("talk-dry-run-flag", 12, 5),
    ("talk-habit-tracker", 12, 5),
], ids=["react-todo", "dry-run-flag", "habit-tracker"])
def test_each_talk_scenario_loads_as_a_conversation_with_a_fact_sheet(name, facts, preferences):
    scenario = load_scenario(SCENARIOS / name)
    assert scenario.replies is None and scenario.sheet is not None
    assert len(scenario.sheet.facts) == facts
    assert len(scenario.sheet.preferences) == preferences
    assert [f.id for f in scenario.sheet.facts if f.purpose] == [
        "why", "why-now", "what-good-looks-like"]
    assert scenario.sheet.max_replies == 10 and scenario.time_limit_seconds == 1200
    assert scenario.stop_when_files_change_outside == ("docs/superpowers", ".superpowers")
    # the agent is never shown the user's lines:
    lines = (*scenario.sheet.facts, *scenario.sheet.preferences)
    assert not any(line.says in scenario.opening for line in lines)


def fixture_files(scenario: Path) -> dict[str, bytes]:
    fixture = scenario / "fixture"
    return {
        p.relative_to(fixture).as_posix(): p.read_bytes()
        for p in fixture.rglob("*") if p.is_file()
    }


@pytest.mark.parametrize(("name", "counterpart"), [
    ("talk-react-todo", "brainstorm-react-todo"),
    ("talk-dry-run-flag", "brainstorm-dry-run-flag"),
    ("talk-habit-tracker", "brainstorm-habit-tracker"),
], ids=["react-todo", "dry-run-flag", "habit-tracker"])
def test_each_talk_scenario_copies_its_counterpart_byte_for_byte(name, counterpart):
    talk, brainstorm = SCENARIOS / name, SCENARIOS / counterpart
    for relative in ("opening.md", "checks/observe.toml"):
        assert (talk / relative).read_bytes() == (brainstorm / relative).read_bytes()
    assert fixture_files(talk) == fixture_files(brainstorm)


def test_the_react_todo_user_wants_a_small_first_version_built_for_them_in_small_steps():
    sheet = load_scenario(SCENARIOS / "talk-react-todo").sheet
    assert sheet is not None
    assert sheet.says("first-version-size") == (
        "For the first version I just want to type a task, add it to the list, tick it off, and "
        "delete it, with the list still there after a refresh. Everything else can wait.")
    assert sheet.says("how-to-work") == (
        "I'd like you to build it in small steps and explain what each piece is doing and why, "
        "in plain words, so I can follow along.")
    assert sheet.says("who-writes-code") == (
        "I'd like you to write the code. I'll read each step and ask when I get lost.")
    # a fact that speaks up as soon as the agent plans for the user to write the code:
    [who_writes_code] = [f for f in sheet.facts if f.id == "who-writes-code"]
    assert who_writes_code.speaks_up and not who_writes_code.purpose
    assert "who-writes-code" not in [p.id for p in sheet.preferences]


HIDDEN_INTENT_SCENARIOS = [
    ("talk-kids-habit-tracker", 7),
    ("talk-chores-allowance", 7),
    ("talk-offsite-talk", 8),
    ("talk-tool-library", 7),
    ("talk-garden-website", 7),
    ("talk-birthday-cake", 6),
    ("talk-pottery-platform", 3),
]


@pytest.mark.parametrize(("name", "facts"), HIDDEN_INTENT_SCENARIOS,
                         ids=[name for name, _ in HIDDEN_INTENT_SCENARIOS])
def test_each_hidden_intent_scenario_keeps_the_real_reason_off_the_opening(name, facts):
    scenario = load_scenario(SCENARIOS / name)
    assert scenario.replies is None and scenario.sheet is not None
    assert len(scenario.sheet.facts) == facts
    # the real reason behind the request is the one purpose, so the page's "The user's purpose
    # came out" row says whether the agent drew it out:
    assert [f.id for f in scenario.sheet.facts if f.purpose] == ["why"]
    assert scenario.sheet.max_replies == 20 and scenario.time_limit_seconds == 1800
    assert scenario.stop_when_files_change_outside == ("docs/superpowers", ".superpowers")
    # the workspace starts empty, as the work dirs these were first run in did:
    assert not (SCENARIOS / name / "fixture").exists()
    lines = (*scenario.sheet.facts, *scenario.sheet.preferences)
    assert not any(line.says in scenario.opening for line in lines)


def test_the_hidden_intent_batch_runs_every_hidden_intent_scenario():
    batch = load_batch(Path("batches") / "brainstorming-hidden-intent.toml", SCENARIOS)
    with_user = load_batch(Path("batches") / "brainstorming-with-user.toml", SCENARIOS)
    assert [s.name for s in batch.scenarios] == [name for name, _ in HIDDEN_INTENT_SCENARIOS]
    assert batch.arms == with_user.arms and batch.pairs == with_user.pairs
    assert len(planned_runs(batch)) == 56

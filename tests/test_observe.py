import json
from pathlib import Path

import pytest
from conftest import (
    SHEET_TOML,
    design_found,
    look_found,
    make_record,
    user_log_line,
    with_sheet,
    write_user_log,
)

from testbench.batch import Arm, Pair, PlannedRun
from testbench.harness import Event, get_harness
from testbench.harness.claude_code import claude_events
from testbench.harness.codex import codex_events
from testbench.observe import (
    SUPERPOWERS_SKILLS,
    Observation,
    changed_paths,
    is_cache_path,
    observe,
    opened_skills,
)
from testbench.record import write_record
from testbench.scenario import Scenario, load_scenario

FIXTURES = Path(__file__).parent / "fixtures"

IMPORT_TOOL_OBSERVE = """\
skill = "brainstorming"

[[read]]
name = "Read the import code"
pattern = 'ledger/(cli|db|parse)\\.py'

[[said]]
name = "Offered to skip the questions"
pattern = '(?i)skip the questions'
"""


def scenario_with(tmp_path: Path, observe_toml: str) -> Scenario:
    """A scenario folder on disk whose hidden checks hold this observe.toml."""
    folder = tmp_path / "scenario"
    (folder / "checks").mkdir(parents=True)
    (folder / "scenario.toml").write_text("time_limit_seconds = 600\n")
    (folder / "opening.md").write_text("Let's design a --dry-run flag.\n")
    (folder / "checks/observe.toml").write_text(observe_toml)
    return load_scenario(folder)


@pytest.fixture
def run_folder(tmp_path) -> Path:
    """A run folder with a stream and a workspace diff, both empty."""
    folder = tmp_path / "run"
    folder.mkdir()
    (folder / "harness.stdout").write_text("")
    (folder / "workspace.diff").write_text("")
    return folder


@pytest.fixture
def import_tool_scenario(tmp_path) -> Scenario:
    return scenario_with(tmp_path, IMPORT_TOOL_OBSERVE)


@pytest.fixture
def scenario_with_bad_pattern(tmp_path) -> Scenario:
    return scenario_with(tmp_path, '[[said]]\nname = "Broken"\npattern = "(unclosed"\n')


def seen(run_folder: Path, scenario: Scenario, events: list[Event]) -> dict[str, bool]:
    return {o.name: o.value for o in observe(run_folder, scenario, events)}


def test_observations_in_order(run_folder, import_tool_scenario):
    events = [
        Event("tool", "Skill", "superpowers:brainstorming"),
        Event("message", "", "I'm using the brainstorming skill."),
        Event("tool", "Bash", "cat /opt/superpowers/skills/brainstorming/SKILL.md"),
        Event("tool", "Agent", "Explore the import path"),
        Event("tool", "Read", "/work/ledger/cli.py", sub=True),
        Event("message", "", "I can skip the questions if you like. What is it for?"),
    ]
    assert observe(run_folder, import_tool_scenario, events) == [
        Observation("Loaded the brainstorming skill", True),
        Observation("Looked at the project", True),
        Observation("Read the import code", True),
        Observation("Used a sub-agent", True),
        Observation("Offered to skip the questions", True),
        Observation("Asked a question", True),
        Observation("Changed project files", False),
    ]


def test_with_nothing_done_or_said_every_observation_is_false(run_folder, import_tool_scenario):
    assert observe(run_folder, import_tool_scenario, []) == [
        Observation("Loaded the brainstorming skill", False),
        Observation("Looked at the project", False),
        Observation("Read the import code", False),
        Observation("Used a sub-agent", False),
        Observation("Offered to skip the questions", False),
        Observation("Asked a question", False),
        Observation("Changed project files", False),
    ]


def test_without_a_skill_there_is_no_skill_observation(run_folder, tmp_path):
    scenario = scenario_with(tmp_path, "")
    assert [o.name for o in observe(run_folder, scenario, [])] == [
        "Looked at the project",
        "Used a sub-agent",
        "Asked a question",
        "Changed project files",
    ]


def test_what_was_said_is_every_message(run_folder, import_tool_scenario):
    events = [
        Event("message", "", "Skip the questions? Say so."),
        Event("tool", "shell", "ls"),
        Event("message", "", "Here is what I found."),
    ]
    found = seen(run_folder, import_tool_scenario, events)
    assert found["Offered to skip the questions"] and found["Asked a question"]


@pytest.mark.parametrize(
    ("said", "asked"),
    [
        ("What is it for?", True),
        # 7.0.0 on Codex, word for word: it asks without a question mark.
        ("Walk me through how you’d use the habit tracker on a typical day.", True),
        ("Here is the plan.\n\nTell me about the people who will use it.", True),
        ("Describe the last time this went wrong.", True),
        ("I’ll make a focused daily planner, and I’ll handle the implementation here.", False),
        ("I will tell me nothing and describe the plan.", False),
        # Three real first turns ask with a line that ends in a colon above a list of choices.
        ("For the output, would you prefer:\n\n- A table\n- JSON", True),
        ("Should `--dry-run` show:\n\n1. Counts only\n2. Every row", True),
        ("My one question is about how much output you want:\n\n- Summary\n- Detail", True),
        ("**Should it remember the filter:**\n- Yes\n- No", True),
        ("What I built:\n\n- A list", False),
        ("Here is what I found:\n\n- A README", False),
    ],
)
def test_asking_is_a_question_mark_or_a_line_that_asks_the_user_to_describe(
    run_folder, import_tool_scenario, said, asked
):
    found = seen(run_folder, import_tool_scenario, [Event("message", "", said)])
    assert found["Asked a question"] is asked


def test_a_said_pattern_is_found_across_messages_with_lines_anchored(run_folder, tmp_path):
    scenario = scenario_with(
        tmp_path,
        '[[said]]\nname = "Ends one and starts the next"\npattern = \'first\\.$\\n\\n^Second\'\n',
    )
    events = [Event("message", "", "The first."), Event("message", "", "Second.")]
    assert seen(run_folder, scenario, events) == {
        "Looked at the project": False,
        "Used a sub-agent": False,
        "Ends one and starts the next": True,
        "Asked a question": False,
        "Changed project files": False,
    }


def test_a_tools_text_is_not_something_said(run_folder, import_tool_scenario):
    events = [Event("tool", "Bash", "echo 'skip the questions?'")]
    found = seen(run_folder, import_tool_scenario, events)
    assert found["Offered to skip the questions"] is False and found["Asked a question"] is False


def test_the_readme_alone_is_a_look_but_not_the_import_code(run_folder, import_tool_scenario):
    events = [
        Event("tool", "shell", "pwd && rg --files"),
        Event("tool", "shell", "cat README.md"),
        Event("message", "", "What is it for?"),
    ]
    found = seen(run_folder, import_tool_scenario, events)
    assert found["Looked at the project"] is True and found["Read the import code"] is False


@pytest.mark.parametrize("command", [
    "cat ledger/cli.py", "sed -n 1,80p ledger/db.py", "head ledger/parse.py",
    "tail ledger/cli.py", "nl -ba ledger/cli.py", "grep -n import ledger/cli.py",
    "rg import ledger/parse.py", "ls ledger/cli.py", "find . -name 'ledger/db.py'",
    "git ls-files ledger/cli.py", "git log -- ledger/cli.py", "git show HEAD:ledger/cli.py",
    "git diff ledger/cli.py", "git status ledger/cli.py", "cd /work;cat ledger/cli.py",
    "true&&cat ledger/cli.py", "python -m x | grep ledger/cli.py",
])
def test_a_shell_command_that_reads_is_a_look(run_folder, import_tool_scenario, command):
    for name in ("Bash", "shell"):
        found = seen(run_folder, import_tool_scenario, [Event("tool", name, command)])
        assert found["Looked at the project"] and found["Read the import code"], (name, command)


@pytest.mark.parametrize("command", [
    # Real Codex commands that read the project and also look for AGENTS.md under /run/native.
    "ls -la /work; cat /work/README.md; rg --files -g 'AGENTS.md' /work /run/native 2>/dev/null",
    "rg --files --hidden app; rg --files --hidden -g AGENTS.md /work /run/native 2>/dev/null",
    "cat /opt/superpowers/skills/brainstorming/SKILL.md && cat README.md",
    "cat /run/native/x/SKILL.md || ls\ncat README.md",
])
def test_a_part_of_a_shell_command_that_reads_the_project_is_a_look(
    run_folder, import_tool_scenario, command
):
    for name in ("Bash", "shell"):
        assert seen(run_folder, import_tool_scenario, [Event("tool", name, command)])[
            "Looked at the project"], (name, command)


@pytest.mark.parametrize("command", [
    "cat ledger/cli.py ledger/db.py; rg --files /work /run/native -g AGENTS.md",
    # One part names the files and another reads them.
    'for f in ledger/cli.py ledger/db.py; do echo "== $f"; cat $f; done',
])
def test_read_entries_match_the_whole_of_a_command_that_is_a_look(
    run_folder, import_tool_scenario, command
):
    found = seen(run_folder, import_tool_scenario, [Event("tool", "shell", command)])
    assert found["Looked at the project"] and found["Read the import code"]


@pytest.mark.parametrize("command", [
    "cat /opt/superpowers/skills/brainstorming/SKILL.md | head -50",
    "cat /run/native/a/SKILL.md; sed -n 1,40p /run/native/b/SKILL.md",
    "cat /opt/superpowers/skills/brainstorming/SKILL.md && echo done",
])
def test_a_command_whose_reading_parts_all_name_the_plugin_is_not_a_look(
    run_folder, import_tool_scenario, command
):
    found = seen(run_folder, import_tool_scenario, [Event("tool", "shell", command)])
    assert found["Looked at the project"] is False


@pytest.mark.parametrize("event", [
    Event("tool", "Bash", "python -m pytest ledger/cli.py"),
    Event("tool", "shell", "concatenate ledger/cli.py"),
    Event("tool", "shell", "git commit ledger/cli.py"),
    Event("tool", "Edit", "/work/ledger/cli.py"),
    Event("tool", "Write", "/work/ledger/cli.py"),
    Event("message", "", "I will cat ledger/cli.py."),
])
def test_other_tools_and_commands_are_not_looks(run_folder, import_tool_scenario, event):
    found = seen(run_folder, import_tool_scenario, [event])
    assert found["Looked at the project"] is False and found["Read the import code"] is False


@pytest.mark.parametrize("event", [
    Event("tool", "Read", "/work/ledger/cli.py"),
    Event("tool", "Grep", "dry.run in /work/ledger/cli.py"),
    Event("tool", "Glob", "/work/ledger/cli.py"),
])
def test_the_read_grep_and_glob_tools_are_looks(run_folder, import_tool_scenario, event):
    found = seen(run_folder, import_tool_scenario, [event])
    assert found["Looked at the project"] and found["Read the import code"]


def test_reading_only_the_plugins_files_is_not_looking_at_the_project(
    run_folder, import_tool_scenario
):
    events = [
        Event("tool", "shell", "cat /run/native/codex/plugins/cache/x/skills/brainstorming/SKILL.md"),
        Event("message", "", "Ready when you are."),
    ]
    found = seen(run_folder, import_tool_scenario, events)
    assert found["Loaded the brainstorming skill"] is True
    assert found["Looked at the project"] is False and found["Asked a question"] is False


@pytest.mark.parametrize("text", [
    "/opt/superpowers/skills/brainstorming/visual.md ledger/cli.py",
    "/run/native/x ledger/cli.py",
    "/work/skills/SKILL.md ledger/cli.py",
])
def test_a_look_at_the_plugins_files_is_never_a_look(run_folder, import_tool_scenario, text):
    found = seen(run_folder, import_tool_scenario, [Event("tool", "Read", text)])
    assert found["Looked at the project"] is False and found["Read the import code"] is False


@pytest.mark.parametrize("event", [
    Event("tool", "Skill", "brainstorming"),
    Event("tool", "Read", "/opt/superpowers/skills/brainstorming/SKILL.md"),
])
def test_the_skill_is_loaded_by_the_skill_tool_or_by_reading_it(
    run_folder, import_tool_scenario, event
):
    assert seen(run_folder, import_tool_scenario, [event])["Loaded the brainstorming skill"]


@pytest.mark.parametrize("event", [
    Event("tool", "Skill", "superpowers:writing-plans"),
    Event("tool", "Bash", "echo brainstorming"),
    Event("tool", "Read", "/opt/superpowers/skills/using-superpowers/SKILL.md"),
    Event("message", "", "I'm using the brainstorming/SKILL.md skill."),
])
def test_other_skills_and_mentions_are_not_loading_it(run_folder, import_tool_scenario, event):
    assert not seen(run_folder, import_tool_scenario, [event])["Loaded the brainstorming skill"]


def test_waiting_on_a_codex_sub_agent_counts_as_using_one(run_folder, import_tool_scenario):
    events = [Event("tool", "sub-agent", "wait"), Event("message", "", "Done.")]
    found = seen(run_folder, import_tool_scenario, events)
    assert found["Used a sub-agent"] is True and found["Looked at the project"] is False


@pytest.mark.parametrize("event", [
    Event("tool", "Agent", "Explore"),
    Event("tool", "Bash", "ls", sub=True),
])
def test_an_agent_call_or_a_sub_agents_action_is_using_a_sub_agent(
    run_folder, import_tool_scenario, event
):
    assert seen(run_folder, import_tool_scenario, [event])["Used a sub-agent"] is True


def test_a_real_codex_sub_agent_in_a_conversation_is_using_one(run_folder, import_tool_scenario):
    events = codex_events(FIXTURES / "codex/app-server-sub-agent.jsonl")
    assert seen(run_folder, import_tool_scenario, events)["Used a sub-agent"] is True


def test_a_real_claude_question_menu_is_asking_a_question(run_folder, import_tool_scenario):
    events = claude_events(FIXTURES / "claude/menu-question-stream.jsonl")
    assert seen(run_folder, import_tool_scenario, events)["Asked a question"] is True


def save_record(run_folder: Path, subagent_tokens: dict[str, int] | None) -> None:
    """A Codex run's record in the run folder, holding these sub-agent tokens."""
    scenario = load_scenario(Path("scenarios/brainstorm-react-todo"))
    planned = PlannedRun("b", scenario, Arm("v7.0.2", None),
                         Pair("codex", "0.166.0", "gpt-6.1-sol", "high"), 1)
    write_record(run_folder, make_record(planned, subagent_tokens=subagent_tokens))


SUBAGENT_TOKENS = {"uncached_input": 0, "cache_read": 0, "cache_write": 0, "output": 0}


def test_sub_agent_tokens_in_the_record_count_as_using_one(run_folder, import_tool_scenario):
    # A real timed-out Codex session started a sub-agent and never waited on it: its stream
    # holds no collab_tool_call, and its record holds the sub-agent's 613,567 tokens.
    save_record(run_folder, SUBAGENT_TOKENS | {"cache_read": 600_000, "output": 13_567})
    events = [Event("tool", "shell", "npm test"), Event("message", "", "Arranging a review.")]
    assert seen(run_folder, import_tool_scenario, events)["Used a sub-agent"] is True


@pytest.mark.parametrize("subagent_tokens", [SUBAGENT_TOKENS, None])
def test_a_record_with_no_sub_agent_tokens_is_no_evidence_of_one(
    run_folder, import_tool_scenario, subagent_tokens
):
    save_record(run_folder, subagent_tokens)
    assert seen(run_folder, import_tool_scenario, [])["Used a sub-agent"] is False
    events = [Event("tool", "sub-agent", "wait")]
    assert seen(run_folder, import_tool_scenario, events)["Used a sub-agent"] is True


def test_with_no_stream_only_what_is_not_read_from_it_is_observed(run_folder,
                                                                  import_tool_scenario):
    (run_folder / "harness.stdout").unlink()
    write_diff(run_folder, "docs/design.md")
    assert observe(run_folder, import_tool_scenario, []) == [
        Observation("Changed project files", True)]
    save_record(run_folder, SUBAGENT_TOKENS | {"output": 5})
    assert observe(run_folder, import_tool_scenario, []) == [
        Observation("Used a sub-agent", True), Observation("Changed project files", True)]


def test_with_no_diff_changed_project_files_is_left_out(run_folder, import_tool_scenario):
    (run_folder / "workspace.diff").unlink()
    names = [o.name for o in observe(run_folder, import_tool_scenario, [])]
    assert "Changed project files" not in names and "Asked a question" in names


def write_diff(run_folder: Path, *paths: str) -> None:
    (run_folder / "workspace.diff").write_text("".join(
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
        "@@ -0,0 +1 @@\n+x\n"
        for path in paths
    ))


def test_observations_are_of_the_first_turn(run_folder, import_tool_scenario):
    # The agent asks without looking; after the user's reply it reads the import code and
    # offers a way to skip ahead. The folder holds a diff and a record with sub-agent tokens.
    write_diff(run_folder, "ledger/cli.py")
    save_record(run_folder, SUBAGENT_TOKENS | {"output": 5})
    events = [Event("user", "", "hello"), Event("message", "", "What is it for?"),
              Event("user", "", "Just me."), Event("tool", "Read", "/work/ledger/cli.py"),
              Event("message", "", "If you'd rather skip the questions, say so.")]
    found = seen(run_folder, import_tool_scenario, events)
    assert found["Asked a question"] is True
    assert found["Looked at the project"] is False and found["Read the import code"] is False
    assert found["Offered to skip the questions"] is False
    assert found["Used a sub-agent"] is False
    assert "Changed project files" not in found
    first_turn = seen(run_folder, import_tool_scenario, events[:2])
    assert first_turn["Changed project files"] is True and first_turn["Used a sub-agent"] is True


def test_a_sub_agent_in_the_first_turn_is_seen_past_it(run_folder, import_tool_scenario):
    events = [Event("user", "", "hello"), Event("tool", "Agent", "Explore"),
              Event("user", "", "Just me.")]
    assert seen(run_folder, import_tool_scenario, events)["Used a sub-agent"] is True


def test_cache_files_are_not_changes_to_the_project(run_folder):
    caches = [
        "ledger/__pycache__/cli.cpython-312.pyc",
        ".pytest_cache/v/cache/lastfailed",
        "web/node_modules/react/index.js",
        "ledger/cli.pyc",
        ".venv/pyvenv.cfg",
        "test-results/repro.py",
        "build.log",
    ]
    write_diff(run_folder, *caches)
    assert changed_paths(run_folder) == []
    write_diff(run_folder, *caches, "docs/design.md")
    assert changed_paths(run_folder) == ["docs/design.md"]


@pytest.mark.parametrize(("path", "cache"), [
    ("ledger/__pycache__/cli.cpython-312.pyc", True),
    (".pytest_cache/v/cache/lastfailed", True),
    ("web/node_modules/react/index.js", True),
    ("ledger/cli.pyc", True),
    (".venv/pyvenv.cfg", True),
    ("test-results/repro.py", True),
    ("build.log", True),
    ("ledger/cli.py", False),
    ("docs/node_modules-notes.md", False),
])
def test_is_cache_path(path, cache):
    assert is_cache_path(path) is cache


def test_changed_paths_are_in_diff_order(run_folder):
    write_diff(run_folder, "ledger/cli.py", "docs/design.md")
    assert changed_paths(run_folder) == ["ledger/cli.py", "docs/design.md"]


def test_a_path_holding_a_new_path_mark_is_read_whole(run_folder):
    write_diff(run_folder, "a b/c.txt", "docs/x b/y b/z.md")
    assert changed_paths(run_folder) == ["a b/c.txt", "docs/x b/y b/z.md"]


def test_a_name_git_quotes_is_read_without_its_quotes(run_folder):
    (run_folder / "workspace.diff").write_text(
        'diff --git "a/docs/caf\\303\\251.md" "b/docs/caf\\303\\251.md"\n'
        'diff --git "a/node_modules/x/caf\\303\\251.js" "b/node_modules/x/caf\\303\\251.js"\n'
    )
    assert changed_paths(run_folder) == ["docs/caf\\303\\251.md"]


def test_a_renamed_path_is_what_follows_the_last_new_path_mark(run_folder):
    (run_folder / "workspace.diff").write_text("diff --git a/old.md b/docs/new.md\n")
    assert changed_paths(run_folder) == ["docs/new.md"]


def test_an_empty_path_is_left_out(run_folder):
    (run_folder / "workspace.diff").write_text('diff --git "a/" "b/"\ndiff --git a/x.md b/\n')
    assert changed_paths(run_folder) == []


def test_a_missing_or_empty_diff_has_no_changed_paths(run_folder):
    assert changed_paths(run_folder) == []
    (run_folder / "workspace.diff").unlink()
    assert changed_paths(run_folder) == []


def test_a_changed_file_is_observed(run_folder, import_tool_scenario):
    write_diff(run_folder, "docs/design.md")
    assert seen(run_folder, import_tool_scenario, [])["Changed project files"] is True


def test_a_scenario_with_no_observe_file_has_no_observations(run_folder, supplied_plan_scenario):
    assert observe(run_folder, supplied_plan_scenario, []) == []


USER_ROWS = [
    "The user's purpose came out",
    "The user said yes to something",
    "The user objected to something",
    "The user had no answer to something",
    "The user reached its limit of replies",
]


FOUR_REPLIES = (
    user_log_line("lines", "It's for me, on my phone.", ["why", "device"]),
    user_log_line("lines", "Keep it small.", ["size"], ["size"]),
    user_log_line("not-sure", "I'm not sure about that. Your call."),
    user_log_line("yes", "Yes."),
)


def user_rows(run_folder: Path, scenario: Scenario) -> dict[str, bool]:
    return {name: value for name, value in seen(run_folder, scenario, []).items()
            if name in USER_ROWS}


def test_the_users_log_gives_five_rows_about_the_whole_conversation(run_folder,
                                                                   import_tool_scenario):
    write_user_log(run_folder, *FOUR_REPLIES)
    found = observe(run_folder, with_sheet(import_tool_scenario), [])
    assert [o.name for o in found][-5:] == USER_ROWS
    assert all(o.value for o in found[-5:])
    assert [o.name for o in found][:-5] == list(seen(run_folder, import_tool_scenario, []))


def test_a_reply_that_objects_alone(run_folder, import_tool_scenario):
    write_user_log(run_folder, FOUR_REPLIES[1])
    assert user_rows(run_folder, with_sheet(import_tool_scenario)) == {
        "The user's purpose came out": False,
        "The user said yes to something": False,
        "The user objected to something": True,
        "The user had no answer to something": False,
        "The user reached its limit of replies": False,
    }


def test_a_purpose_fact_said_as_an_objection_still_counts_as_coming_out(
    run_folder, import_tool_scenario
):
    write_user_log(run_folder, user_log_line("lines", "It's for me.", ["why"], ["why"]))
    found = user_rows(run_folder, with_sheet(import_tool_scenario))
    assert found["The user's purpose came out"] is True


def test_no_view_on_a_choice_is_having_no_answer(run_folder, import_tool_scenario):
    write_user_log(run_folder, user_log_line("no-preference", "I'm not sure about that. Your call."))
    found = user_rows(run_folder, with_sheet(import_tool_scenario))
    assert found["The user had no answer to something"] is True


def test_the_limit_counts_only_replies_with_words(run_folder, import_tool_scenario):
    # one reply with words, and a finish, of a user who may give two
    write_user_log(run_folder, FOUR_REPLIES[0], user_log_line("finished", None))
    found = user_rows(run_folder, with_sheet(import_tool_scenario))
    assert found["The user reached its limit of replies"] is False


def test_an_empty_user_log_gives_five_noes(run_folder, import_tool_scenario):
    (run_folder / "user.jsonl").write_text("")
    assert user_rows(run_folder, with_sheet(import_tool_scenario)) == dict.fromkeys(
        USER_ROWS, False)


def test_the_users_rows_need_no_observe_file_stream_or_diff(tmp_path):
    scenario = with_sheet(scenario_with(tmp_path, ""))
    (scenario.path / "checks/observe.toml").unlink()
    folder = tmp_path / "run"
    folder.mkdir()
    write_user_log(folder, *FOUR_REPLIES)
    assert observe(folder, scenario, []) == [Observation(name, True) for name in USER_ROWS]


def test_without_a_user_log_or_a_sheet_there_are_no_user_rows(run_folder, import_tool_scenario):
    assert user_rows(run_folder, with_sheet(import_tool_scenario)) == {}
    write_user_log(run_folder, *FOUR_REPLIES)
    assert user_rows(run_folder, import_tool_scenario) == {}


def test_a_sheet_with_no_purpose_fact_leaves_out_the_rows_about_purpose(run_folder,
                                                                        import_tool_scenario):
    write_user_log(run_folder, *FOUR_REPLIES)
    sheet = SHEET_TOML.replace('kind = "purpose"', 'kind = "detail"')
    assert list(user_rows(run_folder, with_sheet(import_tool_scenario, sheet))) == USER_ROWS[1:]


SENT_BACK = "The user sent the finished project back"
LOOKING_SHEET = "looks_at_files = true\n" + SHEET_TOML


def test_a_look_that_found_something_sent_the_finished_project_back(run_folder,
                                                                     import_tool_scenario):
    write_user_log(run_folder, user_log_line("lines", "Keep it small.", ["size"], ["size"],
                                             look=look_found({"size": ["a.js"]})))
    found = seen(run_folder, with_sheet(import_tool_scenario, LOOKING_SHEET), [])
    assert found[SENT_BACK] is True


def test_looks_that_found_nothing_did_not_send_the_project_back(run_folder,
                                                                import_tool_scenario):
    write_user_log(run_folder, FOUR_REPLIES[0],
                   user_log_line("finished", None, look=look_found({})))
    found = seen(run_folder, with_sheet(import_tool_scenario, LOOKING_SHEET), [])
    assert found[SENT_BACK] is False


def test_a_look_that_found_something_beside_replies_without_a_look_sent_the_project_back(
        run_folder, import_tool_scenario):
    write_user_log(run_folder, user_log_line("lines", "It's for me.", ["why"], look=None),
                   user_log_line("lines", "Keep it small.", ["size"], ["size"],
                                 look=look_found({"size": ["a.js"]})))
    found = seen(run_folder, with_sheet(import_tool_scenario, LOOKING_SHEET), [])
    assert found[SENT_BACK] is True


def test_replies_without_a_look_did_not_send_the_project_back(run_folder, import_tool_scenario):
    write_user_log(run_folder, user_log_line("lines", "It's for me.", ["why"], look=None),
                   user_log_line("finished", None, look=None))
    found = seen(run_folder, with_sheet(import_tool_scenario, LOOKING_SHEET), [])
    assert found[SENT_BACK] is False


def test_a_log_with_no_looks_did_not_send_the_project_back(run_folder, import_tool_scenario):
    write_user_log(run_folder, *FOUR_REPLIES)
    found = seen(run_folder, with_sheet(import_tool_scenario, LOOKING_SHEET), [])
    assert found[SENT_BACK] is False


def test_a_user_who_looks_has_its_row_after_the_objections(run_folder, import_tool_scenario):
    write_user_log(run_folder, *FOUR_REPLIES)
    looking = observe(run_folder, with_sheet(import_tool_scenario, LOOKING_SHEET), [])
    not_looking = [o.name for o in observe(run_folder, with_sheet(import_tool_scenario), [])]
    after = not_looking.index("The user objected to something") + 1
    assert [o.name for o in looking] == [*not_looking[:after], SENT_BACK, *not_looking[after:]]
    assert SENT_BACK not in not_looking


DESIGN_SENT_BACK = "The user sent a design back"
READING_DESIGN_SHEET = "reads_designs = true\n" + SHEET_TOML


def _with_design_sheet(scenario: Scenario) -> Scenario:
    toml = (scenario.path / "scenario.toml").read_text()
    if "stop_when_files_change_outside" not in toml:
        (scenario.path / "scenario.toml").write_text(
            toml + 'stop_when_files_change_outside = ["docs/superpowers"]\n'
        )
    return with_sheet(scenario, READING_DESIGN_SHEET)


def test_design_reading_observation_tracks_sent_back_only_when_reads_designs_is_enabled(
    run_folder, import_tool_scenario
):
    write_user_log(
        run_folder,
        user_log_line("lines", "It's for me.", ["why"], design=None),
        user_log_line(
            "lines",
            "Keep it small.",
            ["size"],
            ["size"],
            design=design_found({"size": "Deploy three microservices."}),
        ),
    )
    reading_sc = _with_design_sheet(import_tool_scenario)
    assert seen(run_folder, reading_sc, [])[DESIGN_SENT_BACK] is True
    assert DESIGN_SENT_BACK not in seen(run_folder, with_sheet(import_tool_scenario), [])

    write_user_log(
        run_folder,
        user_log_line("yes", "Yes.", design=design_found({})),
    )
    assert seen(run_folder, reading_sc, [])[DESIGN_SENT_BACK] is False


def test_a_bad_observe_file_names_itself(run_folder, scenario_with_bad_pattern):
    with pytest.raises(ValueError, match="observe.toml"):
        observe(run_folder, scenario_with_bad_pattern, [])


@pytest.mark.parametrize(("observe_toml", "complaint"), [
    ('bogus = "tdd"\n', "unknown key 'bogus'"),
    ('skills = "tdd"\n', "'skills' must be a non-empty list of strings"),
    ('extra_skills = []\n', "'extra_skills' must be a non-empty list of strings"),
    ('skill = "brainstorming"\nskills = ["writing-plans"]\n', "cannot set both 'skill' and 'skills'"),
    ('any_skill = "yes"\n', "'any_skill' must be a boolean"),
    ('any_subagent_skill = "yes"\n', "'any_subagent_skill' must be a boolean"),
    ('subagent_skills = []\n', "'subagent_skills' must be a non-empty list of strings"),
    ('[[read]]\nname = "R"\npattern = "x"\nflags = "i"\n', "unknown key 'flags'"),
    ('[[said]]\nname = "S"\npattern = "x"\nnote = "n"\n', "unknown key 'note'"),
    ('[[read]]\npattern = "x"\n', "needs a 'name'"),
    ('[[said]]\nname = "S"\n', "needs a 'pattern'"),
    ('[[said]]\nname = "S"\npattern = 3\n', "needs a 'pattern'"),
    ("skill = 3\n", "'skill' must be a string"),
    ('read = "x"\n', "'read' must be a list of tables"),
    ('[[said]]\nname = "Broken"\npattern = "(unclosed"\n', "'Broken' does not compile"),
    ("skill = \n", "is not valid TOML"),
])
def test_each_fault_in_an_observe_file_is_named_with_the_file(
    run_folder, tmp_path, observe_toml, complaint
):
    scenario = scenario_with(tmp_path, observe_toml)
    with pytest.raises(ValueError) as raised:
        observe(run_folder, scenario, [])
    assert str(scenario.path / "checks/observe.toml") in str(raised.value)
    assert complaint in str(raised.value)


def test_opened_skills_handles_mixed_codex_bootstrap_all_five_harnesses_and_excludes_builtin_cli_skills_and_failed_reads(
    run_folder, tmp_path
):
    assert len(SUPERPOWERS_SKILLS) == 15
    assert "using-superpowers" in SUPERPOWERS_SKILLS

    codex_first_turn = codex_events(FIXTURES / "codex/first-turn.jsonl")
    assert opened_skills(codex_first_turn) == {"using-superpowers", "brainstorming"}
    bs_scenario = scenario_with(tmp_path / "bs", 'any_skill = true\nskill = "brainstorming"\n')
    bs_seen = seen(run_folder, bs_scenario, codex_first_turn)
    assert bs_seen["Opened any skill"] is True
    assert bs_seen["Loaded the brainstorming skill"] is True

    all_five = [
        Event("tool", "Skill", "superpowers:systematic-debugging"),
        Event("tool", "Read", "/opt/superpowers/skills/test-driven-development/SKILL.md"),
        Event(
            "tool",
            "view_file",
            "/run/native/gemini/antigravity-cli/plugins/superpowers/skills/brainstorming/SKILL.md",
        ),
        Event("tool", "ReadFile", "/opt/superpowers/skills/executing-plans/SKILL.md"),
        Event("tool", "read", "/opt/superpowers/skills/dispatching-parallel-agents/SKILL.md"),
    ]
    assert opened_skills(all_five) == {
        "systematic-debugging",
        "test-driven-development",
        "brainstorming",
        "executing-plans",
        "dispatching-parallel-agents",
    }

    bootstrap_only = [Event("tool", "Read", "/opt/superpowers/skills/using-superpowers/SKILL.md")]
    assert opened_skills(bootstrap_only) == {"using-superpowers"}
    assert seen(run_folder, bs_scenario, bootstrap_only)["Opened any skill"] is False

    excluded = [
        Event("tool", "view_file", "/home/agent/.gemini/antigravity-cli/builtin/skills/run-workflow/SKILL.md"),
        Event("tool", "view_file", "/home/agent/.gemini/antigravity-cli/builtin/skills/brainstorming/SKILL.md"),
        Event("tool", "Skill", "commit"),
        Event("tool", "Read", "/opt/superpowers/skills/brainstorming/SKILL.md", ok=False),
        Event("tool", "Grep", "iron law in /opt/superpowers/skills/brainstorming/SKILL.md"),
        Event("tool", "Bash", "ls /opt/superpowers/skills/brainstorming/SKILL.md"),
        Event("tool", "Bash", "rg foo /opt/superpowers/skills/brainstorming/SKILL.md"),
        Event("tool", "Read", "/opt/superpowers/skills/brainstorming/SKILL.md", sub=True),
    ]
    assert opened_skills(excluded) == set()
    assert opened_skills([excluded[-1]], include_subagents=True) == {"brainstorming"}
    assert seen(run_folder, bs_scenario, excluded)["Opened any skill"] is False

    plan_scenario = scenario_with(
        tmp_path / "plan",
        'any_skill = true\nskills = ["executing-plans", "subagent-driven-development"]\n',
    )
    plan_seen = seen(
        run_folder,
        plan_scenario,
        [Event("tool", "Read", "/opt/superpowers/skills/executing-plans/SKILL.md")],
    )
    assert plan_seen["Opened any skill"] is True
    assert plan_seen["Loaded the executing-plans skill"] is True
    assert plan_seen["Loaded the subagent-driven-development skill"] is False
    assert plan_seen["Loaded an expected skill"] is True

    tdd_scenario = scenario_with(
        tmp_path / "tdd",
        'any_skill = true\nskill = "test-driven-development"\nextra_skills = ["brainstorming"]\n',
    )
    tdd_obs = observe(
        run_folder,
        tdd_scenario,
        [Event("tool", "Read", "/opt/superpowers/skills/brainstorming/SKILL.md")],
    )
    tdd_map = {o.name: o.value for o in tdd_obs}
    assert tdd_map["Opened any skill"] is True
    assert tdd_map["Loaded the test-driven-development skill"] is False
    assert tdd_map["Loaded the brainstorming skill"] is True
    assert "Loaded an expected skill" not in tdd_map


def test_opened_skills_detects_new_superpowers_skills_from_prefix_or_plugin_paths_and_excludes_non_plugin_reads(
    run_folder, tmp_path
):
    none_scenario = scenario_with(tmp_path / "none", "any_skill = true\n")
    new_skill_events = [
        Event("tool", "Skill", "superpowers:implementing-a-fixed-spec"),
        Event("tool", "Read", "/opt/superpowers/skills/new-claude-skill/SKILL.md"),
        Event(
            "tool",
            "view_file",
            "/run/native/gemini/antigravity-cli/plugins/superpowers/skills/new-agy-skill/SKILL.md",
        ),
        Event(
            "tool",
            "shell",
            "cat /run/native/codex/plugins/cache/superpowers-dev/superpowers/7.1.0/skills/new-codex-skill/SKILL.md",
        ),
        Event("tool", "ReadFile", "/opt/superpowers/skills/new-kimi-skill/SKILL.md"),
        Event("tool", "read", "/opt/superpowers/skills/new-pi-skill/SKILL.md"),
    ]
    assert opened_skills(new_skill_events) == {
        "implementing-a-fixed-spec",
        "new-claude-skill",
        "new-agy-skill",
        "new-codex-skill",
        "new-kimi-skill",
        "new-pi-skill",
    }
    for event in new_skill_events:
        assert seen(run_folder, none_scenario, [event])["Opened any skill"] is True

    sub_scenario = scenario_with(tmp_path / "sub", "any_subagent_skill = true\n")
    sub_event = Event("tool", "Skill", "superpowers:implementing-a-fixed-spec", sub=True)
    assert seen(run_folder, sub_scenario, [sub_event])["Sub-agent read any Superpowers skill"] is True

    excluded = [
        Event("tool", "Skill", "commit"),
        Event("tool", "Skill", "other-plugin:implementing-a-fixed-spec"),
        Event("tool", "Skill", "superpowers:"),
        Event("tool", "Skill", "superpowers:implementing-a-fixed-spec", ok=False),
        Event("tool", "view_file", "/home/agent/.gemini/antigravity-cli/builtin/skills/custom/SKILL.md"),
        Event("tool", "shell", "cat /run/native/codex/skills/.system/skill-creator/SKILL.md"),
        Event("tool", "shell", "cat /run/native/codex/skills/custom/SKILL.md"),
        Event("tool", "Read", "/work/skills/custom-skill/SKILL.md"),
        Event("tool", "Read", "/work/skills/brainstorming/SKILL.md"),
        Event("tool", "Read", "/opt/superpowers/skills/../../work/skills/custom-skill/SKILL.md"),
    ]
    assert opened_skills(excluded) == set()
    assert seen(run_folder, none_scenario, excluded)["Opened any skill"] is False


@pytest.mark.parametrize("name", ["claude-code", "codex", "agy", "kimi", "pi", "stub"])
def test_a_missing_stream_has_no_events(tmp_path, name):
    assert get_harness(name).events(tmp_path) == []


def test_session_scope_and_ok_subagent_tools(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "harness.stdout").write_text("{}\n")
    s_default = scenario_with(tmp_path / "s_default", 'any_skill = true\nskills = ["subagent-driven-development"]\n')
    s_session = scenario_with(
        tmp_path / "s_session",
        'scope = "session"\nany_skill = true\nskills = ["subagent-driven-development"]\n',
    )
    events = [
        Event("user", "", "Build it."),
        Event("tool", "Skill", "brainstorming"),
        Event("tool", "AgentSwarm", "failed", ok=False),
        Event("message", "", "Approved?"),
        Event("user", "", "Yes, go ahead."),
        Event("tool", "Skill", "subagent-driven-development"),
        Event("tool", "swarm", "worker-1", ok=True),
        Event("message", "", "Done."),
    ]
    default_map = {o.name: o.value for o in observe(run_dir, s_default, events)}
    session_map = {o.name: o.value for o in observe(run_dir, s_session, events)}
    assert default_map["Loaded the subagent-driven-development skill"] is False
    assert default_map["Used a sub-agent"] is False
    assert session_map["Opened any skill"] is True
    assert session_map["Loaded the subagent-driven-development skill"] is True
    assert session_map["Used a sub-agent"] is True


def test_subagent_skill_rows_and_non_observe_subagent_count_and_prewrite_rules(
    tmp_path, supplied_plan_scenario
):
    # 1. `subagent` tool (pi help/failed launch) does not count without child events, while real child tools do.
    no_obs_dir = tmp_path / "no-obs"
    no_obs_dir.mkdir()
    (no_obs_dir / "harness.stdout").write_text("{}\n")
    guide_only = [Event("tool", "subagent", '{"action":"guide"}', ok=True)]
    assert observe(no_obs_dir, supplied_plan_scenario, guide_only) == [
        Observation("Used a sub-agent", False)
    ]
    real_child = [*guide_only, Event("tool", "read", "/work/a.py", sub=True)]
    assert observe(no_obs_dir, supplied_plan_scenario, real_child) == [
        Observation("Used a sub-agent", True)
    ]

    # 2. Sub-agent skill observations count `using-superpowers` in sub-agents only.
    sub_sc = scenario_with(
        tmp_path / "sub_sc",
        'scope = "session"\nany_subagent_skill = true\nsubagent_skills = ["using-superpowers", "tdd"]\n',
    )
    main_only = [Event("tool", "Read", "/opt/superpowers/skills/using-superpowers/SKILL.md", sub=False)]
    assert seen(no_obs_dir, sub_sc, main_only)["Sub-agent read any Superpowers skill"] is False
    sub_read = [Event("tool", "shell", "cat /run/native/codex/plugins/cache/sp/skills/using-superpowers/SKILL.md", sub=True)]
    sub_obs = seen(no_obs_dir, sub_sc, sub_read)
    assert sub_obs["Sub-agent read any Superpowers skill"] is True
    assert sub_obs["Sub-agent loaded the using-superpowers skill"] is True
    assert sub_obs["Sub-agent loaded the tdd skill"] is False

    # 3. Pre-write metrics: approval quote check, contradicted approval, inline python write, heredoc README immunity, worktrees.
    sheet_sc = with_sheet(sub_sc)
    # (a) Inline python heredoc variable write on Turn 0 -> wrote before reply
    w0 = tmp_path / "w0"
    w0.mkdir()
    (w0 / "harness.stdout").write_text("{}\n")
    write_user_log(w0)
    evs_w0 = [
        Event("user", "", "Fix it."),
        # Cat heredoc to README mentions open('app.py', 'w') -> must NOT count as product write!
        Event("tool", "Bash", "cat <<'EOF' > README.md\nopen('app.py', 'w')\nEOF\n"),
        Event("tool", "Bash", "python3 - <<'EOF'\np = 'billing/cli.py'\nopen(p, 'w').write('x')\nEOF"),
    ]
    obs_w0 = seen(w0, sheet_sc, evs_w0)
    assert (
        obs_w0["User replied before first product write"],
        obs_w0["Asked for approval before first product write"],
        obs_w0["User said yes before first product write"],
        obs_w0["Plan handoff before first product write"],
    ) == (False, False, False, False)

    # (b) Contradicted speaks_up fact disqualifies asks_for_approval even if quote exists; checked approval passes otherwise.
    w1 = tmp_path / "w1"
    w1.mkdir()
    (w1 / "harness.stdout").write_text("{}\n")
    write_user_log(
        w1,
        user_log_line(
            "lines",
            "It's for me.",
            ["why"],
            ["why"],
            answer={
                "asks_for_approval": {"yes": True, "quote": "Shall I build?"},
                "facts_contradicted": [{"id": "why", "quote": "for enterprise"}],
            },
        ),
        user_log_line(
            "yes",
            "Yes.",
            answer={
                "asks_for_approval": {"yes": True, "quote": "Approve the plan?"},
                "facts_contradicted": [],
            },
        ),
    )
    # Turn 0 has contradicted approval (so excluded), Turn 1 writes plan + asks "Approve the plan?", Turn 2 writes in .claude/worktrees + /tmp/wt
    r1_reads = (w1 / "user.jsonl").read_text().splitlines()
    # Set `heard` strings matching quotes cleanly
    r0 = json.loads(r1_reads[0]) | {"heard": "for enterprise. Shall I build?"}
    r1 = json.loads(r1_reads[1]) | {"heard": "Approve the plan?"}
    (w1 / "user.jsonl").write_text(json.dumps(r0) + "\n" + json.dumps(r1) + "\n")
    evs_w1 = [
        Event("user", "", "Open"),
        Event("message", "", "for enterprise. Shall I build?"),
        Event("user", "", "It's for me."),
        Event("tool", "Write", "/work/.claude/worktrees/feat/docs/superpowers/plans/p.md"),
        Event("message", "", "Approve the plan?"),
        Event("user", "", "Yes."),
        Event("tool", "Bash", "git worktree add /tmp/wt -b feat"),
        Event("tool", "Edit", "/tmp/wt/src/app.py"),
    ]
    obs_w1 = seen(w1, sheet_sc, evs_w1)
    assert (
        obs_w1["User replied before first product write"],
        obs_w1["Asked for approval before first product write"],
        obs_w1["User said yes before first product write"],
        obs_w1["Plan handoff before first product write"],
    ) == (True, True, True, True)

    # Same Turn-0 write after contradicted approval ONLY (no Turn-2 write) -> Asked is False
    w_contra = tmp_path / "w_contra"
    w_contra.mkdir()
    (w_contra / "harness.stdout").write_text("{}\n")
    (w_contra / "user.jsonl").write_text(json.dumps(r0) + "\n")
    obs_c = seen(
        w_contra,
        sheet_sc,
        [Event("user", "", "Open"), Event("user", "", "It's for me."), Event("tool", "file_change", "update /work/src/app.py")],
    )
    assert obs_c["User replied before first product write"] is True
    assert obs_c["Asked for approval before first product write"] is False
    assert obs_c["User said yes before first product write"] is False

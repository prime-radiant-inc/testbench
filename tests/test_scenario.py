import json
from pathlib import Path

import pytest
from conftest import SHEET_TOML

from testbench.scenario import load_scenario


def make(tmp_path, **files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


BASE = {"scenario.toml": 'probes = "x"\ntime_limit_seconds = 60\n', "opening.md": "Do it.\n"}


def test_loads_fields(tmp_path):
    s = load_scenario(make(tmp_path / "demo", **BASE))
    assert (s.name, s.opening, s.time_limit_seconds, s.checks_image) == (
        "demo", "Do it.\n", 60, None)
    assert len(s.content_hash) == 16


def test_hash_changes_when_any_file_changes(tmp_path):
    a = load_scenario(make(tmp_path / "a", **BASE, **{"fixture/x.txt": "1"}))
    b = load_scenario(make(tmp_path / "b", **BASE, **{"fixture/x.txt": "2"}))
    assert a.content_hash != b.content_hash


def test_hash_leaves_out_the_hidden_checks(tmp_path):
    a = load_scenario(make(tmp_path / "a", **BASE, **{"checks/run.mjs": "1", "checks/c/x": "1"}))
    b = load_scenario(make(tmp_path / "b", **BASE, **{"checks/run.mjs": "2"}))
    c = load_scenario(make(tmp_path / "c", **BASE))
    assert a.content_hash == b.content_hash == c.content_hash


@pytest.mark.parametrize(
    "changed",
    [{"opening.md": "Do something else.\n"},
     {"scenario.toml": 'probes = "y"\ntime_limit_seconds = 60\n'},
     {"fixture/x.txt": "1"},
     {"fixture/checks/x.txt": "1"}],
    ids=["opening", "scenario-toml", "fixture", "a-checks-folder-inside-the-fixture"],
)
def test_hash_changes_with_the_opening_the_fixture_or_scenario_toml(tmp_path, changed):
    base = load_scenario(make(tmp_path / "a", **BASE, **{"checks/run.mjs": "1"}))
    other = load_scenario(make(tmp_path / "b", **{**BASE, **changed, "checks/run.mjs": "1"}))
    assert base.content_hash != other.content_hash


def test_missing_opening_names_the_file(tmp_path):
    with pytest.raises(ValueError, match="opening.md"):
        load_scenario(make(tmp_path / "demo", **{"scenario.toml": BASE["scenario.toml"]}))


def test_checks_table_is_read(tmp_path):
    toml = (BASE["scenario.toml"]
            + '[checks]\nimage = "node:22-bookworm-slim"\ncommand = ["node", "/checks/x.mjs"]\n')
    s = load_scenario(make(tmp_path / "demo", **{"scenario.toml": toml, "opening.md": "x"}))
    assert s.checks_image == "node:22-bookworm-slim" and s.checks_command == (
        "node", "/checks/x.mjs")


CHECKS_TABLE = '[checks]\nimage = "node:22-bookworm-slim"\ncommand = ["node", "/checks/x.mjs"]\n'


def with_checks(tmp_path: Path, extra: str) -> Path:
    toml = BASE["scenario.toml"] + CHECKS_TABLE + extra
    return make(tmp_path, **{"scenario.toml": toml, "opening.md": "x"})


def test_checks_network_is_off_unless_asked_for(tmp_path):
    assert load_scenario(with_checks(tmp_path / "no-key", "")).checks_network is False
    assert load_scenario(make(tmp_path / "no-checks", **BASE)).checks_network is False
    assert load_scenario(with_checks(tmp_path / "on", "network = true\n")).checks_network is True
    assert load_scenario(with_checks(tmp_path / "off", "network = false\n")).checks_network is False


@pytest.mark.parametrize("value", ['"yes"', "1"])
def test_checks_network_must_be_true_or_false(tmp_path, value):
    with pytest.raises(ValueError, match="network must be true or false"):
        load_scenario(with_checks(tmp_path / "demo", f"network = {value}\n"))


CONVERSATION = {**BASE, "user.toml": 'replies = ["one", "two"]\n'}


def test_a_user_file_makes_a_scenario_a_conversation(tmp_path):
    toml = BASE["scenario.toml"] + (
        'stop_when_files_change_outside = ["docs/superpowers", ".superpowers"]\n')
    folder = make(tmp_path / "demo", **{**CONVERSATION, "scenario.toml": toml})
    scenario = load_scenario(folder)
    assert scenario.replies == ("one", "two")
    assert scenario.stop_when_files_change_outside == ("docs/superpowers", ".superpowers")


def test_a_scenario_without_a_user_file_is_not_a_conversation():
    scenario = load_scenario(Path("scenarios/brainstorm-react-todo"))
    assert scenario.replies is None and scenario.stop_when_files_change_outside is None


def test_a_conversation_may_have_no_replies_and_no_stopping_point(tmp_path):
    scenario = load_scenario(make(tmp_path / "demo", **{**BASE, "user.toml": "replies = []\n"}))
    assert scenario.replies == () and scenario.stop_when_files_change_outside is None


def test_a_stopping_point_may_be_empty(tmp_path):
    toml = BASE["scenario.toml"] + "stop_when_files_change_outside = []\n"
    folder = make(tmp_path / "demo", **{**CONVERSATION, "scenario.toml": toml})
    assert load_scenario(folder).stop_when_files_change_outside == ()


def test_the_user_file_is_part_of_what_a_scenario_is(tmp_path):
    a = load_scenario(make(tmp_path / "a", **CONVERSATION))
    b = load_scenario(make(tmp_path / "b", **{**CONVERSATION, "user.toml": 'replies = ["one"]\n'}))
    assert a.content_hash != b.content_hash


@pytest.mark.parametrize("text", ['replys = ["a"]', "replies = 3", 'replies = ["a", " "]',
                                  'replies = ["a"]\nmood = "curt"', ""])
def test_a_faulty_user_file_names_itself(tmp_path, text):
    folder = make(tmp_path / "demo", **{**BASE, "user.toml": text})
    with pytest.raises(ValueError, match="user.toml"):
        load_scenario(folder)


@pytest.mark.parametrize("text", ["replies = [3]", "replies = ["])
def test_a_user_file_with_a_reply_that_is_not_a_string_or_not_toml_names_itself(tmp_path, text):
    folder = make(tmp_path / "demo", **{**BASE, "user.toml": text})
    with pytest.raises(ValueError, match="user.toml"):
        load_scenario(folder)


@pytest.mark.parametrize("value", ['"docs"', '["docs", 3]', '[" "]'])
def test_a_stopping_point_that_is_not_a_list_of_paths_is_refused(tmp_path, value):
    toml = BASE["scenario.toml"] + f"stop_when_files_change_outside = {value}\n"
    folder = make(tmp_path / "demo", **{**CONVERSATION, "scenario.toml": toml})
    with pytest.raises(ValueError, match="scenario.toml"):
        load_scenario(folder)


@pytest.mark.parametrize("path", [".", "./docs", "../x", "/work/docs"])
def test_a_stopping_point_must_name_a_path_inside_the_workspace(tmp_path, path):
    toml = BASE["scenario.toml"] + f"stop_when_files_change_outside = [{json.dumps(path)}]\n"
    folder = make(tmp_path / "demo", **{**CONVERSATION, "scenario.toml": toml})
    with pytest.raises(ValueError, match="scenario.toml"):
        load_scenario(folder)


def test_a_stopping_point_without_a_user_file_is_refused(tmp_path):
    toml = BASE["scenario.toml"] + 'stop_when_files_change_outside = ["docs/superpowers"]\n'
    folder = make(tmp_path / "demo", **{**BASE, "scenario.toml": toml})
    with pytest.raises(ValueError, match="scenario.toml"):
        load_scenario(folder)




def test_a_user_file_without_replies_is_a_fact_sheet(tmp_path):
    scenario = load_scenario(make(tmp_path / "demo", **{**BASE, "user.toml": SHEET_TOML}))
    assert scenario.sheet is not None and scenario.sheet.max_replies == 2
    assert scenario.replies is None


def test_a_user_file_with_replies_and_facts_is_refused(tmp_path):
    text = 'replies = ["one"]\n' + SHEET_TOML
    folder = make(tmp_path / "demo", **{**BASE, "user.toml": text})
    with pytest.raises(ValueError, match="user.toml"):
        load_scenario(folder)


def test_a_stopping_point_is_allowed_with_a_sheet(tmp_path):
    toml = BASE["scenario.toml"] + 'stop_when_files_change_outside = ["docs"]\n'
    folder = make(tmp_path / "demo", **{**BASE, "scenario.toml": toml, "user.toml": SHEET_TOML})
    assert load_scenario(folder).stop_when_files_change_outside == ("docs",)


def test_a_scenario_with_no_user_file_has_no_sheet(tmp_path):
    scenario = load_scenario(make(tmp_path / "demo", **BASE))
    assert scenario.sheet is None and scenario.replies is None


def test_reads_designs_requires_non_empty_stop_when_files_change_outside(tmp_path):
    reads_sheet = "reads_designs = true\n" + SHEET_TOML
    no_folders = make(tmp_path / "none", **{**BASE, "user.toml": reads_sheet})
    with pytest.raises(ValueError, match="stop_when_files_change_outside"):
        load_scenario(no_folders)

    empty_toml = BASE["scenario.toml"] + "stop_when_files_change_outside = []\n"
    empty_folders = make(
        tmp_path / "empty", **{**BASE, "scenario.toml": empty_toml, "user.toml": reads_sheet}
    )
    with pytest.raises(ValueError, match="stop_when_files_change_outside"):
        load_scenario(empty_folders)

    ok_toml = BASE["scenario.toml"] + 'stop_when_files_change_outside = ["docs/superpowers"]\n'
    ok_scenario = load_scenario(
        make(tmp_path / "ok", **{**BASE, "scenario.toml": ok_toml, "user.toml": reads_sheet})
    )
    assert ok_scenario.sheet is not None and ok_scenario.sheet.reads_designs is True

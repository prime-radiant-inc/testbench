import csv
import dataclasses
import io
import json
import re
from collections.abc import Sequence
from html import escape
from pathlib import Path

import pytest
from conftest import (
    PRICES,
    PRICES_ID,
    look_found,
    priced_call,
    runs_of,
    save,
    text,
    tool_use,
    user_line,
    user_log_line,
    with_sheet,
    write_user_log,
)

from testbench.batch import Arm, Batch, Pair, PlannedRun, planned_runs
from testbench.page import attempts_csv, render_page
from testbench.scenario import Scenario, load_scenario

OBSERVE_TOML = """\
[[said]]
name = "Offered to skip the questions"
pattern = '(?i)skip the questions'
"""
ASKS = "What is it for?"
OFFERS = "I can skip the questions if you like. What is it for?"
SCRIPT = "<script>alert(1)</script> What is it for?"
TIMED_OUT_DETAIL = "the session was stopped at the time limit"
EXPLANATION = (
    "Each attempt is one first turn: what the agent did and said before it stopped for the "
    'user, or until the time limit. "Runs completed" is out of the runs that were started. '
    "Every other figure counts the sessions that ran, to their end or to the time limit; a "
    "spend, time, token or checks figure that includes sessions stopped at the limit says how "
    "many. A figure marked "
    '"clear" differs from the arm to its left by more than chance explains, at about the '
    "one-in-twenty level. A figure with no mark means these runs cannot tell, not that nothing "
    "changed. A mark needs five runs a side."
)


def make_scenario(root: Path, name: str) -> Scenario:
    folder = root / name
    (folder / "checks").mkdir(parents=True)
    (folder / "scenario.toml").write_text("time_limit_seconds = 600\n")
    (folder / "opening.md").write_text("Let's add a <b>--dry-run</b> flag.\n")
    (folder / "checks/observe.toml").write_text(OBSERVE_TOML)
    return load_scenario(folder)


@pytest.fixture
def page_batch(tmp_path) -> Batch:
    return Batch(
        name="page-test",
        repeats=5,
        parallel=1,
        spend_cap_usd=10.0,
        scenarios=(make_scenario(tmp_path / "scenarios", "ask-first"),),
        arms=(Arm("first", "a" * 40), Arm("second", "b" * 40), Arm("third", None)),
        pairs=(Pair("claude-code", "2.1.321", "gpt-6.1-sol", "high"),),
    )


def save_turn(runs_root: Path, planned: PlannedRun, *lines: str, diff: str = "",
              **fields: object) -> Path:
    """A run folder with a record, a meter log, a Claude Code stream of these lines and a
    workspace diff."""
    folder = save(runs_root, planned, **fields)
    (folder / "harness.stdout").write_text("".join(lines))
    (folder / "workspace.diff").write_text(diff)
    return folder


def save_said(runs_root: Path, batch: Batch, scenario: Scenario, offering_arms: Sequence[str]
              ) -> None:
    """One run per planned run of the scenario: the offering arms offer to skip the
    questions, the others only ask."""
    for planned in planned_runs(batch):
        if planned.scenario == scenario:
            words = OFFERS if planned.arm.name in offering_arms else ASKS
            save_turn(runs_root, planned, text(words))


def first_arm(batch: Batch) -> list[PlannedRun]:
    return runs_of(batch, "first")


@pytest.fixture
def runs_with_events(page_batch, tmp_path) -> Path:
    runs_root = tmp_path / "runs"
    first = first_arm(page_batch)
    save_turn(runs_root, first[0],
              tool_use("Skill", {"skill": "superpowers:brainstorming"}),
              tool_use("Bash", {"command": "ls"}),
              text("I'm using the brainstorming skill."),
              tool_use("Read", {"file_path": "/work/ledger/cli.py"}, parent="t0"),
              text(ASKS))
    save_turn(runs_root, first[1], text(SCRIPT))
    diff = ("diff --git a/docs/design.md b/docs/design.md\n"
            "diff --git a/ledger/__pycache__/cli.cpython-312.pyc "
            "b/ledger/__pycache__/cli.cpython-312.pyc\n")
    save_turn(runs_root, first[2], text(ASKS), diff=diff)
    for planned in first[3:] + runs_of(page_batch, "third"):
        save_turn(runs_root, planned, text(ASKS))
    for planned in runs_of(page_batch, "second"):
        save_turn(runs_root, planned, text(OFFERS))
    return runs_root


@pytest.fixture
def runs_all_alike(page_batch, tmp_path) -> Path:
    runs_root = tmp_path / "runs"
    save_said(runs_root, page_batch, page_batch.scenarios[0], [])
    return runs_root


@pytest.fixture
def runs_one_missing_one_timed_out(page_batch, tmp_path) -> Path:
    runs_root = tmp_path / "runs"
    first = first_arm(page_batch)
    for planned in first[:3]:
        save_turn(runs_root, planned, text(ASKS))
    save_turn(runs_root, first[3], text(ASKS), status="timed_out", ended="time_limit",
              detail=TIMED_OUT_DETAIL)
    return runs_root


@pytest.fixture
def runs_one_without_stdout(page_batch, tmp_path) -> Path:
    """Two completed runs: the first left no stream and no workspace diff, the second asked."""
    runs_root = tmp_path / "runs"
    save(runs_root, first_arm(page_batch)[0])
    save_turn(runs_root, first_arm(page_batch)[1], text(ASKS))
    return runs_root


def save_timed_out(runs_root: Path, planned: PlannedRun, *lines: str, **fields: object) -> Path:
    return save_turn(runs_root, planned, *lines, status="timed_out", ended="time_limit",
                     detail=TIMED_OUT_DETAIL, **fields)


@pytest.fixture
def runs_some_at_the_limit(page_batch, tmp_path) -> Path:
    """The first arm: five completed runs of 50 s at $0.10. The second: three completed runs of
    600 s at $0.10, and two stopped at the limit after 600 s at $1.24, one of them with a call
    of unknown usage."""
    runs_root = tmp_path / "runs"
    for planned in first_arm(page_batch):
        save_turn(runs_root, planned, text(ASKS))
    second = runs_of(page_batch, "second")
    for planned in second[:3]:
        save_turn(runs_root, planned, text(ASKS), harness_seconds=600.0)
    save_timed_out(runs_root, second[3], text(ASKS), spend=1.24, harness_seconds=600.0)
    save_timed_out(runs_root, second[4], text(ASKS), spend=1.24, harness_seconds=600.0,
                   unknown_usage_calls=1)
    return runs_root


def attempt_cell(html: str, runs_root: Path, planned: PlannedRun) -> str:
    """The attempt's cell, which ends with its folder."""
    folder = html.index(str(planned.folder(runs_root).relative_to(runs_root)))
    return html[html.rindex("<td", 0, folder):html.index("</td>", folder)]


def section(html: str, section_id: str) -> str:
    return html.split(f'<section id="{section_id}">')[1].split("</section>")[0]


def test_what_the_agent_said_is_shown_as_text(page_batch, runs_with_events):
    html = render_page(page_batch, runs_with_events, PRICES_ID, PRICES)
    assert "&lt;script&gt;alert(1)&lt;/script&gt; What is it for?" in html
    assert "<script" not in html


def test_the_opening_message_is_shown_as_text(page_batch, runs_with_events):
    html = render_page(page_batch, runs_with_events, PRICES_ID, PRICES)
    assert "<blockquote>Let&#x27;s add a &lt;b&gt;--dry-run&lt;/b&gt; flag.\n</blockquote>" in html


def test_the_page_stands_alone(page_batch, runs_with_events):
    html = render_page(page_batch, runs_with_events, PRICES_ID, PRICES)
    assert 'href="#scenario-ask-first"' in html
    assert not re.search(r'(href|src)="(?!#)', html)
    assert html.count("<style>") == 1


def test_the_header_names_the_batch_its_arms_and_its_runs(page_batch,
                                                          runs_one_missing_one_timed_out):
    html = render_page(page_batch, runs_one_missing_one_timed_out, PRICES_ID, PRICES)
    assert "<h1>page-test</h1>" in html
    assert "first aaaaaaaa · second bbbbbbbb · third no plugin" in html
    assert "1 scenarios · 1 harnesses · 3 of 15 runs completed" in html
    assert f"Price table: {PRICES_ID}" in html
    assert f"<p>{EXPLANATION}</p>" in html


def test_counts_and_marks_in_the_overview(page_batch, runs_with_events):
    # three arms; turns offering to skip: 0 of 5, then 5 of 5, then 0 of 5
    html = render_page(page_batch, runs_with_events, PRICES_ID, PRICES)
    overview = section(html, "overview")
    assert overview.startswith('<h2>Overview</h2><div class="scroll"><table class="grid">')
    assert ('<tr><th rowspan="1"><a href="#scenario-ask-first">ask-first</a></th>'
            '<td>claude-code · gpt-6.1-sol</td><td><table class="cell">') in overview
    assert ("<tr><th>Offered to skip the questions</th>"
            "<td>0/5</td><td>5/5 · <strong>clear</strong></td>"
            "<td>0/5 · <strong>clear</strong></td>") in overview
    # Only "clear" is printed: a difference these runs cannot tell adds nothing.
    assert "<tr><th>Runs completed</th><td>5/5</td><td>5/5</td><td>5/5</td></tr>" in overview
    assert ("<tr><th>Spend per run</th><td>$0.10 (0.10–0.10)</td>"
            "<td>$0.10 (0.10–0.10)</td>") in overview
    assert "not clear" not in html


def test_figures_count_the_sessions_stopped_at_the_limit(page_batch, runs_some_at_the_limit):
    html = render_page(page_batch, runs_some_at_the_limit, PRICES_ID, PRICES)
    overview = section(html, "overview")
    assert ("<tr><th>Spend per run</th><td>$0.10 (0.10–0.10)</td>"
            "<td>$0.10 (0.10–1.24), 2 at the limit</td><td>–</td></tr>") in overview
    assert ("<tr><th>Time per run</th><td>50 s (50–50)</td>"
            "<td>600 s (600–600), 2 at the limit · <strong>clear</strong></td>") in overview
    # One stopped session's tokens are unknown, so the cell covers four runs, one at the limit.
    assert ("<tr><th>Output tokens</th><td>4,000 (4,000–4,000)</td>"
            "<td>4,000 (4,000–4,000), 4 of 5 runs, 1 at the limit</td>") in overview
    assert "<tr><th>Runs completed</th><td>5/5</td><td>3/5</td><td>–</td></tr>" in overview
    assert "<tr><th>Asked a question</th><td>5/5</td><td>5/5</td><td>–</td></tr>" in overview


def test_open_first_gives_figures_without_their_marks(page_batch, runs_some_at_the_limit):
    open_first = section(render_page(page_batch, runs_some_at_the_limit, PRICES_ID, PRICES),
                         "open-first")
    assert ("<li>Time per run on claude-code · gpt-6.1-sol: 50 s (50–50) → "
            "600 s (600–600), 2 at the limit (first → second)</li>") in open_first


def test_the_overview_rows_come_in_order_and_unused_ones_are_left_out(page_batch,
                                                                      runs_with_events):
    overview = section(render_page(page_batch, runs_with_events, PRICES_ID, PRICES), "overview")
    labels = re.findall(r"<tr><th>([^<]+)</th><td", overview)
    assert labels == ["Runs completed", "Looked at the project", "Used a sub-agent",
                      "Offered to skip the questions", "Asked a question",
                      "Changed project files", "Spend per run", "Time per run", "Output tokens"]


def test_open_first_names_the_scenario_and_why(page_batch, runs_with_events):
    html = render_page(page_batch, runs_with_events, PRICES_ID, PRICES)
    open_first = section(html, "open-first")
    assert 'Open first: <a href="#scenario-ask-first">ask-first</a>' in open_first
    assert ("<li>Offered to skip the questions on claude-code · gpt-6.1-sol: "
            "0/5 → 5/5 (first → second)</li>") in open_first
    assert ("<li>Offered to skip the questions on claude-code · gpt-6.1-sol: "
            "5/5 → 0/5 (second → third)</li>") in open_first
    assert "<strong>" not in open_first


@pytest.mark.parametrize(("offering_by_scenario", "opened"), [
    ({"ask-first": ["second"], "build-first": ["second"]}, "ask-first"),
    ({"ask-first": [], "build-first": ["second"]}, "build-first"),
])
def test_open_first_is_the_scenario_with_most_clear_cells_and_the_earlier_on_a_tie(
    page_batch, tmp_path, offering_by_scenario, opened
):
    build_first = make_scenario(tmp_path / "scenarios", "build-first")
    batch = dataclasses.replace(page_batch, scenarios=(*page_batch.scenarios, build_first))
    runs_root = tmp_path / "runs"
    for scenario in batch.scenarios:
        save_said(runs_root, batch, scenario, offering_by_scenario[scenario.name])
    open_first = section(render_page(batch, runs_root, PRICES_ID, PRICES), "open-first")
    assert f'Open first: <a href="#scenario-{opened}">{opened}</a>' in open_first


def test_open_first_gives_at_most_three_reasons(page_batch, tmp_path):
    runs_root = tmp_path / "runs"
    for planned in planned_runs(page_batch):
        offers = planned.arm.name == "second"
        save_turn(runs_root, planned, tool_use("Agent", {"description": "Look"}) if offers else "",
                  text(OFFERS if offers else ASKS))
    open_first = section(render_page(page_batch, runs_root, PRICES_ID, PRICES), "open-first")
    reasons = re.findall(r"<li>([^<]+)</li>", open_first)
    assert [reason.split(" on ")[0] for reason in reasons] == [
        "Used a sub-agent", "Used a sub-agent", "Offered to skip the questions"]


def test_nothing_clear_says_so(page_batch, runs_all_alike):
    html = render_page(page_batch, runs_all_alike, PRICES_ID, PRICES)
    assert "No difference in this batch is clear. Start with any scenario." in html
    assert "<strong>" not in html


def test_an_attempt_shows_the_turn_in_order(page_batch, runs_with_events):
    # one run: two actions, the message "I'm using the brainstorming skill.", one sub-agent
    # Read of /work/ledger/cli.py, the message "What is it for?"
    html = render_page(page_batch, runs_with_events, PRICES_ID, PRICES)
    turn = attempt_cell(html, runs_with_events, first_arm(page_batch)[0])
    places = [turn.index(part) for part in (
        "<summary>2 actions</summary>", "using the brainstorming skill.",
        "<summary>1 action</summary>", "What is it for?")]
    assert places == sorted(places)
    assert "Skill superpowers:brainstorming\nBash ls" in turn
    assert "sub-agent · Read /work/ledger/cli.py" in turn
    assert '<pre class="said">I&#x27;m using the brainstorming skill.</pre>' in turn
    assert "ask-first/" in turn
    assert "$0.10 · 50 s · 4,000 output tokens" in turn
    assert ("<li>Looked at the project</li><li>Used a sub-agent</li><li>Asked a question</li>"
            in turn)


def test_a_long_action_is_cut_at_160_characters(page_batch, tmp_path):
    runs_root = tmp_path / "runs"
    command = "echo " + "x" * 200
    save_turn(runs_root, first_arm(page_batch)[0], tool_use("Bash", {"command": command}))
    turn = attempt_cell(render_page(page_batch, runs_root, PRICES_ID, PRICES), runs_root,
                        first_arm(page_batch)[0])
    assert f"Bash {command[:160]}…" in turn and command[:161] not in turn


def test_an_action_of_many_lines_is_shown_on_one(page_batch, tmp_path):
    runs_root = tmp_path / "runs"
    save_turn(runs_root, first_arm(page_batch)[0],
              tool_use("Bash", {"command": "node <<'JS'\nconsole.log(1);\nJS"}))
    turn = attempt_cell(render_page(page_batch, runs_root, PRICES_ID, PRICES), runs_root,
                        first_arm(page_batch)[0])
    assert "<pre>Bash node &lt;&lt;&#x27;JS&#x27; console.log(1); JS</pre>" in turn


def test_changed_paths_are_listed(page_batch, runs_with_events):
    # one run's workspace.diff adds docs/design.md and a .pyc file
    html = render_page(page_batch, runs_with_events, PRICES_ID, PRICES)
    assert "docs/design.md" in html and ".pyc" not in html


def test_changed_paths_past_ten_are_counted(page_batch, tmp_path):
    runs_root = tmp_path / "runs"
    diff = "".join(f"diff --git a/f{n:02d}.py b/f{n:02d}.py\n" for n in range(13))
    save_turn(runs_root, first_arm(page_batch)[0], text(ASKS), diff=diff)
    turn = attempt_cell(render_page(page_batch, runs_root, PRICES_ID, PRICES), runs_root,
                        first_arm(page_batch)[0])
    assert "<li>f09.py</li>" in turn and "f10.py" not in turn
    assert "<li>and 3 more</li>" in turn


def attempt_rows(html: str, scenario: str) -> list[list[str]]:
    """Each repeat's row of the scenario's first attempts table, as its cells' contents."""
    table = section(html, f"scenario-{scenario}").split('<table class="grid attempts">')[1]
    rows = re.findall(r"<tr><th>\d+</th>(.*?)</tr>", table.split("</table>")[0], re.DOTALL)
    return [re.findall(r"<td>(.*?)</td>", row, re.DOTALL) for row in rows]


def test_missing_and_failed_attempts_are_shown(page_batch, runs_one_missing_one_timed_out):
    # one arm: five planned, one never run, one timed out
    html = render_page(page_batch, runs_one_missing_one_timed_out, PRICES_ID, PRICES)
    first_column = [cells[0] for cells in attempt_rows(html, "ask-first")]
    assert [cell == "not run" for cell in first_column] == [False, False, False, False, True]
    assert "<tr><th>Runs completed</th><td>3/4</td>" in html     # out of the runs with a record
    assert "<tr><th>Asked a question</th><td>4/4</td>" in html   # out of the sessions that ran
    assert "<tr><th>Spend per run</th><td>$0.10 (0.10–0.10), 1 at the limit</td>" in html
    timed_out = attempt_cell(html, runs_one_missing_one_timed_out, first_arm(page_batch)[3])
    assert (f'<p><strong>timed_out</strong></p>\n<p class="muted">{TIMED_OUT_DETAIL}</p>'
            in timed_out)
    missing = first_arm(page_batch)[4].folder(runs_one_missing_one_timed_out)
    assert str(missing.relative_to(runs_one_missing_one_timed_out)) not in html


def test_a_run_that_failed_to_start_and_one_of_unknown_spend(page_batch, tmp_path):
    runs_root = tmp_path / "runs"
    first = first_arm(page_batch)
    failed = save(runs_root, first[0], status="setup_failed", ended="broke",
                  detail="installing the arm failed with exit code 1", spend_usd=None)
    (failed / "meter.jsonl").unlink()
    save_turn(runs_root, first[1], text(ASKS), spend_usd=None,
              calls=[priced_call(0.10), priced_call(0.01, model="gpt-unpriced")])
    save_turn(runs_root, first[2], text(ASKS))
    html = render_page(page_batch, runs_root, PRICES_ID, PRICES)
    assert "<tr><th>Runs completed</th><td>2/3</td>" in html
    assert "<tr><th>Spend per run</th><td>$0.10 (0.10–0.10), 1 of 2 runs</td>" in html
    assert "<tr><th>Asked a question</th><td>2/2</td>" in html
    failed_cell = attempt_cell(html, runs_root, first[0])
    assert ('<p><strong>setup_failed</strong></p>\n'
            '<p class="muted">installing the arm failed with exit code 1</p>') in failed_cell
    assert "<p>spend unknown · 50 s · 4,000 output tokens</p>" in failed_cell
    assert "no stream" not in failed_cell
    unknown = attempt_cell(html, runs_root, first[1])
    assert "<p>spend unknown · 50 s · 4,000 output tokens</p>" in unknown
    assert "<strong>" not in unknown


def test_a_run_with_no_stream_still_renders(page_batch, runs_one_without_stdout):
    html = render_page(page_batch, runs_one_without_stdout, PRICES_ID, PRICES)
    turn = attempt_cell(html, runs_one_without_stdout, first_arm(page_batch)[0])
    assert "$0.10 · 50 s · 4,000 output tokens" in turn
    assert '<p class="muted">no stream · no diff</p>' in turn
    assert "<pre" not in turn and "<details" not in turn


def test_a_run_with_no_stream_is_left_out_of_what_is_read_from_it(page_batch,
                                                                  runs_one_without_stdout):
    html = render_page(page_batch, runs_one_without_stdout, PRICES_ID, PRICES)
    assert "<tr><th>Runs completed</th><td>2/2</td>" in html
    assert "<tr><th>Asked a question</th><td>1/1</td>" in html
    assert "<tr><th>Changed project files</th><td>0/1</td>" in html
    rows = list(csv.DictReader(io.StringIO(
        attempts_csv(page_batch, runs_one_without_stdout, PRICES_ID, PRICES))))
    without, asked = (next(row for row in rows if (row["arm"], row["repeat"]) == ("first", repeat))
                      for repeat in ("1", "2"))
    assert without["Asked a question"] == "" and without["Changed project files"] == ""
    assert asked["Asked a question"] == "yes" and asked["Changed project files"] == "no"


def test_rows_keep_their_order_when_the_first_run_has_no_stream(page_batch, tmp_path):
    runs_root = tmp_path / "runs"
    (save(runs_root, first_arm(page_batch)[0]) / "workspace.diff").write_text("")
    save_turn(runs_root, first_arm(page_batch)[1], text(ASKS))
    overview = section(render_page(page_batch, runs_root, PRICES_ID, PRICES), "overview")
    labels = re.findall(r"<tr><th>([^<]+)</th><td", overview)
    assert labels == ["Runs completed", "Looked at the project", "Used a sub-agent",
                      "Offered to skip the questions", "Asked a question",
                      "Changed project files", "Spend per run", "Time per run", "Output tokens"]


def test_each_pair_shows_its_own_runs(page_batch, tmp_path):
    # Two pairs, told apart by model: on the first, only the second arm offers to skip the
    # questions; on the second, only the first arm does, and every run costs $0.20.
    second_pair = Pair("claude-code", "2.1.321", "gpt-6-astra", "high")
    batch = dataclasses.replace(page_batch, pairs=(*page_batch.pairs, second_pair))
    runs_root = tmp_path / "runs"
    for planned in planned_runs(batch):
        on_second = planned.pair == second_pair
        offers = planned.arm.name == ("first" if on_second else "second")
        save_turn(runs_root, planned, text(OFFERS if offers else ASKS),
                  spend=0.20 if on_second else 0.10)
    html = render_page(batch, runs_root, PRICES_ID, PRICES)
    overview = section(html, "overview")
    # One row per pair, stacked, under the scenario's name, and no row of pair labels on top.
    assert ('<tr><th rowspan="2"><a href="#scenario-ask-first">ask-first</a></th>'
            '<td>claude-code · gpt-6.1-sol</td><td><table class="cell">') in overview
    assert '</table></td></tr><tr><td>claude-code · gpt-6-astra</td><td><table class="cell">' in (
        overview)
    assert "<th>claude-code" not in overview
    assert re.findall(r"<tr><th>Offered to skip the questions</th>(.*?)</tr>", overview) == [
        "<td>0/5</td><td>5/5 · <strong>clear</strong></td><td>0/5 · <strong>clear</strong></td>",
        "<td>5/5</td><td>0/5 · <strong>clear</strong></td><td>0/5</td>",
    ]
    assert re.findall(r"<tr><th>Spend per run</th><td>([^<]*)</td>", overview) == [
        "$0.10 (0.10–0.10)", "$0.20 (0.20–0.20)"]
    tables = section(html, "scenario-ask-first").split("<h3>")[1:]
    assert [table.split("</h3>")[0] for table in tables] == [
        "claude-code · gpt-6.1-sol", "claude-code · gpt-6-astra"]
    for pair, table in zip(batch.pairs, tables, strict=True):
        folders = re.findall(r'<p class="muted">([^<]*/\d\d-[^<]*)</p>', table)
        assert len(folders) == 15
        assert all(f"/{pair.slug}/" in folder for folder in folders), pair


def test_every_mini_table_has_the_same_columns_and_wraps(page_batch, runs_with_events):
    html = render_page(page_batch, runs_with_events, PRICES_ID, PRICES)
    assert ".cell { table-layout: fixed; width: 100%; }" in html
    assert ".cell tr > :first-child { width: 22%; }" in html
    assert "nowrap" not in html


def test_a_scenario_with_checks_and_no_observe_file(batch, runs_root_with_records):
    html = render_page(batch, runs_root_with_records, PRICES_ID, PRICES)
    assert "Hidden checks passed" in html and "Asked a question" not in html
    assert ("<tr><th>Hidden checks passed</th><td>51 (48–51) of 51</td><td>not graded</td></tr>"
            in html)


def test_first_try_checks_passed_shows_in_page_and_csv(page_batch, tmp_path):
    from conftest import save_grade

    from testbench.grade import FIRST_GRADE_FOLDER

    runs_root = tmp_path / "runs"
    planned = first_arm(page_batch)[0]
    folder = save(runs_root, planned)
    save_grade(folder, "graded", 5, 5, "5 of 5 checks passed")
    (folder / FIRST_GRADE_FOLDER).mkdir(parents=True)
    (folder / FIRST_GRADE_FOLDER / "grade.json").write_text(
        json.dumps({"status": "graded", "passed": 1, "total": 5, "score": 0.2, "detail": "1 of 5"})
    )
    html = render_page(page_batch, runs_root, PRICES_ID, PRICES)
    assert "First-hand-in check groups passed" in html
    rows = list(csv.DictReader(io.StringIO(attempts_csv(page_batch, runs_root, PRICES_ID, PRICES))))
    row = next(r for r in rows if r["repeat"] == "1" and r["arm"] == "first")
    assert row["first_checks_passed"] == "1" and row["first_checks_total"] == "5"


def test_attempts_csv(page_batch, runs_with_events):
    rows = list(csv.DictReader(io.StringIO(
        attempts_csv(page_batch, runs_with_events, PRICES_ID, PRICES))))
    assert len(rows) == len(planned_runs(page_batch))
    assert rows[0]["Offered to skip the questions"] in ("yes", "no") and rows[0]["folder"]
    assert list(rows[0]) == [
        "scenario", "harness", "cli_version", "model", "effort", "provider", "arm", "repeat", "status",
        "turns", "ended", "spend_usd", "seconds", "model_seconds", "uncached_input", "cache_read", "cache_write",
        "output",
        "checks_passed", "checks_total", "first_checks_passed", "first_checks_total",
        "user_replies", "user_facts", "user_spend_usd", "peak_concurrent_calls",
        "Looked at the project", "Used a sub-agent",
        "Offered to skip the questions", "Asked a question", "Changed project files", "folder"]
    assert rows[0] | {"folder": ""} == {
        "scenario": "ask-first", "harness": "claude-code", "cli_version": "2.1.321",
        "model": "gpt-6.1-sol", "effort": "high", "provider": "anthropic", "arm": "first", "repeat": "1",
        "status": "completed", "turns": "1", "ended": "harness_exit", "spend_usd": "0.1",
        "seconds": "50.0", "model_seconds": "2.0", "uncached_input": "100",
        "cache_read": "2000", "cache_write": "300", "output": "4000", "checks_passed": "",
        "checks_total": "", "first_checks_passed": "", "first_checks_total": "",
        "user_replies": "", "user_facts": "", "user_spend_usd": "", "peak_concurrent_calls": "",
        "Looked at the project": "yes", "Used a sub-agent": "yes",
        "Offered to skip the questions": "no", "Asked a question": "yes",
        "Changed project files": "no", "folder": ""}
    assert rows[0]["folder"] == str(
        first_arm(page_batch)[0].folder(runs_with_events).relative_to(runs_with_events))


def test_attempts_csv_leaves_figures_empty_for_a_run_with_no_record(
    page_batch, runs_one_missing_one_timed_out
):
    rows = list(csv.DictReader(io.StringIO(
        attempts_csv(page_batch, runs_one_missing_one_timed_out, PRICES_ID, PRICES))))
    missing = [row for row in rows if row["arm"] == "first" and row["repeat"] == "5"][0]
    assert missing["status"] == "not run"
    assert all(value == "" for key, value in missing.items() if key not in (
        "scenario", "harness", "cli_version", "model", "effort", "provider", "arm", "repeat", "status"))
    timed_out = [row for row in rows if row["arm"] == "first" and row["repeat"] == "4"][0]
    assert timed_out["status"] == "timed_out" and timed_out["Asked a question"] == "yes"


CONVERSATION_EXPLANATION = (
    "Each attempt is one session: a first turn, or, in a scenario with a user, a whole "
    "conversation shown in order. The yes-or-no rows describe the first turn unless a scenario "
    "or pre-write/user check tracks the whole session; pre-write and user rows come from "
    "the user's log and stream, and the user's spend is not in the spend figures. Time per "
    "run leaves out the time the agent waited for the user; when Codex asks in the middle of a "
    'turn it goes on working, so that wait stays in. "Runs completed" is out of the runs that were started. '
)


def with_replies(batch: Batch, *replies: str) -> Batch:
    """The batch with a scripted user, saying these replies, added to its scenario."""
    scenario = batch.scenarios[0]
    (scenario.path / "user.toml").write_text(f"replies = {json.dumps(list(replies))}\n")
    return dataclasses.replace(batch, scenarios=(load_scenario(scenario.path),))


def save_conversation(runs_root: Path, planned: PlannedRun, **fields: object) -> Path:
    return save_turn(runs_root, planned, user_line("hello"), text("What for?"),
                     user_line("<b>Just me.</b>"), text("Thanks."), **fields)


def test_a_conversation_is_shown_with_the_users_words(page_batch, tmp_path):
    batch = with_replies(page_batch, "<b>Just me.</b>")
    runs_root = tmp_path / "runs"
    planned = first_arm(batch)[0]
    save_conversation(runs_root, planned, turns=2, ended="user_done")
    html = render_page(batch, runs_root, PRICES_ID, PRICES)
    cell = attempt_cell(html, runs_root, planned)
    places = [cell.index(part) for part in
              ("What for?", '<pre class="user">&lt;b&gt;Just me.&lt;/b&gt;</pre>', "Thanks.")]
    assert places == sorted(places)
    assert ("<p>$0.10 · 50 s · 4,000 output tokens</p>\n"
            "<p>2 user turns · ended: the user had no more to say</p>") in cell
    assert "hello" not in cell                 # the opening is in the blockquote alone
    assert "pre.user {" in html


@pytest.mark.parametrize(("turns", "ended", "line"), [
    (1, "stopping_point", "1 user turn · ended: stopped when project files changed"),
    (1, "user_done", "1 user turn · ended: the user had no more to say"),
    (3, "time_limit", "3 user turns · ended: the time limit"),
    (2, "harness_exit", "2 user turns · ended: the session ended"),
    (2, "broke", "2 user turns · ended: the session could not go on"),
])
def test_a_session_says_how_many_user_turns_it_had_and_how_it_ended(page_batch, tmp_path,
                                                                    turns, ended, line):
    runs_root = tmp_path / "runs"
    planned = first_arm(page_batch)[0]
    save_turn(runs_root, planned, user_line("hello"), text(ASKS), turns=turns, ended=ended)
    cell = attempt_cell(render_page(page_batch, runs_root, PRICES_ID, PRICES), runs_root, planned)
    assert f"<p>{line}</p>" in cell


def test_a_one_message_attempt_shows_no_conversation_line(page_batch, runs_with_events):
    html = render_page(page_batch, runs_with_events, PRICES_ID, PRICES)
    # The page's opening explanation of a batch with no conversation names the first turn.
    assert "user turn" not in html and "first turn" not in html.split(EXPLANATION)[1]
    assert '<pre class="user">' not in html


def test_a_conversation_scenario_says_its_rows_are_of_the_first_turn(page_batch, tmp_path):
    batch = with_replies(page_batch, "Just me.")
    html = render_page(batch, tmp_path / "runs", PRICES_ID, PRICES)
    assert ("<blockquote>Let&#x27;s add a &lt;b&gt;--dry-run&lt;/b&gt; flag.\n</blockquote>"
            "<p>Unless a scenario tracks the whole session, the yes-or-no rows describe each "
            "session's first turn, before the user's first reply; pre-write and user rows "
            "describe the session up to the first product edit or the full conversation. For a "
            'session that went on past turn 1, "Changed project files" is left out unless the '
            "scenario uses session scope, since the diff is of the whole session.</p>") in section(
                html, "scenario-ask-first")


def test_a_batch_with_a_conversation_explains_that_an_attempt_is_a_session(page_batch,
                                                                           tmp_path):
    html = render_page(with_replies(page_batch), tmp_path / "runs", PRICES_ID, PRICES)
    assert f"<p>{CONVERSATION_EXPLANATION}" in html
    assert EXPLANATION.split('"Runs completed"')[1] in html
    assert "Each attempt is one first turn" not in html


def test_the_csv_has_turns_and_how_the_session_ended(page_batch, tmp_path):
    runs_root = tmp_path / "runs"
    first = first_arm(page_batch)
    save_conversation(runs_root, first[0], turns=2, ended="user_done")
    save_turn(runs_root, first[1], text(ASKS))
    header, *lines = list(csv.reader(io.StringIO(
        attempts_csv(page_batch, runs_root, PRICES_ID, PRICES))))
    assert header[header.index("status") + 1:][:2] == ["turns", "ended"]
    rows = [dict(zip(header, values, strict=True)) for values in lines]
    by_repeat = {row["repeat"]: row for row in rows if row["arm"] == "first"}
    assert (by_repeat["1"]["turns"], by_repeat["1"]["ended"]) == ("2", "user_done")
    assert (by_repeat["2"]["turns"], by_repeat["2"]["ended"]) == ("1", "harness_exit")
    assert (by_repeat["3"]["turns"], by_repeat["3"]["ended"]) == ("", "")


def with_sheet_user(batch: Batch) -> Batch:
    """The batch with a user who answers from a fact sheet added to its scenario."""
    return dataclasses.replace(batch, scenarios=(with_sheet(batch.scenarios[0]),))


# A conversation of six replies, one of each kind that has words, and the user's log of it.
REPLIES = (
    (user_log_line("lines", "It's for me, on my phone.", ["why", "device"], spend_usd=0.02),
     "from the sheet: why, device"),
    (user_log_line("lines", "Keep it <small>.", ["size", "why"], ["size"]),
     "from the sheet: size, why (objecting: size)"),
    (user_log_line("yes", "Yes."), "a yes"),
    (user_log_line("no-preference", "I'm not sure about that. Your call."),
     "fixed words: no view on the choice"),
    (user_log_line("not-sure", "I'm not sure about that. Your call."),
     "fixed words: no answer on the sheet"),
    (user_log_line("nothing-asked", "OK."), "fixed words: nothing was asked"),
)
# The reader's answer to the agent's last message, "Done.", as the user's log holds it.
FINISHED = user_log_line("finished", None, answer={
    "facts_asked": [], "facts_contradicted": [], "preference_choices": [],
    "asks_for_approval": {"yes": False, "quote": ""},
    "offers_choice": {"yes": False, "quote": ""}, "asks_uncovered": {"yes": False, "quote": ""},
    "says_finished": {"yes": True, "quote": " Done. "}})


def save_sheet_conversation(runs_root: Path, planned: PlannedRun, *,
                            log: bool = True) -> Path:
    """A session in which the agent asks before each of the six replies and then finishes,
    with the user's log of it unless `log` is false."""
    lines = [user_line("hello")]
    for number, (line, _) in enumerate(REPLIES, start=1):
        lines += [text(f"Question {number}?"), user_line(line["said"])]
    folder = save_turn(runs_root, planned, *lines, text("Done."), turns=7, ended="user_done")
    if log:
        write_user_log(folder, *(line for line, _ in REPLIES), FINISHED)
    return folder


def test_the_users_rows_and_figures_are_in_the_overview(page_batch, tmp_path):
    batch = with_sheet_user(page_batch)
    runs_root = tmp_path / "runs"
    for planned in first_arm(batch):
        save_sheet_conversation(runs_root, planned)
    overview = section(render_page(batch, runs_root, PRICES_ID, PRICES), "overview")
    labels = re.findall(r"<tr><th>([^<]+)</th><td", overview)
    assert labels == [
        "Runs completed", "Looked at the project", "Used a sub-agent",
        "Offered to skip the questions", "Asked a question",
        "The user&#x27;s purpose came out", "The user said yes to something",
        "The user objected to something", "The user had no answer to something",
        "The user reached its limit of replies", "Spend per run", "Time per run",
        "Output tokens", "Replies from the user", "Facts the user gave",
        "The user&#x27;s spend per run"]
    assert ("<tr><th>The user reached its limit of replies</th><td>5/5</td><td>–</td>"
            "<td>–</td></tr>") in overview
    assert "<tr><th>Replies from the user</th><td>6 (6–6)</td><td>–</td><td>–</td></tr>" in (
        overview)
    # why, device and size, with why counted once though it was said twice:
    assert "<tr><th>Facts the user gave</th><td>3 (3–3)</td><td>–</td><td>–</td></tr>" in (
        overview)
    assert ("<tr><th>The user&#x27;s spend per run</th><td>$0.08 (0.08–0.08)</td><td>–</td>"
            "<td>–</td></tr>") in overview


def test_without_user_logs_the_users_rows_and_figures_are_left_out(page_batch, tmp_path):
    batch = with_sheet_user(page_batch)
    runs_root = tmp_path / "runs"
    for planned in first_arm(batch):
        save_sheet_conversation(runs_root, planned, log=False)
    overview = section(render_page(batch, runs_root, PRICES_ID, PRICES), "overview")
    assert "The user" not in overview and "Replies from the user" not in overview


def test_each_reply_says_what_it_was_made_of(page_batch, tmp_path):
    batch = with_sheet_user(page_batch)
    runs_root = tmp_path / "runs"
    planned = first_arm(batch)[0]
    save_sheet_conversation(runs_root, planned)
    cell = attempt_cell(render_page(batch, runs_root, PRICES_ID, PRICES), runs_root, planned)
    for line, made_of in REPLIES:
        assert (f'<pre class="user">{escape(line["said"])}</pre>\n'
                f'<p class="muted">{escape(made_of)}</p>') in cell
    assert cell.count('<p class="muted">') == len(REPLIES) + 2  # and the finish and the folder


SENT_BACK_SAID = "Please use TypeScript, and add tests."
SENT_BACK_LINES = (["language", "tests-wanted"], ["language", "tests-wanted"])
SENT_BACK_MADE_OF = "from the sheet: language, tests-wanted (objecting: language, tests-wanted)"


def made_of_shown(page_batch: Batch, tmp_path: Path, look: object = None, *,
                  has_look: bool = True) -> str:
    """The cell of a session in which the agent finishes and the user sends it back with one
    reply, whose log line has `look` (None when the user did not look), or no `look` key, as
    a line from a user that never looks has, when `has_look` is false."""
    batch = with_sheet_user(page_batch)
    runs_root = tmp_path / "runs"
    planned = first_arm(batch)[0]
    folder = save_turn(runs_root, planned, user_line("hello"), text("Done."),
                       user_line(SENT_BACK_SAID), text("Done."), turns=2, ended="user_done")
    line = user_log_line("lines", SENT_BACK_SAID, *SENT_BACK_LINES)
    if has_look:
        line["look"] = look
    write_user_log(folder, line, FINISHED)
    return attempt_cell(render_page(batch, runs_root, PRICES_ID, PRICES), runs_root, planned)


def test_a_reply_after_a_look_says_what_the_user_saw(page_batch, tmp_path):
    cell = made_of_shown(page_batch, tmp_path, look_found(
        {"language": ["src/App.jsx", "src/main.jsx"], "tests-wanted": ["missing"]}))
    made_of = ("from the sheet: language, tests-wanted (objecting: language, tests-wanted); "
               "saw in the project: language: src/App.jsx, src/main.jsx; tests-wanted: missing")
    assert f'<p class="muted">{escape(made_of)}</p>' in cell


def test_a_reply_after_a_look_names_at_most_five_files_for_a_line(page_batch, tmp_path):
    cell = made_of_shown(page_batch, tmp_path, look_found(
        {"language": ["a", "b", "c", "d", "e", "f", "g"], "tests-wanted": ["missing"]}))
    assert "saw in the project: language: a, b, c, d, e and 2 more; tests-wanted: missing</p>" in (
        cell)


@pytest.mark.parametrize(("look", "has_look"), [
    (None, True), (look_found({}), True), (None, False)])
def test_a_reply_without_a_look_that_found_something_reads_as_before(page_batch, tmp_path,
                                                                     look, has_look):
    cell = made_of_shown(page_batch, tmp_path, look, has_look=has_look)
    assert f'<p class="muted">{escape(SENT_BACK_MADE_OF)}</p>' in cell
    assert "saw in the project" not in cell


def test_a_file_the_user_saw_is_shown_as_text(page_batch, tmp_path):
    cell = made_of_shown(page_batch, tmp_path, look_found({"language": ["src/<App>.jsx"]}))
    assert "saw in the project: language: src/&lt;App&gt;.jsx</p>" in cell
    assert "<App>" not in cell


def test_a_reply_after_reading_a_design_shows_the_design_quote_escaped(page_batch, tmp_path):
    from conftest import design_found

    batch = with_sheet_user(page_batch)
    runs_root = tmp_path / "runs"
    planned = first_arm(batch)[0]
    folder = save_turn(runs_root, planned, user_line("hello"), text("Does this design look good?"),
                       user_line(SENT_BACK_SAID), text("Done."), turns=2, ended="user_done")
    line = user_log_line(
        "lines",
        SENT_BACK_SAID,
        *SENT_BACK_LINES,
        design=design_found({"language": "Use <TypeScript> everywhere."}),
    )
    write_user_log(folder, line, FINISHED)
    cell = attempt_cell(render_page(batch, runs_root, PRICES_ID, PRICES), runs_root, planned)
    expected = (
        f"{SENT_BACK_MADE_OF}; saw in the design: "
        'language: "Use <TypeScript> everywhere."'
    )
    assert f'<p class="muted">{escape(expected)}</p>' in cell
    assert "<TypeScript>" not in cell


def test_a_session_the_agent_finished_shows_what_it_said(page_batch, tmp_path):
    batch = with_sheet_user(page_batch)
    runs_root = tmp_path / "runs"
    first = first_arm(batch)
    save_sheet_conversation(runs_root, first[0])
    # The user's limit, not the agent's finish, ended this one.
    limited = save_sheet_conversation(runs_root, first[1])
    write_user_log(limited, *(line for line, _ in REPLIES))
    html = render_page(batch, runs_root, PRICES_ID, PRICES)
    assert ("<p>7 user turns · ended: the user had no more to say</p>\n"
            '<p class="muted">the agent said it had finished: &quot;Done.&quot;</p>') in (
        attempt_cell(html, runs_root, first[0]))
    assert "the agent said it had finished" not in attempt_cell(html, runs_root, first[1])


def test_a_session_ended_by_two_empty_messages_says_so(page_batch, tmp_path):
    batch = with_sheet_user(page_batch)
    runs_root = tmp_path / "runs"
    first = first_arm(batch)
    silent = user_log_line("nothing-said", None)
    folder = save_sheet_conversation(runs_root, first[0])
    write_user_log(folder, *(line for line, _ in REPLIES), silent)
    # The agent, not the user, ended this one.
    stopped = save_turn(runs_root, first[1], text("Done."), turns=2, ended="stopping_point")
    write_user_log(stopped, silent)
    html = render_page(batch, runs_root, PRICES_ID, PRICES)
    cell = attempt_cell(html, runs_root, first[0])
    assert ("<p>7 user turns · ended: the user had no more to say</p>\n"
            '<p class="muted">the agent had sent two messages with nothing in them</p>') in cell
    assert "the agent said it had finished" not in cell
    assert "two messages with nothing in them" not in attempt_cell(html, runs_root, first[1])


def test_a_reply_without_its_log_line_says_nothing_of_what_it_was_made_of(page_batch,
                                                                         tmp_path):
    batch = with_sheet_user(page_batch)
    runs_root = tmp_path / "runs"
    first = first_arm(batch)
    save_sheet_conversation(runs_root, first[0], log=False)
    # A log whose words differ from the conversation's first reply.
    folder = save_sheet_conversation(runs_root, first[1])
    write_user_log(folder, user_log_line("yes", "Yes, go ahead."))
    html = render_page(batch, runs_root, PRICES_ID, PRICES)
    for planned in first[:2]:
        cell = attempt_cell(html, runs_root, planned)
        assert '<pre class="user">Yes.</pre>' in cell
        assert cell.count('<p class="muted">') == 1  # the folder


def test_the_csv_has_the_users_replies_and_spend(page_batch, tmp_path):
    batch = with_sheet_user(page_batch)
    runs_root = tmp_path / "runs"
    first = first_arm(batch)
    save_sheet_conversation(runs_root, first[0])
    save_sheet_conversation(runs_root, first[1], log=False)
    empty = save_turn(runs_root, first[2], user_line("hello"), text("Building it now."))
    (empty / "user.jsonl").write_text("")
    rows = list(csv.DictReader(io.StringIO(attempts_csv(batch, runs_root, PRICES_ID, PRICES))))
    by_repeat = {row["repeat"]: row for row in rows if row["arm"] == "first"}
    figures = {r: (by_repeat[r]["user_replies"], by_repeat[r]["user_spend_usd"])
               for r in ("1", "2", "3")}
    assert figures["1"][0] == "6" and float(figures["1"][1]) == pytest.approx(0.08)
    assert figures["2"] == ("", "") and figures["3"] == ("0", "0.0")
    assert [by_repeat[r]["user_facts"] for r in ("1", "2", "3")] == ["3", "", "0"]
    assert by_repeat["3"]["The user's purpose came out"] == "no"


def test_a_batch_with_a_sheet_user_explains_that_an_attempt_is_a_session(page_batch,
                                                                         tmp_path):
    html = render_page(with_sheet_user(page_batch), tmp_path / "runs", PRICES_ID, PRICES)
    assert f"<p>{CONVERSATION_EXPLANATION}" in html
    assert "<p>Unless a scenario tracks the whole session, the yes-or-no rows describe each" in html


def test_compare_pairs_marks_pairwise_left_neighbor_and_emits_provider_in_csv(
    page_batch, tmp_path
):
    from testbench.readout import render_readout

    pair_a = Pair("claude-code", "2.1.321", "claude-opus-5-5", "high")
    pair_b = Pair("claude-code", "2.1.321", "claude-sonnet-5-5", "high", provider="openrouter")
    batch = dataclasses.replace(
        page_batch,
        arms=(page_batch.arms[0],),
        pairs=(pair_a, pair_b),
        compare="pairs",
    )
    runs_root = tmp_path / "runs"
    for planned in planned_runs(batch):
        on_b = planned.pair == pair_b
        save_turn(
            runs_root,
            planned,
            text(OFFERS if on_b else ASKS),
            spend=0.30 if on_b else 0.10,
        )

    md = render_readout(batch, runs_root, PRICES_ID, PRICES)
    assert "## ask-first, first" in md
    assert "claude-code 2.1.321 · claude-sonnet-5-5 (high) [openrouter]" in md
    assert "| Offered to skip the questions | 0/5 | 5/5 · clear |" in md

    html = render_page(batch, runs_root, PRICES_ID, PRICES)
    overview = section(html, "overview")
    assert "claude-code 2.1.321 · claude-sonnet-5-5 (high) [openrouter]" in overview
    assert "<td>0/5</td><td>5/5 · <strong>clear</strong></td>" in overview

    # Overriding compare back to "arms" on CLI flips orientation cleanly.
    md_arms = render_readout(batch, runs_root, PRICES_ID, PRICES, compare="arms")
    assert "## ask-first, claude-code 2.1.321 claude-opus-5-5 high" in md_arms

    csv_rows = list(csv.DictReader(io.StringIO(attempts_csv(batch, runs_root, PRICES_ID, PRICES))))
    assert {r["provider"] for r in csv_rows} == {"anthropic", "openrouter"}


def test_page_excludes_zero_call_dead_sessions_from_negative_trigger_denominators(tmp_path):
    sdir = tmp_path / "scenarios" / "trigger-x"
    (sdir / "checks").mkdir(parents=True)
    (sdir / "scenario.toml").write_text("time_limit_seconds = 180\n")
    (sdir / "opening.md").write_text("Design a thing.\n")
    (sdir / "checks/observe.toml").write_text('any_skill = true\nskill = "brainstorming"\n')
    scenario = load_scenario(sdir)
    batch = Batch(
        name="dead-denom",
        repeats=3,
        parallel=1,
        spend_cap_usd=10.0,
        scenarios=(scenario,),
        arms=(Arm("v7.0.2", "a" * 40),),
        pairs=(Pair("claude-code", "2.1.321", "gpt-6.1-sol", "high"),),
        compare="pairs",
    )
    runs_root = tmp_path / "runs"
    planned = planned_runs(batch)
    for p in planned[:2]:
        save_turn(
            runs_root,
            p,
            tool_use("Skill", {"skill": "superpowers:brainstorming"}),
            text("What is it for?"),
        )
    save_turn(
        runs_root,
        planned[2],
        calls=[],
        model_calls=0,
        spend=0.0,
        status="timed_out",
        ended="time_limit",
        detail=TIMED_OUT_DETAIL,
    )

    overview = section(render_page(batch, runs_root, PRICES_ID, PRICES), "overview")
    assert "<tr><th>Runs completed</th><td>2/3</td></tr>" in overview
    assert "<tr><th>Opened any skill</th><td>2/2</td></tr>" in overview
    assert "<tr><th>Loaded the brainstorming skill</th><td>2/2</td></tr>" in overview
    assert "<tr><th>Changed project files</th><td>0/2</td></tr>" in overview

    csv_rows = list(csv.DictReader(io.StringIO(attempts_csv(batch, runs_root, PRICES_ID, PRICES))))
    by_repeat = {row["repeat"]: row for row in csv_rows}
    assert by_repeat["1"]["Opened any skill"] == "yes"
    assert by_repeat["3"]["status"] == "timed_out"
    assert by_repeat["3"]["Opened any skill"] == ""
    assert by_repeat["3"]["Changed project files"] == ""


def test_page_renders_collapsible_preview_and_model_time_when_concurrent(page_batch, tmp_path):
    runs_root = tmp_path / "runs"
    planned = first_arm(page_batch)[0]
    calls = [
        {**priced_call(0.10), "t_start": 10.0, "t_end": 25.0},
        {**priced_call(0.10), "t_start": 12.0, "t_end": 32.0},
    ]
    folder = save_turn(
        runs_root,
        planned,
        text("Here is the fractal."),
        calls=calls,
        harness_seconds=25.0,
        peak_concurrent_calls=2,
    )
    (folder / "preview.txt").write_text("=== mandelbrot ===\n<script>art</script>\n")

    html = render_page(page_batch, runs_root, PRICES_ID, PRICES)
    overview = section(html, "overview")
    assert "<tr><th>Model time per run</th><td>35 s (35–35)</td>" in overview
    assert overview.index("Model time per run") > overview.index("Time per run")

    cell = attempt_cell(html, runs_root, planned)
    preview_html = "<details><summary>Preview</summary><pre>=== mandelbrot ===\n&lt;script&gt;art&lt;/script&gt;\n</pre></details>"
    assert preview_html in cell
    assert cell.index(preview_html) < cell.index('<pre class="said">Here is the fractal.</pre>')

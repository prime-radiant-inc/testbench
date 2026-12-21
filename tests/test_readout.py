import dataclasses
import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from conftest import (
    FIRST_ARM_SECONDS,
    PRICES,
    PRICES_ID,
    line,
    priced_call,
    runs_of,
    save,
    save_grade,
    save_graded,
    write_log,
)

from testbench.batch import Arm, Batch, PlannedRun
from testbench.readout import mark, mark_counts, render_readout, summarize
from testbench.usage import Price


def readout(batch: Batch, runs_root: Path, prices: dict[str, Price] = PRICES) -> str:
    return render_readout(batch, runs_root, PRICES_ID, prices)


@pytest.fixture
def runs_root_with_one_timeout(batch, tmp_path) -> Path:
    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    save(runs_root, first[0])
    save(runs_root, first[1])
    save(runs_root, first[2], status="timed_out", ended="time_limit",
         detail="the session was stopped at the time limit")
    for planned in runs_of(batch, "none"):
        save(runs_root, planned)
    return runs_root


SECOND_ARM_SECONDS = [153, 200, 211, 240, 257]


def save_timed_out(runs_root: Path, planned: Sequence[PlannedRun]) -> None:
    for run in planned:
        save(runs_root, run, status="timed_out", ended="time_limit",
             detail="the session was stopped at the time limit")


@pytest.fixture
def batch_of_two_arms(batch) -> Batch:
    return dataclasses.replace(batch, repeats=5)


@pytest.fixture
def batch_of_three_arms(batch_of_two_arms) -> Batch:
    third = Arm("v7.1.0", "3c1e5f0a9b8d7c6e5f4a3b2c1d0e9f8a7b6c5d4e")
    return dataclasses.replace(batch_of_two_arms, arms=(*batch_of_two_arms.arms, third))


@pytest.fixture
def runs_root_with_five_runs_each(batch_of_two_arms, tmp_path) -> Path:
    runs_root = tmp_path / "runs"
    save_graded(runs_root, runs_of(batch_of_two_arms, "v7.0.2"), FIRST_ARM_SECONDS, [51] * 5)
    save_graded(runs_root, runs_of(batch_of_two_arms, "none"), SECOND_ARM_SECONDS, [51] * 5)
    return runs_root


@pytest.fixture
def runs_root_three_arms(batch_of_three_arms, tmp_path) -> Path:
    runs_root = tmp_path / "runs"
    save_graded(runs_root, runs_of(batch_of_three_arms, "v7.0.2"), FIRST_ARM_SECONDS, [51] * 5)
    save_graded(runs_root, runs_of(batch_of_three_arms, "none"), SECOND_ARM_SECONDS, [51] * 5)
    save_graded(runs_root, runs_of(batch_of_three_arms, "v7.1.0"), [48, 51, 55, 58, 62],
                [45, 46, 47, 48, 49])
    return runs_root


@pytest.fixture
def runs_root_second_arm_all_timed_out(batch_of_two_arms, tmp_path) -> Path:
    runs_root = tmp_path / "runs"
    save_graded(runs_root, runs_of(batch_of_two_arms, "v7.0.2"), FIRST_ARM_SECONDS, [51] * 5)
    save_timed_out(runs_root, runs_of(batch_of_two_arms, "none"))
    return runs_root


def test_marks():
    assert mark([1, 2, 3, 4, 5], [6, 7, 8, 9, 10]) == "clear"
    assert mark([1, 2, 3, 5, 7], [4, 6, 8, 9, 10]) == "not clear"
    assert mark([3, 3, 3, 3, 3], [3, 3, 3, 3, 3]) == "not clear"
    assert mark([1, 2, 3, 4], [6, 7, 8, 9, 10]) == ""
    assert mark_counts(0, 5, 5, 5) == "clear"
    assert mark_counts(1, 5, 5, 5) == "clear"
    assert mark_counts(2, 5, 5, 5) == "not clear"
    assert mark_counts(0, 0, 5, 5) == ""


def test_counts_need_five_runs_a_side_for_a_mark():
    assert mark_counts(0, 4, 5, 5) == "" and mark_counts(0, 5, 4, 4) == ""
    assert mark_counts(0, 2, 10, 10) == "" and mark_counts(0, 1, 20, 20) == ""
    assert mark_counts(0, 5, 10, 10) == "clear"


def test_five_a_side_counts_are_clear_only_at_the_extremes():
    # 0 of 5 against 4 or 5 of 5, and 1 of 5 against 5 of 5, either way round
    extremes = {(0, 4), (0, 5), (1, 5)}
    for before in range(6):
        for after in range(6):
            expected = "clear" if tuple(sorted((before, after))) in extremes else "not clear"
            assert mark_counts(before, 5, after, 5) == expected, (before, after)


def test_cells_after_the_first_arm_are_marked(batch_of_two_arms, runs_root_with_five_runs_each):
    # harness seconds 46/50/52/60/63 against 153/200/211/240/257; every run 51 of 51
    text = render_readout(batch_of_two_arms, runs_root_with_five_runs_each, PRICES_ID, PRICES)
    assert "| Time per run | 52 s (46–63) | 211 s (153–257) · clear |" in text
    assert "| Hidden checks passed | 51 (51–51) of 51 | 51 (51–51) of 51 · not clear |" in text
    assert "Cells with no mark" not in text


def test_only_the_compared_rows_are_marked(batch_of_two_arms, runs_root_with_five_runs_each):
    text = readout(batch_of_two_arms, runs_root_with_five_runs_each)
    assert "| Runs completed / planned | 5/5 | 5/5 |" in text
    assert "| Spend per run | $0.10 (0.10–0.10) | $0.10 (0.10–0.10) · not clear |" in text
    assert "| Output tokens | 4,000 (4,000–4,000) | 4,000 (4,000–4,000) · not clear |" in text
    assert "| Meter minus harness tokens | – | – |" in text


def test_three_runs_a_side_are_not_marked(batch, runs_root_with_records):
    text = render_readout(batch, runs_root_with_records, PRICES_ID, PRICES)
    assert "clear" not in text
    assert "Cells with no mark have fewer than five runs on one side" in text


def test_the_no_mark_line_follows_the_table_and_its_list_of_problems(
    batch_of_two_arms, runs_root_second_arm_all_timed_out
):
    text = readout(batch_of_two_arms, runs_root_second_arm_all_timed_out)
    folder = runs_of(batch_of_two_arms, "none")[4].folder(Path("."))
    assert (f"- `{folder}`: timed_out: the session was stopped at the time limit\n\n"
            "Cells with no mark have fewer than five runs on one side, too few to call a "
            "difference.\n") in text
    assert text.count("Cells with no mark") == 1


def test_each_arm_is_marked_against_the_arm_before(batch_of_three_arms, tmp_path):
    runs_root = tmp_path / "runs"
    for arm_name, spend in (("v7.0.2", 1.00), ("none", 2.00), ("v7.1.0", 2.00)):
        save_spend_and_seconds(runs_root, batch_of_three_arms, arm_name, [spend] * 5,
                               FIRST_ARM_SECONDS)
    text = readout(batch_of_three_arms, runs_root)
    assert ("| Spend per run | $1.00 (1.00–1.00) | $2.00 (2.00–2.00) · clear "
            "| $2.00 (2.00–2.00) · not clear |") in text


def test_a_later_arm_is_not_marked_against_the_first(batch_of_three_arms, runs_root_three_arms):
    # third arm's seconds 48/51/55/58/62 sit among the first arm's but all below the second's
    text = render_readout(batch_of_three_arms, runs_root_three_arms, PRICES_ID, PRICES)
    assert ("| Time per run | 52 s (46–63) | 211 s (153–257) · clear | 55 s (48–62) · clear |"
            in text)


def test_hidden_checks_are_marked_on_checks_passed(batch_of_three_arms, runs_root_three_arms):
    # third arm passed 45 to 49 of 51, against 51 of 51 for the second
    text = readout(batch_of_three_arms, runs_root_three_arms)
    assert ("| Hidden checks passed | 51 (51–51) of 51 | 51 (51–51) of 51 · not clear "
            "| 47 (45–49) of 51 · clear |") in text


def test_an_arm_with_no_completed_runs_gets_no_mark(batch_of_two_arms,
                                                    runs_root_second_arm_all_timed_out):
    text = render_readout(batch_of_two_arms, runs_root_second_arm_all_timed_out, PRICES_ID, PRICES)
    assert "| Time per run | 52 s (46–63) | – |" in text


def test_an_arm_beside_a_first_arm_with_no_completed_runs_gets_no_mark(batch_of_two_arms,
                                                                        tmp_path):
    runs_root = tmp_path / "runs"
    save_timed_out(runs_root, runs_of(batch_of_two_arms, "v7.0.2"))
    save_graded(runs_root, runs_of(batch_of_two_arms, "none"), SECOND_ARM_SECONDS, [51] * 5)
    text = readout(batch_of_two_arms, runs_root)
    assert "| Time per run | – | 211 s (153–257) |" in text
    assert "| Hidden checks passed | not graded | 51 (51–51) of 51 |" in text
    assert "Cells with no mark have fewer than five runs on one side" in text


def test_a_cell_with_fewer_than_five_values_gets_no_mark(batch_of_two_arms,
                                                         runs_root_with_five_runs_each):
    # five completed runs a side, but one of the second arm's is left out of its spend cell
    unpriced = runs_of(batch_of_two_arms, "none")[0].folder(runs_root_with_five_runs_each)
    write_log(unpriced / "meter.jsonl", priced_call(0.10, model="gpt-6-unpriced"))
    text = readout(batch_of_two_arms, runs_root_with_five_runs_each)
    assert "| Spend per run | $0.10 (0.10–0.10) | $0.10 (0.10–0.10), 4 of 5 runs |" in text
    assert "| Time per run | 52 s (46–63) | 211 s (153–257) · clear |" in text
    assert "Cells with no mark have fewer than five runs on one side" in text


def save_spend_and_seconds(runs_root: Path, batch: Batch, arm_name: str,
                           spends: Sequence[float], seconds: Sequence[float]) -> None:
    runs = zip(runs_of(batch, arm_name), spends, seconds, strict=True)
    for planned, spend, run_seconds in runs:
        save(runs_root, planned, spend=spend, harness_seconds=run_seconds)


def test_two_sides_one_cent_apart_are_clear(batch_of_two_arms, tmp_path):
    runs_root = tmp_path / "runs"
    save_spend_and_seconds(runs_root, batch_of_two_arms, "v7.0.2", [0.10] * 5, FIRST_ARM_SECONDS)
    save_spend_and_seconds(runs_root, batch_of_two_arms, "none", [0.11] * 5, FIRST_ARM_SECONDS)
    text = readout(batch_of_two_arms, runs_root)
    assert "| Spend per run | $0.10 (0.10–0.10) | $0.11 (0.11–0.11) · clear |" in text


def test_a_coverage_note_comes_before_the_mark(batch, tmp_path):
    six_runs = dataclasses.replace(batch, repeats=6)
    runs_root = tmp_path / "runs"
    save_graded(runs_root, runs_of(six_runs, "v7.0.2"), [*FIRST_ARM_SECONDS, 55], [51] * 6)
    second = runs_of(six_runs, "none")
    save_graded(runs_root, second, [*SECOND_ARM_SECONDS, 230], [51] * 6, spend=0.50)
    write_log(second[0].folder(runs_root) / "meter.jsonl",
              priced_call(0.50, model="gpt-6-unpriced"))
    text = readout(six_runs, runs_root)
    assert "| Spend per run | $0.10 (0.10–0.10) | $0.50 (0.50–0.50), 5 of 6 runs · clear |" in text
    assert "Cells with no mark" not in text


def test_summarize():
    assert summarize([0.07, 0.11, 0.08]) == (0.07, 0.08, 0.11)


def test_readout_puts_arms_side_by_side(batch, runs_root_with_records):
    # two arms, three completed runs each: spends 0.07/0.08/0.11 and 0.38/0.55/0.68;
    # output tokens 3900/4000/4900 and 15600/21900/27600; harness seconds 46/52/63 and
    # 153/211/257; the first arm graded 48, 51 and 51 of 51, the second not graded
    text = readout(batch, runs_root_with_records)
    assert "| Spend per run | $0.08 (0.07–0.11) | $0.55 (0.38–0.68) |" in text
    assert "| Runs completed / planned | 3/3 | 3/3 |" in text
    assert "| Output tokens | 4,000 (3,900–4,900) | 21,900 (15,600–27,600) |" in text
    assert "| Time per run | 52 s (46–63) | 211 s (153–257) |" in text
    assert "| Hidden checks passed | 51 (48–51) of 51 | not graded |" in text


def test_failed_runs_are_listed_not_dropped(batch, runs_root_with_one_timeout):
    text = readout(batch, runs_root_with_one_timeout)
    assert "| Runs completed / planned | 2/3 |" in text
    assert "timed_out" in text


def test_rows_come_in_order_with_one_column_per_arm(batch, runs_root_with_records):
    text = readout(batch, runs_root_with_records)
    rows = [line.split(" | ")[0].lstrip("| ") for line in text.splitlines()
            if line.startswith("| ") and not line.startswith("|  |")]
    assert rows == ["Runs completed / planned", "Spend per run", "Uncached input tokens",
                    "Cache-read tokens", "Cache-write tokens", "Output tokens", "Time per run",
                    "Hidden checks passed", "Meter minus harness tokens"]
    assert "|  | v7.0.2 | none |" in text
    assert "## execute-supplied-plan, codex 0.166.0 gpt-6.1-sol high" in text


def test_failed_run_listing_names_folder_status_and_detail(batch, runs_root_with_one_timeout):
    text = readout(batch, runs_root_with_one_timeout)
    folder = runs_of(batch, "v7.0.2")[2].folder(Path("."))
    assert f"- `{folder}`: timed_out: the session was stopped at the time limit" in text


def test_arm_with_no_runs_shows_dashes(batch, tmp_path):
    runs_root = tmp_path / "runs"
    for planned in runs_of(batch, "v7.0.2"):
        save(runs_root, planned, meter_minus_native_tokens=-1200)
    text = readout(batch, runs_root)
    assert "| Runs completed / planned | 3/3 | 0/3 |" in text
    assert "| Spend per run | $0.10 (0.10–0.10) | – |" in text
    assert "| Meter minus harness tokens | -1,200 (-1,200–-1,200) | – |" in text
    assert "| Hidden checks passed | not graded | not graded |" in text


def test_the_readout_names_its_price_table_under_its_title(batch, runs_root_with_records):
    text = readout(batch, runs_root_with_records)
    assert text.startswith("# readout-test\n\nPrice table: test-prices\n\n## ")


def test_spend_comes_from_the_meter_log_not_the_record(batch, tmp_path):
    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    save(runs_root, first[0], spend=0.07, spend_usd=0.50)
    save(runs_root, first[1], spend=0.11, spend_usd=0.50)
    text = readout(batch, runs_root)
    assert "| Spend per run | $0.09 (0.07–0.11) | – |" in text


def test_a_price_added_after_the_run_reprices_it(batch, tmp_path):
    # Written as a run that called an unpriced model was: spend unknown, saying why.
    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    calls = [priced_call(0.03), priced_call(0.002, model="gpt-6-astra")]
    for planned in first:
        save(runs_root, planned, calls=calls, spend_usd=None,
             detail="spend is unknown: no price for gpt-6-astra")
    text = readout(batch, runs_root)
    # 3,000 output tokens at $10 a million and 200 at $50 a million
    assert "| Spend per run | $0.04 (0.04–0.04) | – |" in text
    assert "spend is unknown" not in text
    assert "`readout-test/" not in text


def test_a_model_the_table_does_not_price_leaves_spend_unknown_and_is_listed(batch, tmp_path):
    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    save(runs_root, first[0], spend=0.07)
    save(runs_root, first[1], spend=0.11)
    save(runs_root, first[2], calls=[priced_call(0.03), priced_call(0.002, model="gpt-6-astra")],
         spend_usd=None, detail="spend is unknown: no price for gpt-6-astra")
    text = readout(batch, runs_root, {"gpt-6.1-sol": PRICES["gpt-6.1-sol"]})
    assert "| Spend per run | $0.09 (0.07–0.11), 2 of 3 runs | – |" in text
    assert "| Runs completed / planned | 3/3 | 0/3 |" in text
    folder = first[2].folder(Path("."))
    assert (f"- `{folder}`: spend is unknown: no price for gpt-6-astra in price table "
            "test-prices\n") in text


def test_totals_with_unknown_calls_are_left_out_of_the_token_cells(batch, tmp_path):
    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    lower_bound = {"uncached_input": 1, "cache_read": 1, "cache_write": 1, "output": 1}
    save(runs_root, first[0], meter_minus_native_tokens=-100)
    save(runs_root, first[1], meter_minus_native_tokens=-300)
    save(runs_root, first[2], calls=[priced_call(0.03), line(usage=None)],
         unknown_usage_calls=1, tokens=lower_bound, spend_usd=None,
         meter_minus_native_tokens=-9999, detail="spend is unknown: 1 call(s) had unknown usage")
    text = readout(batch, runs_root)
    assert "| Spend per run | $0.10 (0.10–0.10), 2 of 3 runs | – |" in text
    assert "| Output tokens | 4,000 (4,000–4,000), 2 of 3 runs | – |" in text
    assert "| Uncached input tokens | 100 (100–100), 2 of 3 runs | – |" in text
    assert "| Meter minus harness tokens | -200 (-300–-100), 2 of 3 runs | – |" in text
    # every completed run has a time, so that cell covers all three and says nothing more
    assert "| Time per run | 50 s (50–50) | – |" in text
    folder = first[2].folder(Path("."))
    assert f"- `{folder}`: spend is unknown: 1 call(s) had unknown usage\n" in text


def test_could_not_grade_is_left_out_of_the_cell_and_listed(batch, tmp_path):
    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    save_grade(save(runs_root, first[0]), "graded", 50, 51, "50 of 51 checks passed")
    save_grade(save(runs_root, first[1]), "could_not_grade", None, None,
               "the checks exited with code 2")
    save(runs_root, first[2])
    text = readout(batch, runs_root)
    assert "| Hidden checks passed | 50 (50–50) of 51, 1 of 3 runs | not graded |" in text
    folder = first[1].folder(Path("."))
    assert f"- `{folder}`: could not grade: the checks exited with code 2" in text


def test_first_try_checks_passed_renders_above_hidden_checks_including_could_not_grade(
    batch, tmp_path,
):
    from testbench.grade import FIRST_GRADE_FOLDER

    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    f0 = save(runs_root, first[0])
    save_grade(f0, "graded", 51, 51, "51 of 51 checks passed")
    (f0 / FIRST_GRADE_FOLDER).mkdir(parents=True)
    (f0 / FIRST_GRADE_FOLDER / "grade.json").write_text(
        json.dumps({"status": "could_not_grade", "passed": None, "total": None,
                    "score": None, "detail": "first archive invalid"})
    )
    text = readout(batch, runs_root)
    rows = [line.split(" | ")[0].lstrip("| ") for line in text.splitlines()
            if line.startswith("| ") and not line.startswith("|  |")]
    assert rows.index("First-hand-in check groups passed") == rows.index("Hidden checks passed") - 1
    assert "could not grade first hand-in: first archive invalid" in text


def test_readout_includes_used_a_sub_agent_on_scenarios_without_observe_toml(batch, tmp_path):
    runs_root = tmp_path / "runs"
    for planned in runs_of(batch, "v7.0.2"):
        folder = save(runs_root, planned)
        (folder / "harness.stdout").write_text(
            '{"type":"item.completed","item":{"type":"collab_tool_call","tool":"spawn_agent"}}\n'
        )
    text = readout(batch, runs_root)
    assert "| Used a sub-agent | 3/3 | – |" in text


def test_failed_runs_are_left_out_of_the_cells(batch, tmp_path):
    runs_root = tmp_path / "other-runs"
    first = runs_of(batch, "v7.0.2")
    save(runs_root, first[0], spend=0.07)
    save(runs_root, first[1], spend=0.09)
    save(runs_root, first[2], spend=5.0, status="harness_error", ended="harness_exit",
         detail="the harness exited with code 1")
    text = readout(batch, runs_root)
    # the cell covers both completed runs, so it does not count them
    assert "| Spend per run | $0.08 (0.07–0.09) | – |" in text
    assert "| Output tokens | 4,000 (4,000–4,000) | – |" in text
    assert "harness_error: the harness exited with code 1" in text


def test_completed_run_with_a_detail_is_listed(batch, tmp_path):
    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    save(runs_root, first[0], meter_minus_native_tokens=-100)
    save(runs_root, first[1], meter_minus_native_tokens=None,
         detail="the harness's own usage could not be read: bad rollout")
    save(runs_root, first[2], meter_minus_native_tokens=-300)
    text = readout(batch, runs_root)
    assert "| Meter minus harness tokens | -200 (-300–-100), 2 of 3 runs | – |" in text
    folder = first[1].folder(Path("."))
    assert f"- `{folder}`: the harness's own usage could not be read: bad rollout\n" in text
    assert text.count(f"`{folder}`") == 1


def test_a_run_with_several_problems_is_listed_once(batch, tmp_path):
    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    folder = save(runs_root, first[0], calls=[line(usage=None)], unknown_usage_calls=1,
                  spend_usd=None, detail="spend is unknown: 1 call(s) had unknown usage")
    save_grade(folder, "could_not_grade", None, None, "the checks exited with code 2")
    text = readout(batch, runs_root)
    listed = first[0].folder(Path("."))
    assert text.count(f"`{listed}`") == 1
    assert text.count("spend is unknown") == 1
    assert (f"- `{listed}`: spend is unknown: 1 call(s) had unknown usage; "
            "could not grade: the checks exited with code 2") in text


def test_a_record_detail_is_kept_beside_the_readouts_own_spend_note(batch, tmp_path):
    runs_root = tmp_path / "runs"
    first = runs_of(batch, "v7.0.2")
    save(runs_root, first[0], calls=[priced_call(0.01, model="gpt-6-astra")], spend_usd=None,
         detail="the transcript could not be written: x; spend is unknown: no price for "
                "gpt-6-astra; the harness's own usage could not be read: y")
    text = readout(batch, runs_root, {})
    listed = first[0].folder(Path("."))
    assert (f"- `{listed}`: the transcript could not be written: x; the harness's own usage "
            "could not be read: y; spend is unknown: no price for gpt-6-astra in price table "
            "test-prices\n") in text


def test_readout_excludes_zero_call_dead_sessions_from_negative_trigger_denominators(tmp_path):
    from conftest import text as cc_text
    from conftest import tool_use

    from testbench.batch import Pair, planned_runs
    from testbench.scenario import load_scenario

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
        folder = save(runs_root, p)
        (folder / "harness.stdout").write_text(
            tool_use("Skill", {"skill": "superpowers:brainstorming"}) + cc_text("What is it for?")
        )
        (folder / "workspace.diff").write_text("")
    dead = save(
        runs_root,
        planned[2],
        calls=[],
        model_calls=0,
        spend=0.0,
        status="timed_out",
        ended="time_limit",
        detail="the session was stopped at the time limit",
    )
    (dead / "harness.stdout").write_text("")
    (dead / "workspace.diff").write_text("")

    md = readout(batch, runs_root)
    assert "| Runs completed / planned | 2/3 |" in md
    assert "| Opened any skill | 2/2 |" in md
    assert "| Loaded the brainstorming skill | 2/2 |" in md
    assert "| Changed project files | 0/2 |" in md


def test_model_time_row_shown_only_when_concurrent_with_meter_fallback(batch, tmp_path):
    # Serial runs (peak_concurrent_calls <= 1) omit Model time per run.
    serial_root = tmp_path / "serial"
    for p in runs_of(batch, "v7.0.2"):
        save(serial_root, p, peak_concurrent_calls=1, model_seconds=12.0)
    assert "| Model time per run |" not in readout(batch, serial_root)

    # Concurrent runs show Model time per run right after Time per run, reading from meter.jsonl.
    conc_root = tmp_path / "conc"
    first = runs_of(batch, "v7.0.2")
    c0 = [{**priced_call(0.10), "t_start": 1.0, "t_end": 11.0}, {**priced_call(0.10), "t_start": 2.0, "t_end": 22.0}]
    save(conc_root, first[0], calls=c0, harness_seconds=25.0, peak_concurrent_calls=2, model_seconds=1.0)
    md = readout(batch, conc_root)
    rows = [line.split(" | ")[0].lstrip("| ") for line in md.splitlines()
            if line.startswith("| ") and not line.startswith("|  |")]
    assert rows.index("Model time per run") == rows.index("Time per run") + 1
    assert "| Model time per run | 30 s (30–30) | – |" in md

    # Non-completed run whose meter.jsonl is unreadable falls back to record.model_seconds.
    from testbench.readout import finished_runs
    timed_out = runs_of(batch, "none")[0]
    to_folder = save(conc_root, timed_out, status="timed_out", ended="time_limit",
                     peak_concurrent_calls=2, model_seconds=42.0, detail="timeout")
    (to_folder / "meter.jsonl").write_text("{bad json\n")
    [fin] = finished_runs([timed_out], conc_root, PRICES_ID, PRICES)
    assert fin.model_seconds == pytest.approx(42.0)

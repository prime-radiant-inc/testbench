import dataclasses
import shutil
from pathlib import Path

import pytest
from conftest import (
    FIRST_ARM_SECONDS,
    PRICES,
    PRICES_ID,
    V7_0_2,
    line,
    priced_call,
    runs_of,
    save,
    save_graded,
)

from testbench.batch import Arm, Batch
from testbench.noise import render_noise

SECOND_ARM_SECONDS = [48, 55, 61, 66, 70]
MEASURES = ["Spend per run", "Uncached input tokens", "Cache-read tokens", "Cache-write tokens",
            "Output tokens", "Time per run", "Hidden checks passed"]


def cached_call(cache_read: int) -> dict[str, object]:
    """A meter log line for one OpenAI call that read `cache_read` tokens from the cache."""
    usage = {"input_tokens": cache_read + 100, "output_tokens": 10,
             "input_tokens_details": {"cached_tokens": cache_read}}
    return line(usage=usage)


@pytest.fixture
def batch_same_commit_two_arms(batch) -> Batch:
    commit = V7_0_2.superpowers_commit
    return dataclasses.replace(batch, repeats=5, arms=(Arm("a", commit), Arm("b", commit)))


def save_both_arms(runs_root: Path, batch: Batch, passed: int, **fields: object) -> Path:
    save_graded(runs_root, runs_of(batch, "a"), FIRST_ARM_SECONDS, [passed] * 5, **fields)
    save_graded(runs_root, runs_of(batch, "b"), SECOND_ARM_SECONDS, [passed] * 5, **fields)
    return runs_root


@pytest.fixture
def runs_root_five_each(batch_same_commit_two_arms, tmp_path) -> Path:
    return save_both_arms(tmp_path / "runs", batch_same_commit_two_arms, 51)


@pytest.fixture
def runs_root_all_zero_checks(batch_same_commit_two_arms, tmp_path) -> Path:
    return save_both_arms(tmp_path / "runs", batch_same_commit_two_arms, 0)


@pytest.fixture
def runs_root_one_unknown_usage(batch_same_commit_two_arms, runs_root_five_each) -> Path:
    unknown = runs_of(batch_same_commit_two_arms, "b")[2].folder(runs_root_five_each)
    shutil.rmtree(unknown)
    save(runs_root_five_each, runs_of(batch_same_commit_two_arms, "b")[2],
         calls=[priced_call(0.10), line(usage=None)], unknown_usage_calls=1, spend_usd=None,
         detail="spend is unknown: 1 call(s) had unknown usage")
    return runs_root_five_each


@pytest.fixture
def runs_root_seven_first_calls_cached(batch_same_commit_two_arms, tmp_path) -> Path:
    # Every run's first call read 0 tokens from the cache, then 9,000; seven runs instead
    # read 14,000, 14,100 and so on to 14,600 on their first call.
    runs_root = tmp_path / "runs"
    planned = runs_of(batch_same_commit_two_arms, "a") + runs_of(batch_same_commit_two_arms, "b")
    for number, run in enumerate(planned):
        first = cached_call(14000 + 100 * number if number < 7 else 0)
        save(runs_root, run, calls=[first, cached_call(9000)])
    return runs_root


def test_pooled_spread_and_each_arms_median(batch_same_commit_two_arms, runs_root_five_each):
    # arm a seconds 46/50/52/60/63, arm b seconds 48/55/61/66/70; every run 51 of 51
    text = render_noise(batch_same_commit_two_arms, runs_root_five_each, PRICES_ID, PRICES)
    assert "| Time per run | 10 | 46 s | 58 s | 70 s | 1.5× | 52 s | 61 s | not clear |" in text
    assert "| Hidden checks passed | 10 | 51 | 51 | 51 | 1.0× | 51 | 51 | not clear |" in text


def test_the_report_names_its_price_table_and_heads_each_table(batch_same_commit_two_arms,
                                                               runs_root_five_each):
    text = render_noise(batch_same_commit_two_arms, runs_root_five_each, PRICES_ID, PRICES)
    assert text.count("Price table: test-prices\n") == 1
    assert "## execute-supplied-plan, codex 0.166.0 gpt-6.1-sol high" in text
    assert ("|  | Runs | Low | Median | High | High ÷ low | a median | b median | Mark |"
            in text)
    rows = [row.split(" | ")[0].lstrip("| ") for row in text.splitlines()
            if row.startswith("| ") and not row.startswith("|  |")]
    assert rows == MEASURES
    assert "| Spend per run | 10 | $0.10 | $0.10 | $0.10 | 1.0× | $0.10 | $0.10 | not clear |" in text
    assert ("| Output tokens | 10 | 4,000 | 4,000 | 4,000 | 1.0× | 4,000 | 4,000 | not clear |"
            in text)


def test_identical_values_and_a_zero_low(batch_same_commit_two_arms, runs_root_all_zero_checks):
    # every run graded 0 of 51
    text = render_noise(batch_same_commit_two_arms, runs_root_all_zero_checks, PRICES_ID, PRICES)
    assert "| Hidden checks passed | 10 | 0 | 0 | 0 | – | 0 | 0 | not clear |" in text


def test_rows_cover_only_runs_that_have_the_value(batch_same_commit_two_arms,
                                                   runs_root_one_unknown_usage):
    # one of the ten runs has a call with unknown usage
    text = render_noise(batch_same_commit_two_arms, runs_root_one_unknown_usage, PRICES_ID,
                        PRICES)
    assert "| Spend per run | 9 |" in text
    assert "| Time per run | 10 |" in text


def test_a_mark_is_left_out_when_an_arm_has_fewer_than_five_values(
    batch_same_commit_two_arms, runs_root_one_unknown_usage
):
    text = render_noise(batch_same_commit_two_arms, runs_root_one_unknown_usage, PRICES_ID,
                        PRICES)
    assert "| Spend per run | 9 | $0.10 | $0.10 | $0.10 | 1.0× | $0.10 | $0.10 | – |" in text


def test_runs_with_no_record_are_not_counted(batch_same_commit_two_arms, runs_root_five_each):
    shutil.rmtree(runs_of(batch_same_commit_two_arms, "a")[3].folder(runs_root_five_each))
    text = render_noise(batch_same_commit_two_arms, runs_root_five_each, PRICES_ID, PRICES)
    for measure in MEASURES:
        assert f"| {measure} | 9 |" in text


def test_cache_line_counts_first_calls(batch_same_commit_two_arms,
                                       runs_root_seven_first_calls_cached):
    text = render_noise(batch_same_commit_two_arms, runs_root_seven_first_calls_cached, PRICES_ID,
                        PRICES)
    assert ("First call read from the provider's cache in 7 of 10 runs (median 14,300 tokens "
            "among those that did)." in text)


def test_the_cache_line_gives_no_median_when_no_first_call_read_the_cache(
    batch_same_commit_two_arms, runs_root_five_each
):
    text = render_noise(batch_same_commit_two_arms, runs_root_five_each, PRICES_ID, PRICES)
    assert "First call read from the provider's cache in 0 of 10 runs.\n" in text


def test_the_cache_line_counts_completed_runs_only(batch_same_commit_two_arms, tmp_path):
    runs_root = tmp_path / "runs"
    planned = runs_of(batch_same_commit_two_arms, "a") + runs_of(batch_same_commit_two_arms, "b")
    for run in planned[:8]:
        save(runs_root, run, calls=[cached_call(14802)])
    for run in planned[8:]:
        save(runs_root, run, calls=[cached_call(14802)], status="timed_out", ended="time_limit",
             detail="the session was stopped at the time limit")
    text = render_noise(batch_same_commit_two_arms, runs_root, PRICES_ID, PRICES)
    assert ("First call read from the provider's cache in 8 of 8 runs (median 14,802 tokens "
            "among those that did)." in text)
    assert "| Time per run | 8 |" in text


def test_each_table_says_how_many_planned_runs_completed(batch_same_commit_two_arms, tmp_path):
    runs_root = tmp_path / "runs"
    planned = runs_of(batch_same_commit_two_arms, "a") + runs_of(batch_same_commit_two_arms, "b")
    for run in planned[:8]:
        save(runs_root, run)
    save(runs_root, planned[8], status="timed_out", ended="time_limit",
         detail="the session was stopped at the time limit")
    text = render_noise(batch_same_commit_two_arms, runs_root, PRICES_ID, PRICES)
    assert ("\n\n8 of 10 planned runs completed; the readout lists the others.\n\n"
            "First call read from the provider's cache" in text)


def test_a_table_whose_planned_runs_all_completed_says_so(batch_same_commit_two_arms,
                                                          runs_root_five_each):
    text = render_noise(batch_same_commit_two_arms, runs_root_five_each, PRICES_ID, PRICES)
    assert "\n\nAll 10 planned runs completed.\n\nFirst call read from" in text


def test_ranges_that_do_not_overlap_are_marked_clear(batch_same_commit_two_arms, tmp_path):
    runs_root = tmp_path / "runs"
    save_graded(runs_root, runs_of(batch_same_commit_two_arms, "a"), FIRST_ARM_SECONDS, [51] * 5)
    save_graded(runs_root, runs_of(batch_same_commit_two_arms, "b"), [71, 75, 80, 85, 90],
                [51] * 5)
    text = render_noise(batch_same_commit_two_arms, runs_root, PRICES_ID, PRICES)
    assert "| Time per run | 10 | 46 s | 67 s | 90 s | 2.0× | 52 s | 80 s | clear |" in text


@pytest.mark.parametrize(("low", "ratio"), [(0.1049, "2.5×"), (0.004, "–")],
                         ids=["shown-low-differs", "shown-low-is-zero"])
def test_high_over_low_uses_the_low_and_high_as_shown(batch_same_commit_two_arms, tmp_path, low,
                                                     ratio):
    # One run costs `low` and the other nine $0.2549, which shows as $0.25.
    runs_root = tmp_path / "runs"
    planned = runs_of(batch_same_commit_two_arms, "a") + runs_of(batch_same_commit_two_arms, "b")
    for number, run in enumerate(planned):
        save(runs_root, run, spend=low if number == 0 else 0.2549)
    text = render_noise(batch_same_commit_two_arms, runs_root, PRICES_ID, PRICES)
    shown_low = f"${low:.2f}"
    assert f"| Spend per run | 10 | {shown_low} | $0.25 | $0.25 | {ratio} |" in text


def test_arms_that_differ_are_refused(batch, runs_root_with_records):
    with pytest.raises(ValueError, match="v7.0.2.*none|none.*v7.0.2"):
        render_noise(batch, runs_root_with_records, PRICES_ID, PRICES)

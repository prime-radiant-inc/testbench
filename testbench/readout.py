"""The readout: a batch's arms side by side, one Markdown table per scenario and pair.

Each cell is `median (low–high)` over the completed runs that have that value, followed by
`, N of M runs` when only N of the arm's M completed runs have it. Runs that did
not complete, and completed runs whose spend is unknown, whose checks could not grade them or
whose record notes a problem, are listed under the table, once each, rather than dropped.

Each cell of an arm after the first, on the rows that compare arms, is marked against the
cell of the arm before it in the batch file, on the runs' own values: `clear` when a rank test
(Mann-Whitney) finds a split this lopsided would come up less than one time in twenty were
there no difference, `not clear` otherwise, and no mark when a side has fewer than five values.

Spend is worked out here, from each run's meter log and the price table given, rather than
taken from the run's record: a price added after a run makes its spend known.
"""

import json
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Literal

from testbench.batch import Batch, PlannedRun, planned_runs
from testbench.grade import GRADE_FOLDER, Grade, read_first_grade
from testbench.harness import get_harness
from testbench.meter import (
    METER_LOG,
    UNKNOWN_SPEND,
    read_meter_log,
    total_spend,
    unknown_spend_detail,
)
from testbench.observe import observe, ordered_observation_names
from testbench.providers import has_non_default_provider, pair_column_label
from testbench.record import RunRecord, read_record
from testbench.scenario import Scenario
from testbench.stats import fisher_p, rank_p
from testbench.usage import Price
from testbench.user import facts_given, has_user_log, read_user_log, replies_said

NO_VALUE = "–"
CLEAR = "clear"
MARK_RUNS = 5  # the fewest values a side needs before a difference is called
CLEAR_BELOW = 0.05  # the chance under no difference below which a difference is called clear
# Says "five" in words: it changes with MARK_RUNS.
NO_MARK_NOTE = (
    "Cells with no mark have fewer than five runs on one side, too few to call a difference."
)
WHOLE = ",.0f"  # the format of a whole number, such as a token count
CENTS = ".2f"
TOKEN_ROWS = (
    ("Uncached input tokens", "uncached_input"),
    ("Cache-read tokens", "cache_read"),
    ("Cache-write tokens", "cache_write"),
    ("Output tokens", "output"),
)


@dataclass(frozen=True)
class FinishedRun:
    folder: Path
    record: RunRecord
    grade: Grade | None
    spend_usd: float | None
    unknown_spend: str  # why spend_usd is None; "" otherwise
    first_grade: Grade | None = None
    model_seconds: float | None = None


def summarize(values: Sequence[float]) -> tuple[float, float, float]:
    """Low, median and high."""
    return min(values), statistics.median(values), max(values)


def mark(before: Sequence[float], after: Sequence[float]) -> str:
    """`clear` when the rank test finds the two sides differ, `not clear` when it does not, and
    "" when either side has fewer than MARK_RUNS values."""
    if len(before) < MARK_RUNS or len(after) < MARK_RUNS:
        return ""
    return CLEAR if rank_p(before, after) < CLEAR_BELOW else "not clear"


def mark_counts(yes_before: int, n_before: int, yes_after: int, n_after: int) -> str:
    """`clear` when Fisher's exact test finds the two yes-or-no counts differ, `not clear` when
    it does not, and "" when either side has fewer than MARK_RUNS observations."""
    if n_before < MARK_RUNS or n_after < MARK_RUNS:
        return ""
    p = fisher_p(yes_before, n_before, yes_after, n_after)
    return CLEAR if p < CLEAR_BELOW else "not clear"


def _read_grade(folder: Path) -> Grade | None:
    path = folder / GRADE_FOLDER / "grade.json"
    if not path.is_file():
        return None
    return Grade(**json.loads(path.read_text()))


def _coverage(covered: int, completed: int) -> str:
    """`, N of M runs` for a cell that covers fewer than all M runs it is over, else nothing."""
    return f", {covered} of {completed} runs" if covered < completed else ""


@dataclass(frozen=True)
class Measure:
    """A row that compares arms: its label, a run's value (None when the run has none), and
    the format a value is shown in."""

    label: str
    value: Callable[[FinishedRun], float | int | None]
    format_spec: str
    unit: str = ""
    currency: str = ""

    def values(self, runs: Sequence[FinishedRun]) -> list[float]:
        """The values of the runs that have one."""
        return [float(v) for run in runs if (v := self.value(run)) is not None]

    def text(self, value: float) -> str:
        return f"{self.currency}{value:{self.format_spec}}{self.unit}"

    def shown(self, value: float) -> float:
        """The value rounded as it is shown."""
        return float(format(value, self.format_spec).replace(",", ""))


def checks_count(run: FinishedRun) -> tuple[int, int] | None:
    """Checks passed and their total, for a run whose grade counts them."""
    grade = run.grade
    if grade is None or grade.passed is None or grade.total is None:
        return None
    return grade.passed, grade.total


def first_checks_count(run: FinishedRun) -> tuple[int, int] | None:
    """First-hand-in check groups passed and their total, when first-hand-in grade counts them."""
    grade = run.first_grade
    if grade is None or grade.passed is None or grade.total is None:
        return None
    return grade.passed, grade.total


# A run with calls of unknown usage has totals that are only lower bounds, so its token counts
# are left out, as its unknown spend is; it is listed under the readout's table.
def _unless_usage_unknown(
    values: Callable[[RunRecord], int | None],
) -> Callable[[FinishedRun], int | None]:
    return lambda run: None if run.record.unknown_usage_calls else values(run.record)


def token_count(token_class: str) -> Callable[[FinishedRun], int | None]:
    return _unless_usage_unknown(lambda r: r.tokens[token_class] if r.tokens is not None else None)


SPEND = Measure("Spend per run", lambda r: r.spend_usd, CENTS, currency="$")
# By token class.
TOKENS = {
    token_class: Measure(label, token_count(token_class), WHOLE)
    for label, token_class in TOKEN_ROWS
}
TIME = Measure("Time per run", lambda r: r.record.harness_seconds, WHOLE, unit=" s")
MODEL_TIME = Measure(
    "Model time per run",
    lambda r: r.model_seconds if r.model_seconds is not None else r.record.model_seconds,
    WHOLE,
    unit=" s",
)
FIRST_CHECKS_PASSED = Measure(
    "First-hand-in check groups passed",
    lambda r: count[0] if (count := first_checks_count(r)) else None,
    WHOLE,
)
CHECKS_PASSED = Measure(
    "Hidden checks passed", lambda r: count[0] if (count := checks_count(r)) else None, WHOLE
)
# The rows that compare arms, in the readout's order.
MEASURES = (SPEND, *TOKENS.values(), TIME, CHECKS_PASSED)


def _user_replies(run: FinishedRun) -> int | None:
    """The replies the user gave, for a run with a user log."""
    return len(replies_said(read_user_log(run.folder))) if has_user_log(run.folder) else None


def _user_facts(run: FinishedRun) -> int | None:
    """How many of its sheet's facts the user said, for a run with a user log."""
    return len(facts_given(read_user_log(run.folder))) if has_user_log(run.folder) else None


def _user_spend(run: FinishedRun) -> float | None:
    """What the user's model calls cost, for a run with a user log."""
    if not has_user_log(run.folder):
        return None
    return sum((line["spend_usd"] for line in read_user_log(run.folder)), 0.0)


USER_REPLIES = Measure("Replies from the user", _user_replies, WHOLE)
USER_FACTS = Measure("Facts the user gave", _user_facts, WHOLE)
USER_SPEND = Measure("The user's spend per run", _user_spend, CENTS, currency="$")
PEAK_CONCURRENT = Measure("Peak concurrent calls", lambda r: r.record.peak_concurrent_calls, WHOLE)


def _cell(values: Sequence[float], measure: Measure, completed: int) -> tuple[str, list[float]]:
    """The cell's text, and the values it summarizes, for its mark."""
    if not values:
        return NO_VALUE, []
    low, median, high = summarize(values)
    summary = f"{measure.text(median)} ({low:{measure.format_spec}}–{high:{measure.format_spec}})"
    return summary + _coverage(len(values), completed), list(values)


def _checks_cell(runs: Sequence[FinishedRun], measure: Measure = CHECKS_PASSED) -> tuple[str, list[float]]:
    """Checks passed over the graded runs, with the total, and the numbers passed the cell
    summarizes; totals differ when the checks differ or when a check that could not be run is
    left out of a run's total."""
    counter = first_checks_count if measure is FIRST_CHECKS_PASSED else checks_count
    counts = [count for run in runs if (count := counter(run)) is not None]
    if not counts:
        return "not graded", []
    totals = sorted({total for _, total in counts})
    total = str(totals[0]) if len(totals) == 1 else f"{totals[0]}–{totals[-1]}"
    cell, passed = _cell([float(passed) for passed, _ in counts], measure, len(counts))
    return f"{cell} of {total}{_coverage(len(counts), len(runs))}", passed


# A row's label, its cell for each arm, and the values each cell summarizes when the row
# compares arms (None when it does not).
Row = tuple[str, list[str], list[list[float]] | None]


def completed(runs: Sequence[FinishedRun]) -> list[FinishedRun]:
    return [run for run in runs if run.record.status == "completed"]


def measure_cells(
    measure: Measure, runs_by_arm: Sequence[Sequence[FinishedRun]]
) -> tuple[list[str], list[list[float]]]:
    """One cell per arm, over its runs given that have a value, and those values."""
    if measure in (CHECKS_PASSED, FIRST_CHECKS_PASSED):
        arm_cells = [_checks_cell(runs, measure) for runs in runs_by_arm]
    else:
        arm_cells = [_cell(measure.values(runs), measure, len(runs)) for runs in runs_by_arm]
    return [text for text, _ in arm_cells], [values for _, values in arm_cells]


def _rows(arm_runs: Sequence[list[FinishedRun]], planned: int) -> list[Row]:
    completed_by_arm = [completed(runs) for runs in arm_runs]
    show_first = any(run.first_grade is not None for runs in completed_by_arm for run in runs)
    show_conc = any((run.record.peak_concurrent_calls or 0) > 1 for runs in completed_by_arm for run in runs)
    measures: list[Measure] = [SPEND, *TOKENS.values(), TIME]
    if show_conc:
        measures.extend((MODEL_TIME, PEAK_CONCURRENT))
    if show_first:
        measures.append(FIRST_CHECKS_PASSED)
    measures.append(CHECKS_PASSED)
    meter_minus_harness = Measure(
        "Meter minus harness tokens",
        _unless_usage_unknown(lambda r: r.meter_minus_native_tokens), WHOLE,
    )
    return [
        ("Runs completed / planned", [f"{len(runs)}/{planned}" for runs in completed_by_arm],
         None),
        *((measure.label, *measure_cells(measure, completed_by_arm)) for measure in measures),
        (meter_minus_harness.label, measure_cells(meter_minus_harness, completed_by_arm)[0], None),
    ]


def arm_marks(values_by_arm: Sequence[Sequence[float]]) -> list[str]:
    """The mark of each arm after the first, against the arm before it."""
    return [mark(before, after) for before, after in pairwise(values_by_arm)]


def _marked(
    cells: Sequence[str], values_by_arm: Sequence[Sequence[float]]
) -> tuple[list[str], bool]:
    """The row's cells with each later arm's marked against the arm's before it, and whether
    any later arm's went unmarked for too few values."""
    marks = arm_marks(values_by_arm)
    later = [f"{cell} · {m}" if m else cell for cell, m in zip(cells[1:], marks, strict=True)]
    return [cells[0], *later], "" in marks


def _problems(runs: Sequence[FinishedRun], runs_root: Path) -> list[str]:
    """One line for each run that did not complete, whose spend or grade is missing, or whose
    record notes a problem, such as harness usage that could not be read."""
    lines = []
    for run in runs:
        folder = run.folder.relative_to(runs_root)
        record = run.record
        if record.status != "completed":
            lines.append(f"- `{folder}`: {record.status}: {record.detail}")
            continue
        # The readout's own note on spend replaces the one the record kept from when the run
        # ended, which a price added since may have made untrue.
        notes = [
            note for note in record.detail.split("; ") if note and not note.startswith(UNKNOWN_SPEND)
        ]
        if run.unknown_spend:
            notes.append(run.unknown_spend)
        if run.first_grade is not None and run.first_grade.status == "could_not_grade":
            notes.append(f"could not grade first hand-in: {run.first_grade.detail}")
        if run.grade is not None and run.grade.status == "could_not_grade":
            notes.append(f"could not grade: {run.grade.detail}")
        if notes:
            lines.append(f"- `{folder}`: " + "; ".join(notes))
    return lines


def _priced(
    folder: Path, prices_id: str, prices: Mapping[str, Price]
) -> tuple[float | None, str, float]:
    """A run's spend and model seconds from its meter log, plus unknown-spend detail if any."""
    totals = read_meter_log(folder / METER_LOG)
    spend, missing = total_spend(totals, prices)
    return (
        spend,
        unknown_spend_detail(missing, totals.unknown_usage_calls, prices_id),
        totals.model_seconds,
    )


def finished_runs(
    planned: Sequence[PlannedRun], runs_root: Path, prices_id: str, prices: Mapping[str, Price]
) -> list[FinishedRun]:
    """The planned runs that have a record, each with its spend worked out.

    A run that did not complete may have a meter log that cannot be read, which is why it did
    not; its spend is unknown. A completed run's meter log that cannot be read raises."""
    runs = []
    for run in planned:
        folder = run.folder(runs_root)
        record = read_record(folder)
        if record is None:
            continue
        model_seconds: float | None
        try:
            spend, unknown, model_seconds = _priced(folder, prices_id, prices)
        except Exception as error:
            if record.status == "completed":
                raise
            spend, unknown, model_seconds = (
                None,
                f"{UNKNOWN_SPEND}the meter log could not be read: {error}",
                record.model_seconds,
            )
        runs.append(
            FinishedRun(
                folder,
                record,
                _read_grade(folder),
                spend,
                unknown,
                read_first_grade(folder),
                model_seconds,
            )
        )
    return runs


def render_report(
    batch: Batch,
    runs_root: Path,
    prices_id: str,
    prices: Mapping[str, Price],
    section: Callable[[Batch, list[list[FinishedRun]], Path], list[str]],
) -> str:
    """A report on the batch: its title, the id of the price table its spend was worked out
    with, and for each scenario and pair a heading over what `section` makes of the batch,
    each arm's runs of that scenario and pair that have a record, and the runs root."""
    lines = [f"# {batch.name}", "", f"Price table: {prices_id}", ""]
    plan = planned_runs(batch)
    for scenario in batch.scenarios:
        for pair in batch.pairs:
            arm_runs = [
                finished_runs(
                    [p for p in plan if (p.scenario, p.pair, p.arm) == (scenario, pair, arm)],
                    runs_root, prices_id, prices,
                )
                for arm in batch.arms
            ]
            heading = f"{pair.harness} {pair.cli_version} {pair.model} {pair.effort}"
            lines += [f"## {scenario.name}, {heading}", "", *section(batch, arm_runs, runs_root)]
    return "\n".join(lines)


def _observation_rows(
    scenario: Scenario, col_runs: Sequence[Sequence[FinishedRun]]
) -> list[tuple[str, list[str], list[str]]]:
    """Yes/no observation rows across `col_runs`."""
    seen_per_col: list[list[dict[str, bool]]] = [
        [
            {
                o.name: o.value
                for o in observe(
                    run.folder, scenario, get_harness(run.record.harness).events(run.folder)
                )
            }
            for run in runs
            if run.record.status in ("completed", "timed_out")
        ]
        for runs in col_runs
    ]
    names = ordered_observation_names(s for col in seen_per_col for s in col)
    rows: list[tuple[str, list[str], list[str]]] = []
    for name in names:
        counts = [
            (sum(s.get(name, False) for s in col), sum(name in s for s in col))
            for col in seen_per_col
        ]
        if not any(of for _, of in counts):
            continue
        cells = [f"{yes}/{of}" if of else NO_VALUE for yes, of in counts]
        marks = [mark_counts(*before, *after) for before, after in pairwise(counts)]
        rows.append((name, cells, marks))
    return rows


def _section_with_headers(
    col_headers: Sequence[str],
    col_runs: list[list[FinishedRun]],
    repeats: int,
    runs_root: Path,
    obs_rows: Sequence[tuple[str, list[str], list[str]]] = (),
) -> list[str]:
    lines = [
        "|  | " + " | ".join(col_headers) + " |",
        "|---" * (len(col_headers) + 1) + "|",
    ]
    any_unmarked = False
    base_rows = _rows(col_runs, repeats)
    lines.append(f"| {base_rows[0][0]} | " + " | ".join(base_rows[0][1]) + " |")
    for label, cells, marks in obs_rows:
        later = [f"{c} · {m}" if m else c for c, m in zip(cells[1:], marks, strict=True)]
        lines.append(f"| {label} | " + " | ".join([cells[0], *later]) + " |")
        any_unmarked = any_unmarked or ("" in marks)
    for label, cells, values_by_col in base_rows[1:]:
        if values_by_col is not None:
            cells, unmarked = _marked(cells, values_by_col)
            any_unmarked = any_unmarked or unmarked
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    problems = [line for runs in col_runs for line in _problems(runs, runs_root)]
    if problems:
        lines += ["", "Runs that failed, are left out of some cells above, or note a problem:",
                  "", *problems]
    if any_unmarked:
        lines += ["", NO_MARK_NOTE]
    return [*lines, ""]


def render_readout(
    batch: Batch,
    runs_root: Path,
    prices_id: str,
    prices: Mapping[str, Price],
    *,
    compare: Literal["arms", "pairs"] | None = None,
) -> str:
    """The batch's readout, comparing arms or pairs side-by-side (`compare or batch.compare`)."""
    axis = compare or batch.compare
    lines = [f"# {batch.name}", "", f"Price table: {prices_id}", ""]
    plan = planned_runs(batch)
    for scenario in batch.scenarios:
        if axis == "pairs":
            col_headers = [pair_column_label(p) for p in batch.pairs]
            for arm in batch.arms:
                col_runs = [
                    finished_runs(
                        [p for p in plan if (p.scenario, p.arm, p.pair) == (scenario, arm, pair)],
                        runs_root,
                        prices_id,
                        prices,
                    )
                    for pair in batch.pairs
                ]
                obs = _observation_rows(scenario, col_runs)
                lines += [
                    f"## {scenario.name}, {arm.name}",
                    "",
                    *_section_with_headers(col_headers, col_runs, batch.repeats, runs_root, obs),
                ]
        else:
            col_headers = [arm.name for arm in batch.arms]
            for pair in batch.pairs:
                col_runs = [
                    finished_runs(
                        [p for p in plan if (p.scenario, p.pair, p.arm) == (scenario, pair, arm)],
                        runs_root,
                        prices_id,
                        prices,
                    )
                    for arm in batch.arms
                ]
                obs = _observation_rows(scenario, col_runs)
                prov = (
                    f" [{pair.effective_provider}]"
                    if has_non_default_provider(pair)
                    else ""
                )
                heading = f"{pair.harness} {pair.cli_version} {pair.model} {pair.effort}{prov}"
                lines += [
                    f"## {scenario.name}, {heading}",
                    "",
                    *_section_with_headers(col_headers, col_runs, batch.repeats, runs_root, obs),
                ]
    return "\n".join(lines)

"""The noise report: how far runs of one thing drift apart, from a batch whose arms all hold it.

Each row pools the completed runs of every arm that have the row's value and gives their
low, median and high, the high divided by the low, each arm's own median, and the mark the
readout would give the second arm against the first. Since the arms hold the same thing, a
`clear` here is a false alarm, which the rank test gives about one time in twenty, and a little
more often when many values tie. `High ÷ low` shows how far identical runs spread; it pools both
arms, and one arm's own range is narrower.
"""

import statistics
from collections.abc import Mapping, Sequence
from pathlib import Path

from testbench.batch import Batch
from testbench.meter import METER_LOG, first_call_cache_read
from testbench.readout import (
    MEASURES,
    NO_VALUE,
    WHOLE,
    FinishedRun,
    Measure,
    completed,
    mark,
    render_report,
    summarize,
)
from testbench.usage import Price


class ArmsDiffer(ValueError):
    """The batch's arms do not all hold the same thing, so its runs do not measure noise."""


def _check_same_commit(batch: Batch) -> None:
    """Refuse a batch whose arms do not all hold the same Superpowers/opening treatment."""
    treatments = {
        (
            arm.superpowers_commit,
            arm.superpowers_worktree,
            arm.opening_prepend or None,
            arm.opening_append or None,
            arm.opening_override,
        )
        for arm in batch.arms
    }
    if len(treatments) > 1:
        arms = ", ".join(
            f"{arm.name} ({arm.superpowers_commit or (f'worktree:{arm.superpowers_worktree}' if arm.superpowers_worktree else 'none')})"
            for arm in batch.arms
        )
        raise ArmsDiffer(
            f"the noise report needs every arm to hold the same Superpowers commit, but the "
            f"arms hold: {arms}"
        )


def _row(measure: Measure, completed_by_arm: Sequence[Sequence[FinishedRun]]) -> str:
    by_arm = [measure.values(runs) for runs in completed_by_arm]
    pooled = [value for values in by_arm for value in values]
    medians = [measure.text(statistics.median(values)) if values else NO_VALUE
               for values in by_arm]
    spread = [NO_VALUE] * 4
    if pooled:
        low, median, high = summarize(pooled)
        # Worked out from the low and high as shown, so it can be checked against the row.
        shown_low, shown_high = measure.shown(low), measure.shown(high)
        ratio = f"{shown_high / shown_low:.1f}×" if shown_low else NO_VALUE
        spread = [measure.text(low), measure.text(median), measure.text(high), ratio]
    arm_mark = mark(by_arm[0], by_arm[1]) if len(by_arm) > 1 else ""
    cells = [measure.label, str(len(pooled)), *spread, *medians, arm_mark or NO_VALUE]
    return "| " + " | ".join(cells) + " |"


def _cache_line(runs: Sequence[FinishedRun]) -> str:
    reads = [first_call_cache_read(run.folder / METER_LOG) for run in runs]
    known = [read for read in reads if read is not None]
    cached = [read for read in known if read > 0]
    line = f"First call read from the provider's cache in {len(cached)} of {len(known)} runs"
    if not cached:
        return line + "."
    return f"{line} (median {statistics.median(cached):{WHOLE}} tokens among those that did)."


def _completion_line(completed_runs: int, planned: int) -> str:
    if completed_runs < planned:
        return f"{completed_runs} of {planned} planned runs completed; the readout lists the others."
    return f"All {planned} planned runs completed."


def _section(batch: Batch, arm_runs: list[list[FinishedRun]], runs_root: Path) -> list[str]:
    completed_by_arm = [completed(runs) for runs in arm_runs]
    return [
        "|  | Runs | Low | Median | High | High ÷ low | "
        + " | ".join(f"{arm.name} median" for arm in batch.arms)
        + " | Mark |",
        "|---" * (len(batch.arms) + 7) + "|",
        *(_row(measure, completed_by_arm) for measure in MEASURES),
        "",
        _completion_line(sum(map(len, completed_by_arm)), batch.repeats * len(batch.arms)),
        "",
        _cache_line([run for runs in completed_by_arm for run in runs]),
        "",
    ]


def render_noise(
    batch: Batch, runs_root: Path, prices_id: str, prices: Mapping[str, Price]
) -> str:
    """The spread of each measure over the batch's completed runs, every arm pooled, with
    each completed run's spend priced at `prices`, the price table whose id is `prices_id`."""
    _check_same_commit(batch)
    return render_report(batch, runs_root, prices_id, prices, _section)

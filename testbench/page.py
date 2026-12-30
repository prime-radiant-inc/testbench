"""The page: one HTML file that stands alone, showing a batch's attempts side by side, each a
first turn or, in a scenario with a user, a whole conversation, and a CSV of every attempt.

Top to bottom, the page names the batch and its arms; names the scenario to open first, the
one with the most cells marked `clear`, and why; gives an overview with a small table for each
scenario and pair; and shows every attempt of each scenario, one column per arm. Figures and
marks are the readout's, but every figure other than "Runs completed" counts the runs whose
session ran, to its end or to the time limit, since a session that never stops for the user is
the one whose behaviour and cost matter most.
"""

import csv
import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import escape
from itertools import groupby, pairwise
from pathlib import Path
from typing import Any, Literal

from testbench.batch import Batch, Pair, PlannedRun, planned_runs
from testbench.grade import PREVIEW_FILE
from testbench.harness import Event, get_harness
from testbench.harness.common import HARNESS_STDOUT
from testbench.observe import WORKSPACE_DIFF, changed_paths, observe, ordered_observation_names
from testbench.providers import has_non_default_provider, pair_column_label
from testbench.readout import (
    CHECKS_PASSED,
    CLEAR,
    FIRST_CHECKS_PASSED,
    MODEL_TIME,
    NO_VALUE,
    PEAK_CONCURRENT,
    SPEND,
    TIME,
    TOKENS,
    USER_FACTS,
    USER_REPLIES,
    USER_SPEND,
    FinishedRun,
    Measure,
    arm_marks,
    checks_count,
    completed,
    finished_runs,
    first_checks_count,
    mark_counts,
    measure_cells,
)
from testbench.scenario import Scenario
from testbench.usage import Price
from testbench.user import MISSING, files_named, read_user_log, replies_said

RAN = ("completed", "timed_out")  # the statuses of a session that ran
COMMIT_SHOWN = 8
REASONS_SHOWN = 3
PATHS_SHOWN = 10
ACTION_TEXT_SHOWN = 160
NOT_RUN = "not run"
ONE_TURN_EXPLAINED = (
    "Each attempt is one first turn: what the agent did and said before it stopped for the "
    "user, or until the time limit. "
)
CONVERSATIONS_EXPLAINED = (
    "Each attempt is one session: a first turn, or, in a scenario with a user, a whole "
    "conversation shown in order. The yes-or-no rows describe the first turn unless a scenario "
    "or pre-write/user check tracks the whole session; pre-write and user rows come from "
    "the user's log and stream, and the user's spend is not in the spend figures. Time per "
    "run leaves out the time the agent waited for the user; when Codex asks in the middle of a "
    "turn it goes on working, so that wait stays in. "
)
FIGURES_EXPLAINED = (
    '"Runs completed" is out of the runs that were started. '
    "Every other figure counts the sessions that ran, to their end or to the time limit; a "
    "spend, time, token or checks figure that includes sessions stopped at the limit says how "
    "many. A figure marked "
    '"clear" differs from the arm to its left by more than chance explains, at about the '
    "one-in-twenty level. A figure with no mark means these runs cannot tell, not that nothing "
    "changed. A mark needs five runs a side."
)
FIRST_TURN_ROWS = (
    "Unless a scenario tracks the whole session, the yes-or-no rows describe each session's "
    "first turn, before the user's first reply; pre-write and user rows describe the session "
    "up to the first product edit or the full conversation. For a session that went on past "
    'turn 1, "Changed project files" is left out unless the scenario uses session scope, since '
    "the diff is of the whole session."
)
# How a session ended, by the record's `ended`, in the words an attempt shows.
ENDED_WORDS = {
    "user_done": "the user had no more to say",
    "stopping_point": "stopped when project files changed",
    "time_limit": "the time limit",
    "harness_exit": "the session ended",
    "broke": "the session could not go on",
}
# What a user's reply was made of, by its log line's `kind`, for a reply not said from the sheet.
MADE_OF = {
    "yes": "a yes",
    "no-preference": "fixed words: no view on the choice",
    "not-sure": "fixed words: no answer on the sheet",
    "nothing-asked": "fixed words: nothing was asked",
}
NOTHING_CLEAR = "No difference in this batch is clear. Start with any scenario."
OUTPUT = TOKENS["output"]
PAGE_MEASURES = (
    SPEND,
    TIME,
    MODEL_TIME,
    OUTPUT,
    FIRST_CHECKS_PASSED,
    CHECKS_PASSED,
    USER_REPLIES,
    USER_FACTS,
    USER_SPEND,
    PEAK_CONCURRENT,
)
# What an attempt that ran says when its run folder lacks a file that observations read.
MISSING_NOTES = ((HARNESS_STDOUT, "no stream"), (WORKSPACE_DIFF, "no diff"))
IDENTITY_COLUMNS = [
    "scenario",
    "harness",
    "cli_version",
    "model",
    "effort",
    "provider",
    "arm",
    "repeat",
]
FIGURE_COLUMNS = [
    "spend_usd",
    "seconds",
    "model_seconds",
    *TOKENS,
    "checks_passed",
    "checks_total",
    "first_checks_passed",
    "first_checks_total",
    "user_replies",
    "user_facts",
    "user_spend_usd",
    "peak_concurrent_calls",
]
STYLE = """\
:root { color-scheme: light dark; }
body { font-family: system-ui, sans-serif; line-height: 1.4; margin: 1.5rem; }
table { border-collapse: collapse; }
th, td { text-align: left; vertical-align: top; }
.scroll { overflow-x: auto; }
.grid > tbody > tr > * { border: 1px solid GrayText; padding: 0.4rem 0.6rem; }
#overview .grid { width: 100%; }
.cell { table-layout: fixed; width: 100%; }
.cell tr > :first-child { width: 22%; }
.cell th, .cell td { padding: 0 0.6rem 0 0; font-size: 0.9em; }
.cell th { font-weight: normal; }
.attempts > tbody > tr > td { min-width: 22rem; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; margin: 0.4rem 0; }
pre.said { font-family: inherit; }
pre.user { font-family: inherit; font-weight: bold; padding-left: 0.6rem;
           border-left: 3px solid GrayText; }
details, .muted { color: GrayText; font-size: 0.9em; }
blockquote { white-space: pre-wrap; margin: 0 0 1rem; padding-left: 1rem;
             border-left: 3px solid GrayText; }
ul { margin: 0.3rem 0; padding-left: 1.2rem; }
p { margin: 0.3rem 0; }
"""


@dataclass(frozen=True)
class Attempt:
    """A planned run, its run if it has a record, what the agent did and said, and, for a
    session that ran, its observations by name."""

    planned: PlannedRun
    run: FinishedRun | None
    events: list[Event]
    seen: dict[str, bool]


@dataclass(frozen=True)
class _Row:
    """A row of an overview cell: a figure per arm, and the mark of each arm after the first."""

    label: str
    figures: list[str]
    marks: list[str]
    has_value: bool  # whether any arm has a figure; a row without one is left out


def _ran(run: FinishedRun) -> bool:
    return run.record.status in RAN


def _attempts(
    batch: Batch, runs_root: Path, prices_id: str, prices: Mapping[str, Price]
) -> list[Attempt]:
    attempts = []
    for planned in planned_runs(batch):
        found = finished_runs([planned], runs_root, prices_id, prices)
        run = found[0] if found else None
        events = get_harness(planned.pair.harness).events(run.folder) if run else []
        seen = {}
        if run is not None and _ran(run):
            seen = {o.name: o.value for o in observe(run.folder, planned.scenario, events)}
        attempts.append(Attempt(planned, run, events, seen))
    return attempts


def _names(attempts: Sequence[Attempt]) -> list[str]:
    """Every observation's name, in the order first seen, looking first at the attempts with the
    most observations, since an attempt that left no stream has only some, out of order."""
    return ordered_observation_names(attempt.seen for attempt in attempts)


def _count_row(label: str, counts: Sequence[tuple[int, int]]) -> _Row:
    """A row of `yes/of` counts, one per arm, marked by Fisher's exact test."""
    figures = [f"{yes}/{of}" if of else NO_VALUE for yes, of in counts]
    marks = [mark_counts(*before, *after) for before, after in pairwise(counts)]
    return _Row(label, figures, marks, any(of for _, of in counts))


def _at_the_limit(measure: Measure, runs: Sequence[FinishedRun]) -> str:
    """`, N at the limit` for a cell whose values include N sessions stopped at the time limit,
    else nothing."""
    stopped = sum(1 for run in runs
                  if run.record.status == "timed_out" and measure.value(run) is not None)
    return f", {stopped} at the limit" if stopped else ""


def _rows(by_arm: Sequence[Sequence[Attempt]], names: Sequence[str]) -> list[_Row]:
    """The rows of an overview cell. Each observation counts the attempts that have it, which
    are the sessions that ran and left what it is read from."""
    runs = [[a.run for a in attempts if a.run is not None] for attempts in by_arm]
    ran = [[run for run in arm if _ran(run)] for arm in runs]
    rows = [_count_row("Runs completed", [(len(completed(r)), len(r)) for r in runs])]
    rows += [_count_row(name, [(sum(a.seen.get(name, False) for a in attempts),
                                sum(name in a.seen for a in attempts)) for attempts in by_arm])
             for name in names]
    show_first = any(run.first_grade is not None for arm in ran for run in arm)
    show_conc = any((run.record.peak_concurrent_calls or 0) > 1 for arm in ran for run in arm)
    for measure in PAGE_MEASURES:
        figures, values = measure_cells(measure, ran)
        figures = [figure + _at_the_limit(measure, arm)
                   for figure, arm in zip(figures, ran, strict=True)]
        has_val = (any(values) or (measure is FIRST_CHECKS_PASSED and show_first)) and (
            measure not in (MODEL_TIME, PEAK_CONCURRENT) or show_conc
        )
        rows.append(_Row(measure.label, figures, arm_marks(values), has_val))
    return rows


def _pair_name(pair: Pair) -> str:
    prov = f" [{pair.effective_provider}]" if has_non_default_provider(pair) else ""
    return f"{pair.harness} · {pair.model}{prov}"


def _reasons(
    col_labels: Sequence[str],
    group_labels: Sequence[str],
    rows_by_group: Sequence[Sequence[_Row]],
) -> list[str]:
    """Why each cell marked clear is, in order of row, then group, then column."""
    reasons = []
    for row_index in range(len(rows_by_group[0])):
        for group_label, rows in zip(group_labels, rows_by_group, strict=True):
            row = rows[row_index]
            for col_index, col_mark in enumerate(row.marks):
                if col_mark == CLEAR:
                    reasons.append(
                        f"{row.label} on {group_label}: {row.figures[col_index]} → "
                        f"{row.figures[col_index + 1]} ({col_labels[col_index]} → "
                        f"{col_labels[col_index + 1]})"
                    )
    return reasons


def _link(name: str) -> str:
    return f'<a href="#scenario-{escape(name)}">{escape(name)}</a>'


def _open_first(
    batch: Batch,
    rows: Mapping[str, Sequence[Sequence[_Row]]],
    col_labels: Sequence[str],
    group_labels: Sequence[str],
) -> str:
    """The scenario with the most clear cells, the earlier on a tie, and the first reasons."""
    best_reasons: list[str]
    best, best_reasons = "", []
    for scenario in batch.scenarios:
        reasons = _reasons(col_labels, group_labels, rows[scenario.name])
        if len(reasons) > len(best_reasons):
            best, best_reasons = scenario.name, reasons
    if not best_reasons:
        return f"<p>{NOTHING_CLEAR}</p>"
    items = "".join(f"<li>{escape(r)}</li>" for r in best_reasons[:REASONS_SHOWN])
    return f"<p>Open first: {_link(best)}</p><ul>{items}</ul>"


def _with_mark(figure: str, arm_mark: str) -> str:
    """The figure, ending ` · clear` in bold when it is marked clear; no other mark is shown."""
    return escape(figure) + (f" · <strong>{CLEAR}</strong>" if arm_mark == CLEAR else "")


def _col_heads(labels: Sequence[str]) -> str:
    return "<tr><th></th>" + "".join(f"<th>{escape(label)}</th>" for label in labels) + "</tr>"


def _overview_cell(col_labels: Sequence[str], rows: Sequence[_Row]) -> str:
    shown = [row for row in rows if row.has_value]
    if not shown:
        return NOT_RUN
    body = "".join(
        f"<tr><th>{escape(row.label)}</th><td>{escape(row.figures[0])}</td>"
        + "".join(f"<td>{_with_mark(f, m)}</td>" for f, m in zip(row.figures[1:], row.marks,
                                                                  strict=True))
        + "</tr>"
        for row in shown
    )
    return f'<table class="cell">{_col_heads(col_labels)}{body}</table>'


def _figure(measure: Measure, run: FinishedRun, unknown: str, suffix: str = "") -> str:
    value = measure.value(run)
    return unknown if value is None else measure.text(value) + suffix


def _muted(text: str) -> str:
    return f'<p class="muted">{escape(text)}</p>'


def _list(items: Sequence[str]) -> str:
    return "<ul>" + "".join(f"<li>{escape(item)}</li>" for item in items) + "</ul>"


def _action(event: Event) -> str:
    """One line: the action's name and its text, the text's whitespace runs made one space,
    since a command can span lines, and cut at ACTION_TEXT_SHOWN characters."""
    text = " ".join(event.text.split())
    cut = text[:ACTION_TEXT_SHOWN] + ("…" if len(text) > ACTION_TEXT_SHOWN else "")
    return f"{'sub-agent · ' if event.sub else ''}{event.name} {cut}"


def _part(event: Event) -> str:
    """What part of an attempt an event is shown in: a message, the user's words, or a run of
    actions."""
    return event.kind if event.kind in ("message", "user") else "actions"


def _evidence(entries: Sequence[str]) -> str:
    """What the user saw against a line: at most `MOST_NAMED` of the files, or "missing" when no
    file was named."""
    names = [name for name in entries if name != MISSING]
    return files_named(names) if names else MISSING


def _made_of(user_line: dict[str, Any]) -> str:
    """What a reply was made of: the sheet's lines it said, and those that object, with the
    files the user saw against each when it looked at the project and found something; or how
    it was said without them."""
    if user_line["kind"] != "lines":
        return MADE_OF[user_line["kind"]]
    objecting = user_line["corrected"]
    # A line has no "look" or "design" key when written by an older user, and null when skipped.
    against = (user_line.get("look") or {}).get("against") or {}
    saw = "; ".join(f"{line_id}: {_evidence(entries)}" for line_id, entries in against.items())
    design_against = (user_line.get("design") or {}).get("against") or {}
    design_saw = "; ".join(
        f'{line_id}: "{quote}"' for line_id, quote in design_against.items()
    )
    return f"from the sheet: {', '.join(user_line['lines'])}" + (
        f" (objecting: {', '.join(objecting)})" if objecting else "") + (
        f"; saw in the project: {saw}" if saw else "") + (
        f"; saw in the design: {design_saw}" if design_saw else "")


def _turn(events: Sequence[Event], user_lines: Sequence[dict[str, Any]]) -> str:
    """Each message, the user's words after the opening, which the scenario shows, and each
    run of actions between them folded. Under the n-th reply, when the n-th user line with
    words has the same words, is what the reply was made of."""
    opening = next((index for index, event in enumerate(events) if event.kind == "user"), None)
    shown = [event for index, event in enumerate(events) if index != opening]
    said = iter(replies_said(user_lines))
    parts = []
    for part, group in groupby(shown, key=_part):
        found = list(group)
        if part == "actions":
            count = f"{len(found)} action{'' if len(found) == 1 else 's'}"
            lines = "\n".join(escape(_action(event)) for event in found)
            parts.append(f"<details><summary>{count}</summary><pre>{lines}</pre></details>")
        elif part == "message":
            parts += [f'<pre class="said">{escape(event.text)}</pre>' for event in found]
        else:
            for event in found:
                parts.append(f'<pre class="user">{escape(event.text)}</pre>')
                user_line = next(said, None)
                if user_line is not None and user_line["said"] == event.text:
                    parts.append(_muted(_made_of(user_line)))
    return "\n".join(parts)


def _attempt(attempt: Attempt, runs_root: Path) -> str:
    run = attempt.run
    if run is None:
        return f"<td>{NOT_RUN}</td>"
    record = run.record
    parts = []
    if record.status != "completed":
        parts.append(f"<p><strong>{escape(record.status)}</strong></p>")
        if record.detail:
            parts.append(_muted(record.detail))
    figures = [_figure(SPEND, run, "spend unknown"), TIME.text(record.harness_seconds),
               _figure(OUTPUT, run, "output tokens unknown", " output tokens")]
    parts.append(f"<p>{escape(' · '.join(figures))}</p>")
    user_lines = read_user_log(run.folder)
    if record.turns > 1 or record.ended in ("user_done", "stopping_point"):
        turns = f"{record.turns} user turn{'' if record.turns == 1 else 's'}"
        ended = ENDED_WORDS.get(record.ended, record.ended)
        parts.append(f"<p>{escape(f'{turns} · ended: {ended}')}</p>")
        if record.ended == "user_done" and user_lines:
            last = user_lines[-1]
            # A wrong reading of "finished" ends a session, so the words it was read from are
            # shown.
            if last["kind"] == "finished":
                quote = last["answer"]["says_finished"]["quote"].strip()
                parts.append(_muted(f'the agent said it had finished: "{quote}"'))
            elif last["kind"] == "nothing-said":
                parts.append(_muted("the agent had sent two messages with nothing in them"))
    missing = [note for name, note in MISSING_NOTES if not (run.folder / name).is_file()]
    if _ran(run) and missing:
        parts.append(_muted(" · ".join(missing)))
    if run.first_grade is not None and run.first_grade.status == "could_not_grade":
        parts.append(_muted(f"could not grade first hand-in: {run.first_grade.detail}"))
    seen = [name for name, value in attempt.seen.items() if value]
    if seen:
        parts.append(_list(seen))
    paths = changed_paths(run.folder)
    if paths:
        more = [f"and {len(paths) - PATHS_SHOWN} more"] if len(paths) > PATHS_SHOWN else []
        parts.append("<p>Changed files:</p>" + _list([*paths[:PATHS_SHOWN], *more]))
    preview_path = run.folder / PREVIEW_FILE
    if preview_path.is_file():
        preview = preview_path.read_text(errors="replace")
        if preview:
            parts.append(f"<details><summary>Preview</summary><pre>{escape(preview)}</pre></details>")
    parts.append(_turn(attempt.events, user_lines))
    parts.append(_muted(str(run.folder.relative_to(runs_root))))
    return "<td>" + "\n".join(parts) + "</td>"


def _has_user(scenario: Scenario) -> bool:
    """Whether the scenario's user replies, from a script or a fact sheet."""
    return scenario.replies is not None or scenario.sheet is not None


def _header(batch: Batch, attempts: Sequence[Attempt], prices_id: str) -> str:
    arms = " · ".join(
        f"{arm.name} {commit[:COMMIT_SHOWN] if (commit := arm.superpowers_commit) else 'worktree' if arm.superpowers_worktree else 'no plugin'}"
        for arm in batch.arms
    )
    done = sum(1 for a in attempts if a.run is not None and a.run.record.status == "completed")
    harnesses = len({pair.harness for pair in batch.pairs})
    counts = (f"{len(batch.scenarios)} scenarios · {harnesses} harnesses · "
              f"{done} of {len(attempts)} runs completed")
    conversations = any(_has_user(scenario) for scenario in batch.scenarios)
    explanation = CONVERSATIONS_EXPLAINED if conversations else ONE_TURN_EXPLAINED
    return (f"<h1>{escape(batch.name)}</h1><p>{escape(arms)}</p><p>{counts}</p>"
            f"<p>Price table: {escape(prices_id)}</p>"
            f"<p>{explanation}{FIGURES_EXPLAINED}</p>")


def render_page(
    batch: Batch,
    runs_root: Path,
    prices_id: str,
    prices: Mapping[str, Price],
    *,
    compare: Literal["arms", "pairs"] | None = None,
) -> str:
    """The batch's page, with each run's spend priced at `prices`, comparing arms or pairs."""
    axis = compare or batch.compare
    attempts = _attempts(batch, runs_root, prices_id, prices)
    by_key = {(a.planned.scenario.name, a.planned.pair, a.planned.arm, a.planned.repeat): a
              for a in attempts}
    repeats = range(1, batch.repeats + 1)

    if axis == "pairs":
        col_labels = [pair_column_label(p) for p in batch.pairs]
        group_labels = [arm.name for arm in batch.arms]

        def scenario_columns(scenario: str) -> list[list[list[Attempt]]]:
            return [
                [[by_key[scenario, pair, arm, r] for r in repeats] for pair in batch.pairs]
                for arm in batch.arms
            ]
    else:
        col_labels = [arm.name for arm in batch.arms]
        group_labels = [_pair_name(pair) for pair in batch.pairs]

        def scenario_columns(scenario: str) -> list[list[list[Attempt]]]:
            return [
                [[by_key[scenario, pair, arm, r] for r in repeats] for arm in batch.arms]
                for pair in batch.pairs
            ]

    rows = {}
    for scenario in batch.scenarios:
        names = _names([a for a in attempts if a.planned.scenario == scenario])
        rows[scenario.name] = [_rows(cols, names) for cols in scenario_columns(scenario.name)]
    overview = "".join(
        "<tr>" + (f'<th rowspan="{len(group_labels)}">{_link(s.name)}</th>' if not i else "")
        + f"<td>{escape(group_label)}</td><td>{_overview_cell(col_labels, cell)}</td></tr>"
        for s in batch.scenarios
        for i, (group_label, cell) in enumerate(zip(group_labels, rows[s.name], strict=True))
    )
    parts = [
        f"<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{escape(batch.name)}</title><style>\n{STYLE}</style></head><body>",
        _header(batch, attempts, prices_id),
        f'<section id="open-first">{_open_first(batch, rows, col_labels, group_labels)}</section>',
        f'<section id="overview"><h2>Overview</h2><div class="scroll"><table class="grid">'
        f"{overview}</table></div></section>",
    ]
    for s in batch.scenarios:
        parts.append(f'<section id="scenario-{escape(s.name)}"><h2>{escape(s.name)}</h2>'
                     f"<blockquote>{escape(s.opening)}</blockquote>"
                     + (f"<p>{FIRST_TURN_ROWS}</p>" if _has_user(s) else ""))
        for group_label, columns in zip(group_labels, scenario_columns(s.name), strict=True):
            body = "".join(
                f"<tr><th>{r}</th>"
                + "".join(_attempt(column[r - 1], runs_root) for column in columns) + "</tr>"
                for r in repeats
            )
            parts.append(f'<h3>{escape(group_label)}</h3><div class="scroll">'
                         f'<table class="grid attempts">{_col_heads(col_labels)}{body}</table>'
                         "</div>")
        parts.append("</section>")
    return "\n".join([*parts, "</body></html>\n"])


def _csv_figures(run: FinishedRun | None) -> list[object]:
    """Spend, seconds, tokens by class, final and first checks passed/total, and the user's
    replies, facts given and spend; empty when unknown."""
    if run is None:
        return [""] * len(FIGURE_COLUMNS)
    checks = checks_count(run) or (None, None)
    first_checks = first_checks_count(run) or (None, None)
    figures = [run.spend_usd, run.record.harness_seconds, MODEL_TIME.value(run),
               *(measure.value(run) for measure in TOKENS.values()), *checks, *first_checks,
               USER_REPLIES.value(run), USER_FACTS.value(run), USER_SPEND.value(run),
               run.record.peak_concurrent_calls]
    return ["" if figure is None else figure for figure in figures]


def attempts_csv(
    batch: Batch, runs_root: Path, prices_id: str, prices: Mapping[str, Price]
) -> str:
    """One line per planned run: what it was, its status, its user turns and how its session
    ended (both empty when it has no record), its figures, its observations as `yes` or `no`
    (empty when it has none) and its folder relative to the runs root."""
    attempts = _attempts(batch, runs_root, prices_id, prices)
    names = _names(attempts)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([*IDENTITY_COLUMNS, "status", "turns", "ended", *FIGURE_COLUMNS, *names,
                     "folder"])
    for a in attempts:
        p, run = a.planned, a.run
        status = run.record.status if run is not None else NOT_RUN
        ending = [run.record.turns, run.record.ended] if run is not None else ["", ""]
        seen = [("yes" if a.seen[name] else "no") if name in a.seen else "" for name in names]
        folder = run.folder.relative_to(runs_root) if run is not None else ""
        writer.writerow([p.scenario.name, p.pair.harness, p.pair.cli_version, p.pair.model,
                         p.pair.effort, p.pair.effective_provider, p.arm.name, p.repeat, status,
                         *ending, *_csv_figures(run), *seen, folder])
    return out.getvalue()

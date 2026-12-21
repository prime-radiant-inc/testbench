"""The `testbench` command: run a batch under its spend cap, grade its runs, read it out,
report its noise, and write its page.

Keys from the keys file reach the meter, and the Anthropic key is also held by this process
for the stand-in user, which calls the provider itself; no key reaches the agent's container.
Keys are never printed, logged or placed on a command line.
"""

import argparse
import os
import shutil
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from functools import partial
from pathlib import Path
from typing import Literal

from testbench.batch import (
    Batch,
    PlannedRun,
    load_batch,
    planned_runs,
    refresh_worktree_pins,
)
from testbench.grade import grade_run
from testbench.harness import SetupFailed, get_harness
from testbench.meter import METER_LOG, read_meter_log
from testbench.noise import ArmsDiffer, render_noise
from testbench.observe import BadObserveFile
from testbench.page import attempts_csv, render_page
from testbench.providers import load_providers, resolve_provider
from testbench.readout import render_readout
from testbench.record import RECORD_FILE, RunRecord, read_record
from testbench.run import (
    USER_KEY_NAME,
    RunContext,
    read_prior_spend,
    run_one,
)
from testbench.usage import Price, TokenCounts, load_prices, lookup_price, spend_usd
from testbench.user import USER_MODEL, read_user_calls_spend

PRICES_FILE = Path(__file__).resolve().parent.parent / "prices.toml"
STUB_HARNESS = "stub"
STUB_KEY = "stub-key"
KEYS_FILE_VARIABLE = "TESTBENCH_KEYS_FILE"
QUOTES = ('"', "'")


class CommandError(Exception):
    """The command itself cannot do its job; the message says why."""


def load_keys(path: Path) -> dict[str, str]:
    """Read `NAME=value` lines, allowing `export` and quotes, skipping blanks and comments.

    An error names the line number only, since the line may hold a key.
    """
    keys = {}
    for number, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").strip()
        name, equals, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not equals or not name:
            raise ValueError(f"{path}: line {number} is not NAME=value")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in QUOTES:
            value = value[1:-1]
        keys[name] = value
    return keys


def _known_wire_spend(folder: Path | None, record: RunRecord, prices: Mapping[str, Price]) -> float:
    if record.spend_usd is not None:
        return record.spend_usd
    if folder is not None and (folder / METER_LOG).is_file():
        totals = read_meter_log(folder / METER_LOG)
        known = 0.0
        for model_name, counts in totals.by_model.items():
            price = lookup_price(model_name, prices)
            if price is not None:
                known += spend_usd(counts, price)
        if known > 0:
            return known
    if record.tokens is not None and (price := lookup_price(record.model, prices)) is not None:
        return spend_usd(TokenCounts(**record.tokens), price)
    return 0.0


def _spend_toward_cap(
    records: Sequence[RunRecord],
    prices: Mapping[str, Price],
    *,
    runs_root: Path | None = None,
    batch_name: str | None = None,
    plan: Sequence[PlannedRun] = (),
) -> float:
    """Known agent spend, plus token floor when agent spend is unknown, plus stand-in user calls
    spend and any retained spend from cleared interrupted folders."""
    folders = (
        {
            (
                p.scenario.name,
                p.pair.harness,
                p.pair.cli_version,
                p.pair.model,
                p.pair.effort,
                p.arm.name,
                p.repeat,
            ): p.folder(runs_root)
            for p in plan
        }
        if runs_root is not None and plan
        else {}
    )
    agent = sum(
        _known_wire_spend(
            folders.get(
                (r.scenario, r.harness, r.cli_version, r.model, r.effort, r.arm, r.repeat)
            ),
            r,
            prices,
        )
        for r in records
    )
    if runs_root is None or batch_name is None:
        return agent
    user = 0.0
    if plan:
        seen_folders: set[Path] = set()
        for planned in plan:
            folder = planned.folder(runs_root)
            if folder not in seen_folders and (folder / RECORD_FILE).is_file():
                seen_folders.add(folder)
                user += read_user_calls_spend(folder, prices)
    prior = read_prior_spend(runs_root / batch_name)
    return agent + user + prior


def run_batch(
    batch: Batch,
    ctx: RunContext,
    *,
    on_done: Callable[[PlannedRun, RunRecord], None] | None = None,
) -> list[RunRecord]:
    """Run the batch's planned runs in plan order on `batch.parallel` threads.

    A run whose folder already has a record is not run again; its record counts, spend
    included, before any run starts. A folder without a record is an interrupted run, which
    `run_one` clears and runs again. No new run starts once this batch's spend toward the cap
    reaches the cap; runs in flight finish.
    """
    refresh_worktree_pins(batch, ctx.runs_root, ctx.cache_root)
    plan = planned_runs(batch)
    existing = [read_record(planned.folder(ctx.runs_root)) for planned in plan]
    records = [record for record in existing if record is not None]
    in_flight: dict[Future[RunRecord], PlannedRun] = {}

    def collect(finished: set[Future[RunRecord]]) -> None:
        for future in finished:
            planned = in_flight.pop(future)
            records.append(future.result())
            if on_done is not None:
                on_done(planned, records[-1])

    with ThreadPoolExecutor(max_workers=batch.parallel) as pool:
        for planned, record in zip(plan, existing, strict=True):
            if record is not None:
                continue
            while len(in_flight) >= batch.parallel:
                collect(wait(in_flight, return_when=FIRST_COMPLETED).done)
            if (
                _spend_toward_cap(
                    records, ctx.prices, runs_root=ctx.runs_root, batch_name=batch.name, plan=plan
                )
                >= batch.spend_cap_usd
            ):
                break
            folder = planned.folder(ctx.runs_root)
            if folder.exists():
                print(f"{folder}: interrupted run, running it again", flush=True)
            in_flight[pool.submit(run_one, planned, ctx)] = planned
        collect(wait(in_flight).done)
    return records


def _print_progress(runs_root: Path, planned: PlannedRun, record: RunRecord) -> None:
    """Print one line for a finished run: its folder, status, spend and seconds."""
    spend = f"${record.spend_usd:.2f}" if record.spend_usd is not None else "spend unknown"
    relative = planned.folder(runs_root).relative_to(runs_root)
    print(f"{relative}  {record.status}  {spend}  {record.wall_seconds:.0f} s", flush=True)


def _load_batch(path: Path, scenarios_root: Path) -> Batch:
    try:
        return load_batch(path, scenarios_root)
    except KeyError as error:
        raise CommandError(f"the batch file {path} did not load: it has no {error}") from error
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        raise CommandError(f"the batch file {path} did not load: {error}") from error


def _keys_for(batch: Batch, keys_file: str | None) -> dict[str, str]:
    stub_pairs = [p for p in batch.pairs if p.harness == STUB_HARNESS]
    if len(stub_pairs) == len(batch.pairs):
        providers = load_providers()
        return {p.key_env: STUB_KEY for p in providers.values()} | {USER_KEY_NAME: STUB_KEY}
    if stub_pairs:
        raise CommandError(
            "a batch cannot mix stub pairs with real ones: the stub's fake provider runs in the "
            "agent's container, so the meter would hand it the real key"
        )
    if keys_file is None:
        raise CommandError(
            f"this batch calls real models, so it needs a keys file: give --keys-file or set "
            f"{KEYS_FILE_VARIABLE}"
        )
    path = Path(keys_file).resolve()
    if not path.is_file():
        raise CommandError(f"the keys file {path} does not exist")
    try:
        return load_keys(path)
    except ValueError as error:
        raise CommandError(str(error)) from error


def _check_pairs(batch: Batch, keys: Mapping[str, str], prices: Mapping[str, Price]) -> None:
    """Refuse the batch, before any run, when a pair's model has no price, its harness or
    provider is invalid/incompatible, or the key its provider needs is missing, empty or holds
    whitespace. Names keys only."""
    providers = load_providers()
    for pair in batch.pairs:
        if lookup_price(pair.model, prices) is None:
            raise CommandError(
                f"{PRICES_FILE} has no price for {pair.model}, so the spend cap could not "
                "count its spend"
            )
        try:
            harness = get_harness(pair.harness)
            harness.image(pair)
            provider = resolve_provider(pair, providers)
        except (ValueError, SetupFailed) as error:
            raise CommandError(f"pair {pair.slug}: {error}") from error
        _check_key(keys, provider.key_env)


def _check_user(batch: Batch, keys: Mapping[str, str], prices: Mapping[str, Price]) -> None:
    """Refuse a batch with a scenario whose user answers from a sheet, before any run, when the
    stand-in user's model has no price or its key is missing, empty or holds whitespace. Names
    keys only."""
    if all(scenario.sheet is None for scenario in batch.scenarios):
        return
    if USER_MODEL not in prices:
        raise CommandError(
            f"{PRICES_FILE} has no price for {USER_MODEL}, the stand-in user's model, so its "
            "spend could not be counted"
        )
    _check_key(keys, USER_KEY_NAME)


def _check_key(keys: Mapping[str, str], key_name: str) -> None:
    key = keys.get(key_name, "")
    if not key or any(char.isspace() for char in key):
        raise CommandError(f"the keys file's {key_name} is missing, empty or holds whitespace")


def _superpowers_repo(batch: Batch, given: str | None) -> Path | None:
    if given is None:
        if any(arm.superpowers_commit is not None for arm in batch.arms):
            raise CommandError(
                "an arm names a Superpowers commit, so --superpowers-repo is required"
            )
        return None
    repo = Path(given).resolve()
    if not repo.is_dir():
        raise CommandError(f"the Superpowers repository {repo} does not exist")
    return repo


def _run(args: argparse.Namespace, batch: Batch, runs_root: Path) -> None:
    keys = _keys_for(batch, args.keys_file or os.environ.get(KEYS_FILE_VARIABLE))
    superpowers_repo = _superpowers_repo(batch, args.superpowers_repo)
    prices_id, prices = load_prices(PRICES_FILE)
    _check_pairs(batch, keys, prices)
    _check_user(batch, keys, prices)
    ctx = RunContext(
        runs_root=runs_root,
        keys=keys,
        prices_id=prices_id,
        prices=prices,
        superpowers_repo=superpowers_repo,
        cache_root=Path(args.cache_root).resolve(),
    )
    records = run_batch(batch, ctx, on_done=partial(_print_progress, runs_root))
    plan = planned_runs(batch)
    not_started = len(plan) - len(records)
    if not_started:
        spent = _spend_toward_cap(
            records, prices, runs_root=runs_root, batch_name=batch.name, plan=plan
        )
        print(
            f"the spend cap of ${batch.spend_cap_usd:.2f} stopped the batch: "
            f"${spent:.2f} counts toward the cap so far, "
            f"{not_started} run(s) not started"
        )


def _grade(batch: Batch, runs_root: Path) -> None:
    for planned in planned_runs(batch):
        folder = planned.folder(runs_root)
        if read_record(folder) is None:
            continue
        grade = grade_run(folder, planned.scenario)
        print(f"{folder.relative_to(runs_root)}  {grade.status}  {grade.detail}", flush=True)


def _batch_folder(batch: Batch, runs_root: Path) -> Path:
    """The batch's folder under the runs root, with the repository's price table copied in:
    the table a report's spend was worked out with, kept beside it."""
    folder = runs_root / batch.name
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PRICES_FILE, folder / PRICES_FILE.name)
    return folder


def _report(
    batch: Batch,
    runs_root: Path,
    render: Callable[..., str],
    file_name: str,
    compare: Literal["arms", "pairs"] | None = None,
) -> None:
    """Write the report `render` makes from the batch, its runs root and the repository's price
    table's id and prices into the batch's folder as `file_name`, and print it."""
    prices_id, prices = load_prices(PRICES_FILE)
    try:
        text = (
            render(batch, runs_root, prices_id, prices, compare=compare)
            if compare is not None
            else render(batch, runs_root, prices_id, prices)
        )
    except ArmsDiffer as error:
        raise CommandError(str(error)) from error
    (_batch_folder(batch, runs_root) / file_name).write_text(text)
    print(text, end="")


def _page(batch: Batch, runs_root: Path, compare: Literal["arms", "pairs"] | None = None) -> None:
    """Write the batch's page and the CSV of its attempts into its folder, and print the
    page's path."""
    prices_id, prices = load_prices(PRICES_FILE)
    try:
        page = (
            render_page(batch, runs_root, prices_id, prices, compare=compare)
            if compare is not None
            else render_page(batch, runs_root, prices_id, prices)
        )
        attempts = attempts_csv(batch, runs_root, prices_id, prices)
    except BadObserveFile as error:
        raise CommandError(str(error)) from error
    folder = _batch_folder(batch, runs_root)
    (folder / "attempts.csv").write_text(attempts)
    (folder / "page.html").write_text(page)
    print(folder / "page.html")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="testbench")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in [
        ("run", "run a batch's runs under its spend cap"),
        ("grade", "grade every run in a batch that has a record"),
        ("readout", "write and print the batch's readout"),
        ("noise", "write and print the spread of a batch whose arms all hold the same thing"),
        ("page", "write the batch's page and a CSV of its attempts, and print the page's path"),
    ]:
        command = commands.add_parser(name, help=help_text)
        command.add_argument("batch", type=Path, help="the batch file")
        command.add_argument("--runs-root", default="runs")
        command.add_argument("--scenarios-root", default="scenarios")
        if name == "run":
            command.add_argument(
                "--keys-file", help=f"NAME=value file of API keys (default: ${KEYS_FILE_VARIABLE})"
            )
            command.add_argument("--superpowers-repo")
            command.add_argument("--cache-root", default=".cache")
        if name in ("readout", "page"):
            command.add_argument("--compare", choices=("arms", "pairs"), default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    runs_root = Path(args.runs_root).resolve()
    try:
        batch = _load_batch(args.batch, Path(args.scenarios_root).resolve())
        if args.command == "run":
            _run(args, batch, runs_root)
        elif args.command == "grade":
            _grade(batch, runs_root)
        elif args.command == "readout":
            _report(batch, runs_root, render_readout, "readout.md", compare=args.compare)
        elif args.command == "page":
            _page(batch, runs_root, compare=args.compare)
        else:
            _report(batch, runs_root, render_noise, "noise.md")
    except CommandError as error:
        print(f"testbench: {error}", file=sys.stderr)
        return 1
    return 0

"""One run, start to finish: a single metered agent session in containers, and its record.

The session is one message, or a conversation when the scenario has a user: one who says
scripted replies, or one who answers from a fact sheet.

The agent container holds the harness CLI, with only the run folder's `native/` at
`/run/native` and the workspace at `/work`; the meter container has the whole run folder at
`/run`. The agent container shares the meter's network, so the CLI reaches the meter on
127.0.0.1:8787 and never holds a real API key: the meter holds the agent's. A stand-in user who
answers from a fact sheet calls the provider from this process with the Anthropic key. The
meter owns the network so that removing the agent leaves the meter's connections to the
provider open while it finishes.
`run.json` is written last, and is written whether the run succeeded or not.
"""

import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from testbench import model
from testbench.batch import PlannedRun, stage_worktree
from testbench.conversation import CLOSING_SECONDS, Scripted, Talk, User, hold_conversation
from testbench.docker import (
    METER_IMAGE,
    Mount,
    confirm_removed,
    exec_in,
    open_session,
    run_detached,
    run_once,
    stop,
)
from testbench.handin import (
    EXEMPT_PATHS,
    FirstHandin,
    archive_stopped_workspace,
    probe_changed,
    should_capture_first_handin,
    workspace_diff_argv,
)
from testbench.harness import Harness, NativeUsage, SetupFailed, get_harness
from testbench.harness.common import (
    HARNESS_STDOUT,
    NATIVE_FOLDER,
    RUN_FOLDER,
    SETUP_COMMAND_TIMEOUT_S,
    SUPERPOWERS_EXPORT,
    WORKSPACE,
)
from testbench.meter import (
    METER_LOG,
    NON_TOKEN_BILLABLE_NOTE,
    MeterTotals,
    call_usage,
    is_call,
    read_meter_log,
    total_spend,
    unknown_spend_detail,
)
from testbench.meter_proxy import DEFAULT_PORT as METER_PORT
from testbench.observe import opened_skills
from testbench.providers import load_providers, resolve_provider, upstream_url
from testbench.record import RECORD_FILE, Ended, RunRecord, Status, write_record
from testbench.scenario import Scenario
from testbench.usage import Price, lookup_price, spend_usd
from testbench.user import (
    USER_LOG,
    USER_MODEL,
    Ask,
    SheetUser,
    append_user_call,
    design_documents,
    heard,
    project_files,
    read_user_calls_spend,
)

PRIOR_SPEND_LOG = ".prior-spend.jsonl"
_PRIOR_SPEND_LOCK = threading.Lock()

METER_READY_TIMEOUT_S = 20
METER_READY_POLL_S = 0.2
METER_READY_ATTEMPT_TIMEOUT_S = 5
# Once stopped, the meter waits up to READ_AFTER_CALLER_LEFT_S (60 seconds) for the replies it
# is reading, then cuts those still unfinished, which ends them at once, logs them and exits.
# The grace is longer, so the meter writes those lines before it could be killed.
METER_STOP_GRACE_S = 75
DIFF_TIMEOUT_S = 120
ORPHAN_GRACE_S = 900
TURNS = 1
# How long the `docker exec` client of a conversation is given to end once its container is
# removed, before it is killed.
SESSION_END_GRACE_S = 30

PROVIDER_KEY_NAMES = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
# The stand-in user's model is Anthropic's.
USER_KEY_NAME = PROVIDER_KEY_NAMES["anthropic"]
TIME_LIMIT_DETAIL = (
    "the session was stopped at the time limit; a model call in flight then is counted if the "
    "provider finished it within a minute of the stop, and otherwise shows as a call with "
    "unknown usage"
)
STILL_RUNNING_DETAIL = (
    f"the session process was still running {CLOSING_SECONDS:g} seconds after its input was closed"
)
TURN_IN_PROGRESS = "the harness's own totals may not include the turn in progress"
STOPPING_POINT_DETAIL = f"the session was stopped when project files changed; {TURN_IN_PROGRESS}"
CALLER_CLOSED_DETAIL = (
    "the caller's connection closed before the reply ended on {} call(s), and the meter read the "
    "rest of each reply to learn its usage, so these calls are in the meter's totals and may be "
    "missing from the harness's own"
)


@dataclass(frozen=True)
class RunContext:
    runs_root: Path
    keys: Mapping[str, str] = field(repr=False)
    prices_id: str
    prices: Mapping[str, Price]
    superpowers_repo: Path | None
    cache_root: Path
    upstream_override: str | None = None
    upstream_base_override: str | None = None
    # A base URL standing in for the Messages API's, for the stand-in user's calls.
    user_upstream_override: str | None = None


@dataclass
class SessionOutcome:
    status: Status = "infra_error"
    ended: Ended = "broke"
    harness_seconds: float = 0.0
    detail: str = ""
    fixture_commit: str | None = None
    turns: int = TURNS
    first_handin_turn: int | None = None
    first_handin_error: str | None = None
    worktree_pin: str | None = None


def outcome_of(talk: Talk) -> tuple[Status, str]:
    """A conversation's status and detail, from how it ended."""
    if talk.ended == "user_done":
        if talk.exit_code == 0:
            return "completed", ""
        if talk.exit_code is None:
            return "completed", STILL_RUNNING_DETAIL
        return "harness_error", f"the harness exited with code {talk.exit_code}"
    if talk.ended == "stopping_point":
        return "completed", STOPPING_POINT_DETAIL
    if talk.ended == "time_limit":
        return "timed_out", f"{TIME_LIMIT_DETAIL}; {TURN_IN_PROGRESS}"
    if talk.ended == "broke":
        return "infra_error", talk.detail
    return "harness_error", talk.detail


def agent_seconds(elapsed: float, talk: Talk | None) -> float:
    """The session's elapsed time less the time the agent spent waiting on the user, which is
    not the harness's."""
    waited = talk.user_seconds if talk is not None else 0.0
    return max(elapsed - waited, 0.0)


def _user_ask(ctx: RunContext, folder: Path) -> Ask:
    """Calls to the stand-in user's model with the context's key, at the Messages API or the
    context's stand-in for it."""
    key = ctx.keys[USER_KEY_NAME]
    url = model.MESSAGES_URL
    if ctx.user_upstream_override is not None:
        url = f"{ctx.user_upstream_override}{model.MESSAGES_PATH}"

    def ask(system: str, content: str, schema: Mapping[str, object] | None) -> model.Answer:
        return model.ask(
            key,
            USER_MODEL,
            system,
            content,
            schema=schema,
            url=url,
            on_tokens=lambda tokens: append_user_call(folder, USER_MODEL, tokens),
        )

    return ask


def _conversation_user(
    scenario: Scenario, ctx: RunContext, folder: Path, opening: str | None = None
) -> User | None:
    """The scenario's user: one who answers from its sheet, one who says its replies, or none
    for a one-message scenario."""
    if scenario.sheet is not None:
        stop_folders = scenario.stop_when_files_change_outside
        return SheetUser(
            scenario.sheet,
            scenario.opening if opening is None else opening,
            _user_ask(ctx, folder),
            ctx.prices[USER_MODEL],
            folder / USER_LOG,
            files=lambda: project_files(folder / "workspace"),
            designs=(
                (lambda: design_documents(folder / "workspace", stop_folders))
                if stop_folders
                else None
            ),
            record_calls=False,
        )
    if scenario.replies is not None:
        return Scripted(scenario.replies)
    return None


def materialize_superpowers(commit: str, source_repo: Path, cache_root: Path) -> Path:
    """Export a commit's files to `cache_root/<commit>` once, and return that folder."""
    target = cache_root / commit
    if target.is_dir():
        return target
    cache_root.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(
        ["git", "-C", str(source_repo), "archive", "--format=tar", commit],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    ).stdout
    staging = Path(tempfile.mkdtemp(dir=cache_root, prefix=f".{commit}-"))
    try:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(staging, filter="data")
        os.replace(staging, target)
    except BaseException as error:
        shutil.rmtree(staging, ignore_errors=True)
        if isinstance(error, OSError) and target.is_dir():
            return target  # another run exported the same commit first
        raise
    return target


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _exec_checked(container: str, script: str, what: str) -> str:
    """Run a shell script in `/work` in the agent container; return its output or raise."""
    code, output = exec_in(
        container, ["sh", "-c", script], workdir=WORKSPACE, timeout=SETUP_COMMAND_TIMEOUT_S
    )
    if code != 0:
        raise RuntimeError(f"{what} failed with exit code {code}")
    return output


def _wait_for_meter(agent: str) -> None:
    probe = ["bash", "-c", f"exec 3<>/dev/tcp/127.0.0.1/{METER_PORT}"]
    deadline = time.monotonic() + METER_READY_TIMEOUT_S
    while time.monotonic() < deadline:
        try:
            if exec_in(agent, probe, timeout=METER_READY_ATTEMPT_TIMEOUT_S)[0] == 0:
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(METER_READY_POLL_S)
    raise RuntimeError(
        f"the meter did not accept connections on port {METER_PORT} "
        f"within {METER_READY_TIMEOUT_S} seconds"
    )


def _prepare_folder(planned: PlannedRun, folder: Path) -> None:
    fixture = planned.scenario.path / "fixture"
    if fixture.is_dir():
        shutil.copytree(fixture, folder / "workspace")
    else:
        (folder / "workspace").mkdir()
    (folder / "native").mkdir()


def _mount(host_path: Path, container_path: str, mode: str) -> Mount:
    """A mount with an absolute host path, since `docker -v` reads a relative one as a volume."""
    return (host_path.resolve(), container_path, mode)


def agent_mounts(folder: Path, superpowers_export: Path | None) -> list[Mount]:
    """Only the run's native/ and its workspace: the meter's log and the files the host writes
    later stay out of the agent's reach."""
    mounts = [
        _mount(folder / "native", NATIVE_FOLDER, "rw"),
        _mount(folder / "workspace", WORKSPACE, "rw"),
    ]
    if superpowers_export is not None:
        mounts.append(_mount(superpowers_export, SUPERPOWERS_EXPORT, "ro"))
    return mounts


def container_commands(time_limit_seconds: int) -> tuple[list[str], list[str]]:
    """The agent's and the meter's commands. Each ends by itself a while after the time limit,
    so containers left behind when the batch process is killed stop calling models."""
    lifetime = str(time_limit_seconds + ORPHAN_GRACE_S)
    return ["sleep", lifetime], ["timeout", lifetime, "python", "/meter_proxy.py"]


def _commit_fixture(agent: str) -> str:
    """Commit the workspace as one git commit and return that commit's id. The image sets a
    system-level git identity for the commit."""
    _exec_checked(
        agent,
        "git init -q -b main && git add -A && git commit -q --allow-empty -m fixture",
        "committing the workspace",
    )
    return _exec_checked(agent, "git rev-parse HEAD", "reading the fixture commit").strip()


def _effective_exempt(scenario: Scenario) -> tuple[str, ...]:
    """Paths exempt from product-change checks; explicit `()` is preserved distinctly from None."""
    if scenario.stop_when_files_change_outside is not None:
        return scenario.stop_when_files_change_outside
    return EXEMPT_PATHS


def _project_changed(
    agent: str, fixture_commit: str, exempt: Sequence[str]
) -> Callable[[], bool]:
    """Return a probe callback checking whether root or a nested worktree changed product files."""
    return lambda: probe_changed(agent, fixture_commit, exempt)[0]


def _end_session(session: subprocess.Popen[str]) -> None:
    """Wait for a conversation's `docker exec` client, which ends when its container is removed,
    and close its pipes; kill it if it has not ended in time."""
    try:
        session.wait(timeout=SESSION_END_GRACE_S)
    except subprocess.TimeoutExpired:
        session.kill()
        session.wait()
    for pipe in (session.stdin, session.stdout):
        try:
            if pipe is not None:
                pipe.close()
        except (OSError, ValueError):
            pass


def _write_workspace_diff(
    image: str, folder: Path, fixture_commit: str, exempt: Sequence[str]
) -> str:
    """Write everything changed since the fixture commit, committed or not, to workspace.diff.

    Selects root when root has product changes or no worktree does, otherwise the most recently
    changed valid worktree. Never mutates real git indexes or falls back after a staging failure.
    """
    (folder / "workspace.diff").unlink(missing_ok=True)
    try:
        result = run_once(
            image,
            workspace_diff_argv(fixture_commit, exempt),
            mounts=[_mount(folder / "workspace", WORKSPACE, "rw")],
            env={},
            network="none",
            timeout=DIFF_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
        return f"the workspace diff could not be taken: {error}"
    if result.returncode != 0:
        err_lines = [ln.strip() for ln in (result.stderr or "").splitlines() if ln.strip()]
        detail = f": {' | '.join(err_lines[-3:])}" if err_lines else ""
        return f"the workspace diff failed with exit code {result.returncode}{detail}"
    (folder / "workspace.diff").write_text(result.stdout)
    return ""


def _run_session(
    planned: PlannedRun, ctx: RunContext, harness: Harness, folder: Path, outcome: SessionOutcome
) -> None:
    """Steps from starting the containers to removing them; fills in `outcome`."""
    pair = planned.pair
    arm = planned.arm
    opening = planned.effective_opening
    export = None
    if arm.superpowers_commit is not None:
        if ctx.superpowers_repo is None:
            raise ValueError(f"arm {arm.name!r} names a Superpowers commit but no repo was given")
        export = materialize_superpowers(
            arm.superpowers_commit, ctx.superpowers_repo, ctx.cache_root
        )
    elif arm.superpowers_worktree is not None:
        outcome.worktree_pin, export = stage_worktree(
            Path(arm.superpowers_worktree), ctx.cache_root
        )
    provider = resolve_provider(pair, load_providers())
    key_name = provider.key_env
    if key_name not in ctx.keys:
        raise ValueError(f"no {key_name} was given for the {provider.name} meter")
    scenario = planned.scenario
    if scenario.sheet is not None:
        if USER_KEY_NAME not in ctx.keys:
            raise ValueError(f"no {USER_KEY_NAME} was given for the stand-in user")
        if USER_MODEL not in ctx.prices:
            raise ValueError(f"no price is known for {USER_MODEL}, the stand-in user's model")

    prefix = f"tb-{uuid4().hex[:8]}"
    agent = f"{prefix}-agent"
    meter = f"{prefix}-meter"
    agent_command, meter_command = container_commands(planned.scenario.time_limit_seconds)
    session: subprocess.Popen[str] | None = None
    handin: FirstHandin | None = None
    agent_removed = False
    try:
        run_detached(
            METER_IMAGE,
            name=meter,
            mounts=[_mount(folder, RUN_FOLDER, "rw")],
            env={
                "METER_UPSTREAM": ctx.upstream_override or upstream_url(provider, ctx.upstream_base_override),
                "METER_PROVIDER": provider.wire_format,
                "METER_KEY": ctx.keys[key_name],
                "METER_LOG": f"{RUN_FOLDER}/{METER_LOG}",
            },
            command=meter_command,
        )
        run_detached(
            harness.image(pair),
            name=agent,
            mounts=agent_mounts(folder, export),
            env=harness.env(pair),
            network=f"container:{meter}",
            command=agent_command,
        )
        outcome.fixture_commit = _commit_fixture(agent)
        _wait_for_meter(agent)
        if should_capture_first_handin(scenario):
            handin = FirstHandin(
                agent, outcome.fixture_commit, folder, exempt=_effective_exempt(scenario)
            )

        harness.install_arm(agent, arm)
        harness.check_arm(agent, arm)

        harness_started = time.monotonic()
        talk: Talk | None = None
        try:
            user = _conversation_user(scenario, ctx, folder, opening=opening)
            if user is not None:
                channel = harness.channel(pair, arm, folder)
                files_changed = None
                if scenario.stop_when_files_change_outside is not None:
                    files_changed = _project_changed(
                        agent, outcome.fixture_commit, scenario.stop_when_files_change_outside
                    )
                session = open_session(
                    agent, channel.argv(), workdir=WORKSPACE, stderr_path=folder / "harness.stderr"
                )
                talk = hold_conversation(
                    session,
                    channel,
                    opening,
                    user,
                    time_limit_seconds=scenario.time_limit_seconds,
                    stdout_path=folder / HARNESS_STDOUT,
                    # Only a user who answers from a sheet needs to hear the agent.
                    heard=(
                        (lambda: heard(harness.events(folder)))
                        if scenario.sheet is not None
                        else None
                    ),
                    files_changed=files_changed,
                    on_idle_pause=handin.on_idle_pause if handin is not None else None,
                )
                outcome.status, outcome.detail = outcome_of(talk)
                outcome.ended, outcome.turns = talk.ended, talk.turns
            else:
                try:
                    code, _ = exec_in(
                        agent,
                        harness.start_argv(pair, arm, opening),
                        workdir=WORKSPACE,
                        timeout=scenario.time_limit_seconds,
                        stdout_path=folder / HARNESS_STDOUT,
                        stderr_path=folder / "harness.stderr",
                    )
                except subprocess.TimeoutExpired:
                    outcome.status, outcome.ended = "timed_out", "time_limit"
                    outcome.detail = TIME_LIMIT_DETAIL
                else:
                    outcome.status = "completed" if code == 0 else "harness_error"
                    outcome.ended = "harness_exit"
                    if code != 0:
                        outcome.detail = f"the harness exited with code {code}"
        finally:
            outcome.harness_seconds = agent_seconds(time.monotonic() - harness_started, talk)
        if outcome.status == "completed":
            try:
                harness.check_arm(agent, arm)
            except SetupFailed as error:
                outcome.status = "setup_failed"
                outcome.detail = f"the arm no longer matched after the session: {error}"
    finally:
        # The meter holds the real key, so it is removed even if the steps before it fail. It is
        # stopped, not killed, so it first writes the lines of replies it is still reading.
        # A conversation's `docker exec` client ends when the agent container goes; it is
        # waited for so none is left behind.
        try:
            agent_removed = confirm_removed(agent)
            if session is not None:
                _end_session(session)
            stop(meter, METER_STOP_GRACE_S)
        finally:
            confirm_removed(meter)
    if handin is not None:
        if (
            outcome.status in ("completed", "timed_out")
            and handin.turn is None
            and handin.error is None
        ):
            if not agent_removed:
                handin.error = "agent container could not be verified stopped before fallback capture"
            else:
                fallback_err = archive_stopped_workspace(
                    harness.image(pair), folder / "workspace", folder
                )
                if fallback_err:
                    handin.error = fallback_err
        outcome.first_handin_turn = handin.turn
        outcome.first_handin_error = handin.error
        if handin.probe_notes:
            outcome.detail = _join_details(outcome.detail, "; ".join(handin.probe_notes))


def _read_harness_files(harness: Harness, folder: Path) -> tuple[NativeUsage | None, str]:
    """The harness's own usage, after writing transcript.md, and any problem in plain words.

    A harness file that cannot be read leaves the usage unknown or the transcript saying so;
    it never changes the run's status, since the meter's numbers do not depend on it.
    """
    problems: list[str] = []
    native: NativeUsage | None = None
    try:
        native = harness.native_usage(folder)
    except Exception as error:
        problems.append(f"the harness's own usage could not be read: {error}")
    try:
        transcript = harness.transcript_markdown(folder)
    except Exception as error:
        transcript = "# Transcript\n\nThe transcript could not be written.\n"
        problems.append(f"the transcript could not be written: {error}")
    (folder / "transcript.md").write_text(transcript)
    return native, _join_details(*problems)


def _join_details(*details: str) -> str:
    return "; ".join(d for d in details if d)


def remove_tree(folder: Path) -> None:
    """Remove a folder holding what an agent wrote, including folders it locked.

    Each real folder in the tree is first given owner read, write and search permission, top
    down, so it can be listed before the folders inside it are reached and emptied afterwards.
    Symbolic links are never followed, so nothing a link points to has its permissions changed
    or is removed.
    """
    folders = [folder]
    while folders:
        current = folders.pop()
        current.chmod(stat.S_IMODE(current.lstat().st_mode) | stat.S_IRWXU)
        with os.scandir(current) as entries:
            folders.extend(Path(e.path) for e in entries if e.is_dir(follow_symlinks=False))
    shutil.rmtree(folder)


def _retain_interrupted_spend(
    runs_root: Path, batch: str, folder: Path, prices: Mapping[str, Price]
) -> None:
    """Record known spend from an interrupted run folder before deleting it on rerun."""
    known = read_user_calls_spend(folder, prices)
    meter_path = folder / METER_LOG
    if meter_path.is_file():
        with meter_path.open(encoding="utf-8", errors="replace") as log:
            for line in log:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict) or not is_call(record):
                    continue
                status = record.get("status")
                model_name = record.get("model")
                price = lookup_price(model_name, prices) if isinstance(model_name, str) else None
                if (
                    status is not None
                    and status < 400
                    and record.get("usage") is not None
                    and price is not None
                ):
                    try:
                        known += spend_usd(call_usage(record), price)
                    except (KeyError, TypeError, ValueError):
                        continue
    if known > 0:
        batch_folder = runs_root / batch
        batch_folder.mkdir(parents=True, exist_ok=True)
        rel = str(folder.relative_to(runs_root)) if folder.is_relative_to(runs_root) else str(folder)
        entry = json.dumps({"folder": rel, "spend_usd": known}) + "\n"
        with _PRIOR_SPEND_LOCK, (batch_folder / PRIOR_SPEND_LOG).open("a", encoding="utf-8") as f:
            f.write(entry)
            f.flush()


def read_prior_spend(batch_folder: Path) -> float:
    """Spend retained from interrupted run folders that were cleared before rerun."""
    path = batch_folder / PRIOR_SPEND_LOG
    if not path.is_file():
        return 0.0
    total = 0.0
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and isinstance(entry.get("spend_usd"), int | float):
                total += float(entry["spend_usd"])
    return total


def run_one(planned: PlannedRun, ctx: RunContext) -> RunRecord:
    folder = planned.folder(ctx.runs_root)
    if folder.exists() and not (folder / RECORD_FILE).exists():
        _retain_interrupted_spend(ctx.runs_root, planned.batch, folder, ctx.prices)
        remove_tree(folder)
    folder.mkdir(parents=True)
    # Created here, since the meter writes no log until the first request.
    (folder / METER_LOG).touch()
    started = _now()
    started_clock = time.monotonic()

    outcome = SessionOutcome()
    totals: MeterTotals | None = None
    spend: float | None = None
    native: NativeUsage | None = None
    harness: Harness | None = None
    diff_detail = ""
    accounting_detail = ""
    harness_detail = ""
    try:
        harness = get_harness(planned.pair.harness)
        _prepare_folder(planned, folder)
        _run_session(planned, ctx, harness, folder, outcome)
    except SetupFailed as error:
        outcome.status, outcome.ended, outcome.detail = "setup_failed", "broke", str(error)
    except Exception as error:
        outcome.status, outcome.ended, outcome.detail = "infra_error", "broke", str(error)

    if harness is not None and outcome.fixture_commit is not None:
        diff_detail = _write_workspace_diff(
            harness.image(planned.pair),
            folder,
            outcome.fixture_commit,
            _effective_exempt(planned.scenario),
        )

    try:
        totals = read_meter_log(folder / METER_LOG)
        spend, _ = total_spend(totals, ctx.prices)
        if totals.caller_closed_calls:
            accounting_detail = CALLER_CLOSED_DETAIL.format(totals.caller_closed_calls)
        # A model with no price is left for the readout to report: it prices the meter log
        # with its own table, in which a price added later makes the run's spend known.
        accounting_detail = _join_details(
            accounting_detail, unknown_spend_detail([], totals.unknown_usage_calls, ctx.prices_id)
        )
        non_token = totals.non_token_billable_calls > 0
        if harness is not None:
            native, harness_detail = _read_harness_files(harness, folder)
            if not non_token and totals.calls > 0:
                try:
                    non_token = any(
                        e.name in ("web_search", "WebSearch", "WebFetch")
                        for e in harness.events(folder)
                    )
                except Exception:
                    pass
        if non_token:
            accounting_detail = _join_details(accounting_detail, NON_TOKEN_BILLABLE_NOTE)
        if harness is not None and not planned.arm.has_superpowers:
            try:
                leaked = opened_skills(
                    harness.events(folder), include_subagents=True, first_turn_only=False
                )
            except Exception:
                leaked = set()
            if leaked:
                outcome.detail = _join_details(
                    outcome.detail,
                    f"none arm opened Superpowers skill(s): {', '.join(sorted(leaked))}",
                )
        if (
            outcome.status == "completed"
            and planned.pair.harness != "stub"
            and (totals.calls == 0 or totals.rejected_calls == totals.calls)
        ):
            outcome.status = "harness_error"
            msg = (
                "the harness exited without making a model call"
                if totals.calls == 0
                else "every model call was rejected"
            )
            outcome.detail = _join_details(outcome.detail, msg)
    except Exception as error:
        outcome.status, outcome.ended = "infra_error", "broke"
        accounting_detail = str(error)

    record = RunRecord(
        batch=planned.batch,
        scenario=planned.scenario.name,
        scenario_hash=planned.scenario_folder_hash,
        arm=planned.arm.name,
        superpowers_commit=planned.arm.superpowers_commit,
        harness=planned.pair.harness,
        cli_version=planned.pair.cli_version,
        model=planned.pair.model,
        effort=planned.pair.effort,
        repeat=planned.repeat,
        status=outcome.status,
        ended=outcome.ended,
        started=started,
        ended_at=_now(),
        wall_seconds=time.monotonic() - started_clock,
        harness_seconds=outcome.harness_seconds,
        turns=outcome.turns,
        model_calls=totals.calls if totals else 0,
        unknown_usage_calls=totals.unknown_usage_calls if totals else 0,
        rejected_calls=totals.rejected_calls if totals else 0,
        tokens=totals.tokens.as_dict() if totals else None,
        subagent_tokens=(
            totals.subagent_tokens.as_dict()
            if totals and harness is not None and harness.marks_subagents
            else None
        ),
        native_tokens=native.tokens.as_dict() if native else None,
        spend_usd=spend,
        native_spend_usd=native.spend_usd if native else None,
        prices_id=ctx.prices_id,
        meter_minus_native_tokens=(
            totals.tokens.total - native.tokens.total if totals and native else None
        ),
        detail=_join_details(outcome.detail, diff_detail, accounting_detail, harness_detail),
        first_handin_turn=outcome.first_handin_turn,
        first_handin_error=outcome.first_handin_error,
        peak_concurrent_calls=totals.peak_concurrent_calls if totals else None,
        provider=planned.pair.effective_provider if planned.pair.provider is not None or planned.pair.harness != "pi" else None,
        superpowers_worktree=outcome.worktree_pin,
        model_seconds=totals.model_seconds if totals else None,
    )
    write_record(folder, record)
    return record

import dataclasses
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from testbench.batch import Arm, Batch, Pair, PlannedRun, planned_runs
from testbench.docker import exec_in, remove, run_detached
from testbench.record import RunRecord, write_record
from testbench.run import agent_mounts, materialize_superpowers
from testbench.scenario import Scenario, load_scenario
from testbench.usage import Price

SUPPLIED_PLAN = Path("scenarios/execute-supplied-plan")
REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_ROOT = REPO_ROOT / "scenarios"
# A Superpowers checkout or bare clone; TESTBENCH_SUPERPOWERS_REPO points elsewhere, as on the
# appliance.
SUPERPOWERS_REPO = Path(os.environ.get("TESTBENCH_SUPERPOWERS_REPO", REPO_ROOT / "../superpowers"))
V7_0_2 = Arm(name="v7.0.2", superpowers_commit="22f0b463e7a5e579904dd6211a520321035526f7")
NONE_ARM = Arm(name="none", superpowers_commit=None)

InChecksImage = Callable[..., subprocess.CompletedProcess[str]]
StartAgent = Callable[[str, dict[str, str], Path | None], str]


def workspace_state(container: str) -> str:
    """Every path under /work with its size, modification time and mode, to compare later."""
    code, listing = exec_in(
        container, ["sh", "-c", "find /work -exec stat -c '%n %s %.9Y %a' {} + | sort"]
    )
    assert code == 0
    return listing


def exit_code(container: str) -> str:
    """The exit code of a container that has stopped; 137 means it was killed."""
    return subprocess.run(["docker", "inspect", "--format", "{{.State.ExitCode}}", container],
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture(scope="session")
def v7_export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The files of the v7.0.2 commit, exported once; skips when the repository is absent."""
    if not SUPERPOWERS_REPO.is_dir():
        pytest.skip(f"the Superpowers repository is not at {SUPERPOWERS_REPO}")
    cache = tmp_path_factory.mktemp("superpowers-cache")
    assert V7_0_2.superpowers_commit is not None
    return materialize_superpowers(V7_0_2.superpowers_commit, SUPERPOWERS_REPO, cache)


@pytest.fixture
def start_agent(tmp_path: Path) -> Iterator[StartAgent]:
    """Start fresh agent containers with no network, each with an empty run folder.

    Call it with the image, the harness's environment and, if wanted, an export to mount at
    /opt/superpowers. Every container it started is removed at the end of the test.
    """
    started: list[str] = []

    def start(image: str, env: dict[str, str], export: Path | None) -> str:
        name = f"tb-test-{uuid4().hex[:8]}"
        folder = tmp_path / name
        (folder / "native").mkdir(parents=True)
        (folder / "workspace").mkdir()
        started.append(name)
        return run_detached(
            image, name=name, mounts=agent_mounts(folder, export), env=env, network="none"
        )

    try:
        yield start
    finally:
        for name in started:
            remove(name)


@pytest.fixture
def in_checks_image() -> InChecksImage:
    """Run a command in the checks image with a workspace at /work and a scenario's checks, by
    default the supplied plan's, at /checks."""
    def run(workspace: Path, *command: str,
            scenario: Path = SUPPLIED_PLAN) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "--user", "1001:1001",
             "-e", "HOME=/tmp", "-e", "npm_config_cache=/tmp/.npm",
             "-v", f"{workspace}:/work", "-v", f"{scenario.resolve()}/checks:/checks:ro",
             "-w", "/work", "node:22-bookworm-slim", *command],
            capture_output=True, text=True, check=True)
    return run


@pytest.fixture
def run_folder_with_reference_solution(tmp_path, in_checks_image) -> Path:
    """A run folder whose workspace is the fixture with the reference solution applied.

    The solution is applied inside the checks image, since the host may have no Node.
    """
    folder = tmp_path / "run"
    shutil.copytree(SUPPLIED_PLAN / "fixture", folder / "workspace")
    in_checks_image(folder / "workspace", "sh", "/checks/controls/reference.sh")
    return folder


@pytest.fixture
def run_folder_with(tmp_path) -> Callable[[Path, dict[str, str]], Path]:
    """Make run folders whose workspace is a scenario's fixture plus the given files.

    Call it with the scenario's path and a mapping of workspace-relative paths to file text.
    """
    count = 0

    def make(scenario_path: Path, files: dict[str, str]) -> Path:
        nonlocal count
        count += 1
        folder = tmp_path / f"run-{count}"
        shutil.copytree(scenario_path / "fixture", folder / "workspace")
        for relative, text in files.items():
            path = folder / "workspace" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return folder
    return make


@pytest.fixture
def supplied_plan_scenario() -> Scenario:
    return load_scenario(SUPPLIED_PLAN)


# Run folders as a finished batch leaves them, for the readout and the noise report.

PRICES_ID = "test-prices"
# Ten dollars per million output tokens, so a call with N output tokens costs N / 100,000.
PRICES = {"gpt-6.1-sol": Price(2.0, 0.10, 2.5, 10.0), "gpt-6-astra": Price(10.0, 1.0, 12.5, 50.0)}
OUTPUT_TOKENS_PER_DOLLAR = 100_000
FIRST_ARM_SECONDS = [46, 50, 52, 60, 63]


def line(**overrides: Any) -> dict[str, Any]:
    """One meter log line in the proxy's format, defaulting to an OpenAI call."""
    record: dict[str, Any] = {
        "t_start": 100.0,
        "t_first_byte": 100.5,
        "t_end": 102.0,
        "method": "POST",
        "path": "/v1/responses",
        "status": 200,
        "provider": "openai",
        "model": "gpt-6.1-sol",
        "response_id": "r1",
        "usage": None,
        "subagent": False,
        "thread": "T-main",
        "parent_thread": None,
        "error": None,
    }
    record.update(overrides)
    return record


def write_log(path: Path, *records: dict[str, Any]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


def make_record(planned: PlannedRun, **fields: object) -> RunRecord:
    record = RunRecord(
        batch=planned.batch,
        scenario=planned.scenario.name,
        scenario_hash=planned.scenario.content_hash,
        arm=planned.arm.name,
        superpowers_commit=planned.arm.superpowers_commit,
        harness=planned.pair.harness,
        cli_version=planned.pair.cli_version,
        model=planned.pair.model,
        effort=planned.pair.effort,
        repeat=planned.repeat,
        status="completed",
        ended="harness_exit",
        started="2026-11-09T12:00:00Z",
        ended_at="2026-11-09T12:01:00Z",
        wall_seconds=60.0,
        harness_seconds=50.0,
        turns=1,
        model_calls=3,
        unknown_usage_calls=0,
        rejected_calls=0,
        tokens={"uncached_input": 100, "cache_read": 2000, "cache_write": 300, "output": 4000},
        subagent_tokens=None,
        native_tokens=None,
        spend_usd=0.10,
        native_spend_usd=None,
        prices_id="test-prices",
        meter_minus_native_tokens=None,
        detail="",
    )
    return dataclasses.replace(record, **fields)  # type: ignore[arg-type]


def priced_call(spend: float, model: str = "gpt-6.1-sol") -> dict[str, object]:
    """A meter log line for one call of `model` whose output costs `spend` at gpt-6.1-sol's
    price in PRICES."""
    output = round(spend * OUTPUT_TOKENS_PER_DOLLAR)
    return line(model=model, usage={"input_tokens": 0, "output_tokens": output})


def tool_use(name: str, tool_input: object, parent: str | None = None) -> str:
    """One assistant line of a Claude Code stream-json stream holding a single tool call."""
    block = {"type": "tool_use", "id": "t1", "name": name, "input": tool_input}
    line = {"type": "assistant", "message": {"content": [block]}, "parent_tool_use_id": parent}
    return json.dumps(line) + "\n"


def text(words: str, parent: str | None = None) -> str:
    """One assistant line of a Claude Code stream-json stream holding a single text block."""
    block = {"type": "text", "text": words}
    line = {"type": "assistant", "message": {"content": [block]}, "parent_tool_use_id": parent}
    return json.dumps(line) + "\n"


def user_line(words: object) -> str:
    """One user line, as the conversation loop saves it."""
    return json.dumps({"type": "testbench.user", "text": words}) + "\n"


def save(runs_root: Path, planned: PlannedRun, *, spend: float = 0.10,
         calls: list[dict[str, object]] | None = None, **fields: object) -> Path:
    """A run folder with a record and a meter log: by default one call that costs `spend`,
    which is also the record's own spend."""
    folder = planned.folder(runs_root)
    folder.mkdir(parents=True)
    fields.setdefault("spend_usd", spend)
    write_record(folder, make_record(planned, **fields))
    write_log(folder / "meter.jsonl", *(calls if calls is not None else [priced_call(spend)]))
    return folder


def save_grade(folder: Path, status: str, passed: int | None, total: int | None,
               detail: str) -> None:
    """A grade.json in the shape `grade_run` writes."""
    grades = folder / "grades/checks"
    grades.mkdir(parents=True)
    score = passed / total if passed is not None and total else None
    grade = {"status": status, "passed": passed, "total": total, "score": score,
             "detail": detail}
    (grades / "grade.json").write_text(json.dumps(grade, indent=2) + "\n")


def save_graded(runs_root: Path, planned: Sequence[PlannedRun], seconds: Sequence[int],
                passed: Sequence[int], **fields: object) -> None:
    """One completed run per planned run, with its harness seconds and checks passed of 51."""
    for run, run_seconds, run_passed in zip(planned, seconds, passed, strict=True):
        folder = save(runs_root, run, harness_seconds=float(run_seconds), **fields)
        save_grade(folder, "graded", run_passed, 51, f"{run_passed} of 51 checks passed")


def runs_of(batch: Batch, arm_name: str) -> list[PlannedRun]:
    return [p for p in planned_runs(batch) if p.arm.name == arm_name]


@pytest.fixture
def batch() -> Batch:
    return Batch(
        name="readout-test",
        repeats=3,
        parallel=1,
        spend_cap_usd=10.0,
        scenarios=(load_scenario(SCENARIOS_ROOT / "execute-supplied-plan"),),
        arms=(Arm("v7.0.2", "22f0b463e7a5e579904dd6211a520321035526f7"), Arm("none", None)),
        pairs=(Pair("codex", "0.166.0", "gpt-6.1-sol", "high"),),
    )


@pytest.fixture
def runs_root_with_records(batch, tmp_path) -> Path:
    runs_root = tmp_path / "runs"
    first = zip(runs_of(batch, "v7.0.2"), [0.07, 0.08, 0.11], [3900, 4000, 4900], [46, 52, 63],
                [48, 51, 51], strict=True)
    for planned, spend, output, seconds, passed in first:
        tokens = {"uncached_input": 100, "cache_read": 2000, "cache_write": 300, "output": output}
        folder = save(runs_root, planned, spend=spend, tokens=tokens,
                      harness_seconds=float(seconds))
        save_grade(folder, "graded", passed, 51, f"{passed} of 51 checks passed")
    second = zip(runs_of(batch, "none"), [0.38, 0.55, 0.68], [15600, 21900, 27600],
                 [153, 211, 257], strict=True)
    for planned, spend, output, seconds in second:
        tokens = {"uncached_input": 100, "cache_read": 2000, "cache_write": 300, "output": output}
        save(runs_root, planned, spend=spend, tokens=tokens, harness_seconds=float(seconds))
    return runs_root


# A fact sheet for a stand-in user: a purpose fact and a detail that speak up if contradicted,
# a detail that does not, and a preference.
SHEET_TOML = """\
person = "A nurse on night shifts."
max_replies = 2

[[fact]]
id = "why"
says = "It's for me."
about = "Why they want it."
kind = "purpose"
comes_out = "when asked or contradicted"

[[fact]]
id = "device"
says = "My phone."
about = "Which device."
kind = "detail"
comes_out = "when asked"

[[fact]]
id = "size"
says = "Keep it small."
about = "How big."
kind = "detail"
comes_out = "when asked or contradicted"

[[preference]]
id = "look"
about = "How it looks."
says = "Plain."
"""


def with_sheet(scenario: Scenario, sheet: str = SHEET_TOML) -> Scenario:
    """The scenario with a user who answers from `sheet`."""
    (scenario.path / "user.toml").write_text(sheet)
    return load_scenario(scenario.path)


# The `look` of a user log line that has no "look" key, as a line from a user that never looks.
NO_LOOK_KEY = object()


def user_log_line(kind: str, said: str | None, lines: Sequence[str] = (),
                  corrected: Sequence[str] = (), spend_usd: float = 0.01,
                  answer: object = None, look: object = NO_LOOK_KEY,
                  design: object = NO_LOOK_KEY) -> dict[str, object]:
    """One line of a user log, as `SheetUser.reply` writes it, with `look` and `design` when
    given."""
    line: dict[str, object] = {
        "heard": "...", "answer": answer, "kind": kind, "lines": list(lines),
        "corrected": list(corrected), "said": said, "calls": [], "spend_usd": spend_usd,
        "seconds": 1.0}
    if look is not NO_LOOK_KEY:
        line["look"] = look
    if design is not NO_LOOK_KEY:
        line["design"] = design
    return line


def look_found(against: dict[str, list[str]]) -> dict[str, object]:
    """A look at the project's files that found `against`."""
    return {"wording": "w", "files": ["src/App.jsx", "src/main.jsx"], "answer": {"conflicts": []},
            "against": against, "again": {}, "more_files": 0}


def design_found(against: dict[str, str]) -> dict[str, object]:
    """A design read that found `against`."""
    return {"wording": "dw", "files": ["docs/superpowers/specs/design.md"],
            "answer": {"conflicts": []}, "against": against, "again": {}, "truncated": False}


def write_user_log(run_folder: Path, *lines: dict[str, object]) -> None:
    (run_folder / "user.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))


MESSAGES_USAGE = {
    "input_tokens": 288,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0,
    "output_tokens": 29,
}


def message(stop: str = "end_turn", content: list[dict[str, str]] | None = None,
            usage: object = MESSAGES_USAGE, text: str = "hello") -> dict[str, object]:
    """A Messages API answer: by default, one that ended its turn with `text`."""
    if content is None:
        content = [{"type": "text", "text": text}]
    return {"type": "message", "stop_reason": stop, "content": content, "usage": usage}


@dataclasses.dataclass
class SeenRequest:
    path: str
    headers: dict[str, str]
    body: Any


class MessagesServer:
    """A scripted Messages API on 127.0.0.1 in the test process. Each request is answered,
    after `seconds`, with the next queued (status, body), a str body sent as it is and anything
    else as JSON; `cut_short` answers in a row promise more bytes than they send. Each request's
    path, headers and JSON body are recorded."""

    def __init__(self) -> None:
        self.answers: list[tuple[int, object]] = []
        self.requests: list[SeenRequest] = []
        self.seconds = 0.0
        self.cut_short = 0
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler_class())
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01},
                         daemon=True).start()

    def answer(self, status: int, body: object) -> None:
        self.answers.append((status, body))

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                headers = {name.lower(): value for name, value in self.headers.items()}
                server.requests.append(SeenRequest(self.path, headers, json.loads(raw)))
                status, body = server.answers.pop(0)
                data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
                time.sleep(server.seconds)
                promised = len(data)
                if server.cut_short:
                    server.cut_short -= 1
                    promised += 100
                    self.close_connection = True
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(promised))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    # The caller stopped waiting, as a test of a timeout means it to.
                    pass

        return Handler


@pytest.fixture
def messages_server() -> Iterator[MessagesServer]:
    server = MessagesServer()
    yield server
    server.stop()

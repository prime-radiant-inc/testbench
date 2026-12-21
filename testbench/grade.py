"""Grading a run with its scenario's hidden checks.

The checks run in the scenario's checks image, in a fresh container, with the run's workspace
mounted read-only at `/work`, so nothing they do changes what the agent left and the host never
walks the files the agent wrote. The container has no network unless the scenario's checks ask
for it, which is for checks that must install what the agent's project declares. Checks that
need to write copy what they need to a temporary folder in their container first. The checks
print their result as JSON on the last line of standard output: `{"passed": n, "total": m}`.
"""

import json
import subprocess
import tarfile
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Literal, TypeGuard

from testbench.docker import run_once
from testbench.handin import FIRST_HANDIN_TAR
from testbench.record import read_record
from testbench.scenario import Scenario

CHECKS_TIMEOUT_S = 300
CHECKS_ENV = {
    "HOME": "/tmp",
    "npm_config_cache": "/tmp/.npm",
    "GOTOOLCHAIN": "local",
    "GOPROXY": "file:///opt/goproxy,off",
    "GOSUMDB": "off",
    "GOCACHE": "/tmp/go-build",
    "GOPATH": "/tmp/go",
}
# The Docker networks the checks' container joins: none, or Docker's default bridge.
CHECKS_WITHOUT_NETWORK = "none"
CHECKS_WITH_NETWORK = "bridge"
GRADE_FOLDER = Path("grades/checks")
FIRST_GRADE_FOLDER = Path("grades/first_handin")
PREVIEW_FILE = "preview.txt"
MAX_PREVIEW_BYTES = 65_536
PREVIEW_TRUNCATED_SUFFIX = "\n...(truncated)\n"

GradeStatus = Literal["graded", "could_not_grade", "no_checks"]


@dataclass(frozen=True)
class Grade:
    status: GradeStatus
    passed: int | None
    total: int | None
    score: float | None
    detail: str


def _could_not_grade(detail: str) -> Grade:
    return Grade("could_not_grade", None, None, None, detail)


def _is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _parse_checks_result(stdout: str, exit_code: int) -> tuple[Grade, str | None]:
    """Read the checks' result and optional preview from the last line of standard output."""
    if exit_code != 0:
        return _could_not_grade(f"the checks exited with code {exit_code}"), None
    lines = stdout.strip().splitlines()
    try:
        result = json.loads(lines[-1]) if lines else None
    except json.JSONDecodeError:
        result = None
    if not isinstance(result, dict):
        return _could_not_grade("the last line of the checks' output is not a JSON object"), None
    passed, total = result.get("passed"), result.get("total")
    if not (_is_count(passed) and _is_count(total)):
        return _could_not_grade(
            "the checks' result does not give passed and total as whole numbers of zero or more"
        ), None
    if total == 0:
        return _could_not_grade("the checks report a total of zero"), None
    if passed > total:
        return _could_not_grade(f"the checks report {passed} passed out of only {total}"), None
    raw_preview = result.get("preview")
    preview = raw_preview if isinstance(raw_preview, str) and raw_preview else None
    return Grade("graded", passed, total, passed / total, f"{passed} of {total} checks passed"), preview


def parse_checks_output(stdout: str, exit_code: int) -> Grade:
    """Read the checks' result from the last line of their standard output."""
    return _parse_checks_result(stdout, exit_code)[0]


def _truncate_utf8(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    suffix = PREVIEW_TRUNCATED_SUFFIX.encode("utf-8")
    head = raw[: max(0, max_bytes - len(suffix))]
    return head.decode("utf-8", errors="ignore") + PREVIEW_TRUNCATED_SUFFIX


def _as_text(output: str | bytes | None) -> str:
    if isinstance(output, bytes):
        return output.decode(errors="replace")
    return output or ""


def _combined_output(stdout: str, stderr: str) -> str:
    if not stdout and not stderr:
        return ""
    return f"--- standard output ---\n{stdout}\n--- standard error ---\n{stderr}"


def _run_checks(
    workspace: Path, scenario: Scenario, *, phase: str = "final"
) -> tuple[Grade, str, str | None]:
    """Run the checks on the workspace, mounted read-only; return grade, output, and preview."""
    assert scenario.checks_image is not None
    checks_env = {**CHECKS_ENV, "TESTBENCH_GRADE_PHASE": phase}
    try:
        result = run_once(
            scenario.checks_image,
            ["env", *(f"{name}={value}" for name, value in checks_env.items()),
             *scenario.checks_command],
            mounts=[
                (workspace.resolve(), "/work", "ro"),
                ((scenario.path / "checks").resolve(), "/checks", "ro"),
            ],
            env={},
            network=CHECKS_WITH_NETWORK if scenario.checks_network else CHECKS_WITHOUT_NETWORK,
            timeout=CHECKS_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as error:
        output = _combined_output(_as_text(error.stdout), _as_text(error.stderr))
        return _could_not_grade(
            f"the checks did not finish within the {CHECKS_TIMEOUT_S}-second time limit"
        ), output, None
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
        return _could_not_grade(f"the checks could not run: {error}"), "", None
    output = _combined_output(result.stdout, result.stderr)
    grade, preview = _parse_checks_result(result.stdout, result.returncode)
    return grade, output, preview


def _write_grade(run_folder: Path, folder: Path, grade: Grade, output: str) -> Grade:
    dest = run_folder / folder
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "grade.json").write_text(json.dumps(asdict(grade), indent=2) + "\n")
    (dest / "output.txt").write_text(output)
    return grade


def read_grade(run_folder: Path, folder: Path = GRADE_FOLDER) -> Grade | None:
    path = run_folder / folder / "grade.json"
    if not path.is_file():
        return None
    return Grade(**json.loads(path.read_text()))


def read_first_grade(run_folder: Path) -> Grade | None:
    return read_grade(run_folder, FIRST_GRADE_FOLDER)


def _safe_relative(path: PurePosixPath) -> bool:
    return not path.is_absolute() and ".." not in path.parts


def _safe_symlink_target(member_name: PurePosixPath, target: str) -> bool:
    if not target or target.startswith("/"):
        return False
    base = member_name.parent.parts
    resolved = [*base]
    for part in PurePosixPath(target).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not resolved:
                return False
            resolved.pop()
        else:
            resolved.append(part)
    return True


def validate_tar_members(tar: tarfile.TarFile) -> None:
    """Reject unsafe archive entries (absolute paths, `..`, devices/fifos, escaping links)."""
    for member in tar.getmembers():
        path = PurePosixPath(member.name)
        if not _safe_relative(path):
            raise ValueError(f"unsafe member path {member.name!r}")
        if member.ischr() or member.isblk() or member.isfifo() or member.isdev():
            raise ValueError(f"unsupported special file {member.name!r}")
        if member.issym():
            if not _safe_symlink_target(path, member.linkname):
                raise ValueError(f"escaping symlink {member.name!r} -> {member.linkname!r}")
        elif member.islnk():
            if not _safe_relative(PurePosixPath(member.linkname)):
                raise ValueError(f"unsafe hardlink {member.name!r} -> {member.linkname!r}")
        elif not (member.isreg() or member.isdir()):
            raise ValueError(f"unsupported tar entry type for {member.name!r}")


def _grade_first_handin(run_folder: Path, scenario: Scenario) -> None:
    record = read_record(run_folder)
    if record is not None and record.first_handin_error:
        _write_grade(
            run_folder, FIRST_GRADE_FOLDER, _could_not_grade(record.first_handin_error), ""
        )
        return
    tar_path = run_folder / FIRST_HANDIN_TAR
    if not tar_path.is_file():
        return
    if not (scenario.path / "checks").is_dir():
        _write_grade(
            run_folder,
            FIRST_GRADE_FOLDER,
            _could_not_grade("the scenario names a checks image but has no checks/"),
            "",
        )
        return
    try:
        with tarfile.open(tar_path) as tar:
            validate_tar_members(tar)
            with tempfile.TemporaryDirectory() as tmpdir:
                tar.extractall(tmpdir, filter="data")
                grade, output, _ = _run_checks(Path(tmpdir), scenario, phase="first_handin")
    except (ValueError, tarfile.TarError, OSError) as error:
        grade, output = _could_not_grade(f"invalid first-hand-in archive: {error}"), ""
    _write_grade(run_folder, FIRST_GRADE_FOLDER, grade, output)


def grade_run(run_folder: Path, scenario: Scenario) -> Grade:
    """Grade a run's workspace (and first hand-in when present) with the scenario's hidden checks."""
    if scenario.checks_image is None:
        return Grade("no_checks", None, None, None, "the scenario has no hidden checks")
    workspace = run_folder / "workspace"
    preview: str | None = None
    if not workspace.is_dir():
        grade, output = _could_not_grade("the run folder has no workspace to grade"), ""
    elif not (scenario.path / "checks").is_dir():
        grade, output = _could_not_grade("the scenario names a checks image but has no checks/"), ""
    else:
        grade, output, preview = _run_checks(workspace, scenario, phase="final")
    _write_grade(run_folder, GRADE_FOLDER, grade, output)
    preview_path = run_folder / PREVIEW_FILE
    if grade.status == "graded" and preview:
        preview_path.write_text(_truncate_utf8(preview, MAX_PREVIEW_BYTES), encoding="utf-8")
    elif preview_path.is_file() or preview_path.is_symlink():
        preview_path.unlink()
    _grade_first_handin(run_folder, scenario)
    return grade

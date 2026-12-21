import json
import os
from pathlib import Path

import pytest

import testbench.grade
from testbench.grade import grade_run, parse_checks_output
from testbench.scenario import Scenario, load_scenario

CHECKS_IMAGE = "node:22-bookworm-slim"


def make_scenario(root: Path, checks: str = "", network: bool = False) -> Scenario:
    """A scenario whose checks, if given, are this shell script run in the checks image, with
    `network = true` in its `[checks]` table when `network` is set."""
    folder = root / "scenario"
    folder.mkdir(parents=True)
    toml = 'probes = "x"\ntime_limit_seconds = 60\n'
    if checks:
        toml += f"[checks]\nimage = {json.dumps(CHECKS_IMAGE)}\n"
        toml += f"command = {json.dumps(['sh', '-c', checks])}\n"
        if network:
            toml += "network = true\n"
        (folder / "checks").mkdir()
    (folder / "scenario.toml").write_text(toml)
    (folder / "opening.md").write_text("Do it.\n")
    return load_scenario(folder)


def make_run_folder(root: Path) -> Path:
    folder = root / "run"
    (folder / "workspace").mkdir(parents=True)
    (folder / "workspace/README.md").write_text("built\n")
    return folder


def saved_grade(run_folder: Path) -> dict[str, object]:
    return json.loads((run_folder / "grades/checks/grade.json").read_text())


def saved_output(run_folder: Path) -> str:
    return (run_folder / "grades/checks/output.txt").read_text()


@pytest.fixture
def scenario_without_checks(tmp_path) -> Scenario:
    return make_scenario(tmp_path / "s")


TreeState = dict[str, tuple[int, int, int, str]]
GRADE_FILES = ("grades", "grades/checks", "grades/checks/grade.json", "grades/checks/output.txt")


def tree_state(root: Path) -> TreeState:
    """Every entry under `root`, links not followed, with its mode, size, modification time and
    link target, to compare later."""
    state: TreeState = {}
    for folder, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(folder) / name
            info = path.lstat()
            target = os.readlink(path) if path.is_symlink() else ""
            state[str(path.relative_to(root))] = (
                info.st_mode, info.st_size, info.st_mtime_ns, target
            )
    return state


def assert_only_grade_files_written(root: Path, run_folder: Path, before: TreeState) -> None:
    """Since `before`, the only entries added or changed under `root` are the run folder's
    grades/checks/ files (and the run folder itself, which gained grades/)."""
    run = str(run_folder.relative_to(root))
    grade_files = {f"{run}/{name}" for name in GRADE_FILES}
    after = tree_state(root)
    assert grade_files <= after.keys()
    assert {k: v for k, v in after.items() if k not in grade_files and k != run} == {
        k: v for k, v in before.items() if k != run
    }


def test_last_line_json_is_the_grade():
    g = parse_checks_output('noise\n{"passed": 40, "total": 51}\n', 0)
    assert (g.status, g.passed, g.total) == ("graded", 40, 51) and g.score == pytest.approx(40 / 51)


def test_nonzero_exit_is_could_not_grade():
    assert parse_checks_output('{"passed": 1, "total": 2}\n', 2).status == "could_not_grade"


def test_garbage_output_is_could_not_grade():
    g = parse_checks_output("Traceback ...\n", 0)
    assert g.status == "could_not_grade" and g.score is None


def test_passed_above_total_is_could_not_grade():
    assert parse_checks_output('{"passed": 3, "total": 2}\n', 0).status == "could_not_grade"


@pytest.mark.parametrize("stdout", [
    "",
    "[1, 2]\n",
    '{"passed": "1", "total": 2}\n',
    '{"passed": true, "total": 2}\n',
    '{"passed": -1, "total": 2}\n',
    '{"passed": 0, "total": 0}\n',
    '{"passed": 1}\n',
])
def test_malformed_result_is_could_not_grade(stdout):
    g = parse_checks_output(stdout, 0)
    assert (g.status, g.passed, g.total, g.score) == ("could_not_grade", None, None, None)
    assert g.detail


@pytest.mark.docker
def test_grade_run_writes_grade_json(run_folder_with_reference_solution, supplied_plan_scenario):
    g = grade_run(run_folder_with_reference_solution, supplied_plan_scenario)
    assert (g.status, g.passed, g.total) == ("graded", 51, 51)
    saved = json.loads((run_folder_with_reference_solution / "grades/checks/grade.json").read_text())
    assert saved["passed"] == 51 and saved["status"] == "graded"


def test_scenario_without_checks_is_no_checks(tmp_path, scenario_without_checks):
    assert grade_run(tmp_path, scenario_without_checks).status == "no_checks"


def test_no_checks_writes_nothing(tmp_path, scenario_without_checks):
    run_folder = make_run_folder(tmp_path)
    assert grade_run(run_folder, scenario_without_checks).status == "no_checks"
    assert not (run_folder / "grades").exists()


def test_missing_workspace_is_could_not_grade_and_still_writes_files(tmp_path):
    scenario = make_scenario(tmp_path, checks="echo never")
    run_folder = tmp_path / "run"
    run_folder.mkdir()
    g = grade_run(run_folder, scenario)
    assert g.status == "could_not_grade" and "workspace" in g.detail
    assert saved_grade(run_folder) == {"status": "could_not_grade", "passed": None,
                                       "total": None, "score": None, "detail": g.detail}
    assert saved_output(run_folder) == ""


def test_grading_again_replaces_the_earlier_files(tmp_path):
    scenario = make_scenario(tmp_path, checks="echo never")
    run_folder = tmp_path / "run"
    (run_folder / "grades/checks").mkdir(parents=True)
    (run_folder / "grades/checks/grade.json").write_text('{"status": "graded"}')
    (run_folder / "grades/checks/output.txt").write_text("stale")
    grade_run(run_folder, scenario)
    assert saved_grade(run_folder)["status"] == "could_not_grade"
    assert "stale" not in saved_output(run_folder)


def test_docker_failing_to_run_is_could_not_grade(tmp_path, monkeypatch):
    scenario = make_scenario(tmp_path, checks="echo never")
    run_folder = make_run_folder(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "no-docker-here"))
    before = tree_state(tmp_path)
    g = grade_run(run_folder, scenario)
    assert g.status == "could_not_grade" and "could not run" in g.detail
    assert saved_grade(run_folder)["status"] == "could_not_grade"
    assert_only_grade_files_written(tmp_path, run_folder, before)


@pytest.mark.docker
def test_checks_see_the_workspace_and_settings(tmp_path):
    scenario = make_scenario(tmp_path, checks=(
        'cat /work/README.md; echo "home=$HOME cache=$npm_config_cache uid=$(id -u)"; '
        "touch /checks/x 2>/dev/null || echo checks-read-only; "
        "getent hosts example.com || echo no-network; "
        'echo \'{"passed": 1, "total": 2}\''))
    run_folder = make_run_folder(tmp_path)
    before = tree_state(tmp_path)
    g = grade_run(run_folder, scenario)
    assert (g.status, g.passed, g.total, g.score) == ("graded", 1, 2, 0.5)
    output = saved_output(run_folder)
    assert "built\n" in output
    assert "home=/tmp cache=/tmp/.npm uid=1001" in output
    assert "checks-read-only" in output and "no-network" in output
    assert saved_grade(run_folder) == {"status": "graded", "passed": 1, "total": 2,
                                       "score": 0.5, "detail": g.detail}
    assert_only_grade_files_written(tmp_path, run_folder, before)


@pytest.mark.docker
def test_checks_have_the_network_only_when_the_scenario_asks(tmp_path):
    lists_interfaces = "ls /sys/class/net; echo '{\"passed\": 1, \"total\": 1}'"
    interfaces = {}
    for network in (False, True):
        root = tmp_path / ("on" if network else "off")
        scenario = make_scenario(root, checks=lists_interfaces, network=network)
        assert scenario.checks_network is network
        run_folder = make_run_folder(root)
        assert grade_run(run_folder, scenario).status == "graded"
        interfaces[network] = saved_output(run_folder).split()
    assert "lo" in interfaces[False] and "eth0" not in interfaces[False]
    assert "eth0" in interfaces[True]


@pytest.mark.docker
def test_checks_cannot_write_the_workspace(tmp_path):
    scenario = make_scenario(tmp_path, checks=(
        "touch /work/scribble 2>/dev/null || echo cannot-create; "
        "echo more 2>/dev/null >> /work/README.md || echo cannot-append; "
        "rm -f /work/sub/kept.txt 2>/dev/null || echo cannot-delete; "
        "chmod 777 /work/sub 2>/dev/null || echo cannot-chmod; "
        'echo \'{"passed": 1, "total": 1}\''))
    run_folder = make_run_folder(tmp_path)
    (run_folder / "workspace/sub").mkdir()
    (run_folder / "workspace/sub/kept.txt").write_text("kept\n")
    os.symlink("../README.md", run_folder / "workspace/sub/link")
    before = tree_state(tmp_path)
    assert grade_run(run_folder, scenario).status == "graded"
    output = saved_output(run_folder)
    for refused in ("cannot-create", "cannot-append", "cannot-delete", "cannot-chmod"):
        assert refused in output
    assert_only_grade_files_written(tmp_path, run_folder, before)


@pytest.mark.docker
def test_rejected_output_is_could_not_grade_with_output_saved(tmp_path):
    scenario = make_scenario(tmp_path, checks="echo not json; echo oops >&2")
    run_folder = make_run_folder(tmp_path)
    g = grade_run(run_folder, scenario)
    assert g.status == "could_not_grade" and g.detail
    assert "not json" in saved_output(run_folder) and "oops" in saved_output(run_folder)


@pytest.mark.docker
def test_time_limit_is_could_not_grade(tmp_path, monkeypatch):
    monkeypatch.setattr(testbench.grade, "CHECKS_TIMEOUT_S", 2)
    scenario = make_scenario(tmp_path, checks="echo started; sleep 60")
    run_folder = make_run_folder(tmp_path)
    before = tree_state(tmp_path)
    g = grade_run(run_folder, scenario)
    assert g.status == "could_not_grade" and "time limit" in g.detail
    assert saved_grade(run_folder)["status"] == "could_not_grade"
    assert_only_grade_files_written(tmp_path, run_folder, before)


def test_checks_image_without_checks_folder_is_could_not_grade(tmp_path):
    scenario = make_scenario(tmp_path, checks="echo never")
    (scenario.path / "checks").rmdir()
    run_folder = make_run_folder(tmp_path)
    g = grade_run(run_folder, scenario)
    assert g.status == "could_not_grade" and "checks/" in g.detail
    assert not (scenario.path / "checks").exists()


def test_grade_run_passes_go_env_and_phase_to_checks(tmp_path, monkeypatch):
    import io
    import tarfile

    seen_cmds: list[list[str]] = []

    def fake_run_once(image, command, **kwargs):
        seen_cmds.append(list(command))
        return type("Result", (), {
            "returncode": 0,
            "stdout": json.dumps({"passed": 1, "total": 1}) + "\n",
            "stderr": "",
        })()

    monkeypatch.setattr(testbench.grade, "run_once", fake_run_once)
    scenario = make_scenario(tmp_path, checks="echo ok")
    run_folder = make_run_folder(tmp_path)
    tar_path = run_folder / "first-hand-in.tar"
    with tarfile.open(tar_path, "w") as tf:
        info = tarfile.TarInfo("README.md")
        data = b"hi\n"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

    grade_run(run_folder, scenario)
    assert len(seen_cmds) == 2
    assert "GOTOOLCHAIN=local" in seen_cmds[0]
    assert "GOPROXY=file:///opt/goproxy,off" in seen_cmds[0]
    assert "GOSUMDB=off" in seen_cmds[0]
    assert "GOCACHE=/tmp/go-build" in seen_cmds[0]
    assert "GOPATH=/tmp/go" in seen_cmds[0]
    assert "TESTBENCH_GRADE_PHASE=final" in seen_cmds[0]
    assert "TESTBENCH_GRADE_PHASE=first_handin" in seen_cmds[1]


def test_grade_run_writes_truncates_and_unlinks_preview_txt(tmp_path, monkeypatch):
    import io
    import tarfile

    responses: list[tuple[int, dict[str, object]]] = [
        (0, {"passed": 2, "total": 2, "preview": "hello\npreview"}),
        (0, {"passed": 1, "total": 2, "preview": "first handin must not overwrite"}),
    ]

    def fake_run_once(image, command, **kwargs):
        rc, payload = responses.pop(0)
        return type("Result", (), {
            "returncode": rc,
            "stdout": (json.dumps(payload) + "\n") if payload else "boom\n",
            "stderr": "",
        })()

    monkeypatch.setattr(testbench.grade, "run_once", fake_run_once)
    scenario = make_scenario(tmp_path, checks="echo ok")
    run_folder = make_run_folder(tmp_path)
    with tarfile.open(run_folder / "first-hand-in.tar", "w") as tf:
        info = tarfile.TarInfo("README.md")
        data = b"hi\n"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

    grade_run(run_folder, scenario)
    preview_path = run_folder / "preview.txt"
    assert preview_path.read_text() == "hello\npreview"
    assert not (run_folder / "grades/first_handin/preview.txt").exists()

    # Non-string preview is ignored & unlinks stale preview.txt.
    (run_folder / "first-hand-in.tar").unlink()
    responses.append((0, {"passed": 2, "total": 2, "preview": ["bad"]}))
    grade_run(run_folder, scenario)
    assert not preview_path.exists()

    # Multibyte UTF-8 preview over 64 KiB truncates cleanly at char boundary.
    big = "█" * 25_000
    responses.append((0, {"passed": 2, "total": 2, "preview": big}))
    grade_run(run_folder, scenario)
    raw = preview_path.read_bytes()
    assert len(raw) <= 65_536
    assert raw.decode("utf-8").endswith("\n...(truncated)\n")

    # Re-grading with could_not_grade unlinks stale preview.txt.
    responses.append((2, {}))
    assert grade_run(run_folder, scenario).status == "could_not_grade"
    assert not preview_path.exists()

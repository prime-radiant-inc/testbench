import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import exit_code

from testbench.docker import (
    CHECKS_GO_IMAGE,
    STUB_IMAGE,
    exec_in,
    harness_image,
    open_session,
    remove,
    run_argv,
    run_detached,
    run_once,
    stop,
)


def test_run_argv_passes_env_by_name_only():
    argv = run_argv("img", name="c1", mounts=[(Path("/h"), "/c", "ro")],
                    env_names=["METER_KEY"], network="container:c0", command=["sleep", "1"])
    assert argv == ["docker", "run", "-d", "--name", "c1", "--user", "1001:1001",
                    "--pull", "never", "--network", "container:c0", "-v", "/h:/c:ro", "-e", "METER_KEY",
                    "img", "sleep", "1"]


@pytest.mark.docker
def test_exec_runs_in_a_detached_container_and_remove_cleans_up(tmp_path):
    name = run_detached("python:3.12-slim", name=f"tb-test-{uuid4().hex[:8]}",
                        mounts=[(tmp_path, "/data", "rw")], env={"SECRET": "s3"})
    try:
        out = tmp_path / "out.txt"
        code, output = exec_in(name, ["sh", "-c", "echo $SECRET > /data/seen.txt; echo hi"],
                               stdout_path=out)
        assert (code, output) == (0, "") and out.read_text() == "hi\n"
        assert (tmp_path / "seen.txt").read_text() == "s3\n"
    finally:
        remove(name)
    assert name not in subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"],
                                      capture_output=True, text=True).stdout


@pytest.mark.docker
def test_exec_timeout_raises(tmp_path):
    name = run_detached("python:3.12-slim", name=f"tb-test-{uuid4().hex[:8]}", mounts=[], env={})
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            exec_in(name, ["sleep", "30"], timeout=1)
    finally:
        remove(name)


@pytest.mark.docker
def test_exec_returns_exit_code_and_standard_output():
    name = run_detached("python:3.12-slim", name=f"tb-test-{uuid4().hex[:8]}", mounts=[],
                        env={"GREETING": "hello"})
    try:
        assert exec_in(name, ["sh", "-c", "echo $GREETING; echo noise >&2"]) == (0, "hello\n")
        assert exec_in(name, ["sh", "-c", "read line; echo got:$line; exit 3"]) == (3, "got:\n")
    finally:
        remove(name)


@pytest.mark.docker
def test_stop_sends_sigterm_and_waits_for_the_container_to_exit():
    handles_sigterm = ("import signal, sys, time; "
                       "signal.signal(signal.SIGTERM, lambda *_: (time.sleep(2), sys.exit(7))); "
                       "print('ready', flush=True); time.sleep(60)")
    name = run_detached("python:3.12-slim", name=f"tb-test-{uuid4().hex[:8]}", mounts=[], env={},
                        command=["python", "-c", handles_sigterm])
    try:
        while "ready" not in subprocess.run(["docker", "logs", name], capture_output=True,
                                            text=True).stdout:
            time.sleep(0.1)
        stop(name, 10)
        assert exit_code(name) == "7"
    finally:
        remove(name)


def test_stop_uses_the_grace_flag_every_docker_client_accepts(monkeypatch):
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: seen.append(argv))
    stop("c1", 75)
    assert seen == [["docker", "stop", "-t", "75", "c1"]]


def test_stop_never_raises():
    stop(f"tb-test-no-such-container-{uuid4().hex[:8]}", 1)


@pytest.mark.docker
def test_an_image_that_is_not_here_is_never_fetched():
    result = run_once("testbench/no-such-image:0", ["true"], mounts=[], env={}, network="none",
                      timeout=60)
    assert result.returncode != 0
    assert "No such image" in result.stderr and "Unable to find image" not in result.stderr


@pytest.mark.parametrize("env_name", ["HOME", "PATH", "DOCKER_HOST", "DOCKER_CONFIG"])
def test_names_the_docker_client_reads_are_refused(env_name):
    env = {env_name: "x"}
    with pytest.raises(ValueError, match="docker client"):
        run_detached("img", name="c1", mounts=[], env=env)
    with pytest.raises(ValueError, match="docker client"):
        exec_in("c1", ["true"], env=env)
    with pytest.raises(ValueError, match="docker client"):
        run_once("img", ["true"], mounts=[], env=env, network="none", timeout=1)


@pytest.mark.docker
def test_open_session_pipes_lines_both_ways(start_agent, tmp_path):
    container = start_agent(STUB_IMAGE, {}, None)
    process = open_session(container, ["cat"], workdir="/work", stderr_path=tmp_path / "err")
    assert process.stdin is not None and process.stdout is not None
    try:
        process.stdin.write('{"words": "hello"}\n')
        assert process.stdout.readline() == '{"words": "hello"}\n'
        process.stdin.close()
        assert process.wait(timeout=30) == 0
    finally:
        process.kill()
        process.wait()
        process.stdout.close()
        if not process.stdin.closed:
            process.stdin.close()


@pytest.mark.docker
@pytest.mark.parametrize(
    "image",
    [
        CHECKS_GO_IMAGE,
        harness_image("codex", "0.166.0"),
        harness_image("claude-code", "2.1.321"),
        harness_image("agy", "1.5.13"),
        harness_image("kimi", "2.4.1"),
        harness_image("pi", "1.5.2"),
    ],
)
def test_go_images_share_1_25_12_and_build_cobra_offline_from_cold_cache(image):
    assert CHECKS_GO_IMAGE == "testbench/checks-go:1"
    script = (
        'set -e; '
        'id -u | grep -qx 1001; '
        'go version | grep -q "go1.25.12"; '
        'export HOME=/tmp GOCACHE=/tmp/gocache GOPATH=/tmp/gopath; '
        'rm -rf /tmp/gocache /tmp/gopath /tmp/modtest1 /tmp/modtest2; '
        'mkdir -p /tmp/modtest1 /tmp/modtest2; '
        'cd /tmp/modtest1 && go mod init modtest && go get github.com/spf13/cobra@latest && '
        'printf \'package main\\nimport (_ "github.com/spf13/cobra"; _ "github.com/spf13/cobra/doc")\\nfunc main() {}\\n\' > main.go && '
        'go mod tidy && go build -o /tmp/app1 .; '
        'cd /tmp/modtest2 && go mod init modtest2 && go get github.com/spf13/cobra@v1.10.2 && '
        'printf \'package main\\nimport _ "github.com/spf13/cobra"\\nfunc main() {}\\n\' > main.go && '
        'go mod tidy && go build -o /tmp/app2 .'
    )
    res = run_once(image, ["sh", "-c", script], mounts=[], env={}, network="none", timeout=60)
    assert res.returncode == 0, f"{image} failed:\nstdout={res.stdout}\nstderr={res.stderr}"

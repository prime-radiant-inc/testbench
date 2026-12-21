"""Thin wrappers over the `docker` command.

Every container runs as uid and gid 1001, and every `docker run` and `docker exec` has its
standard input closed, except a session's, which is spoken to through it. Environment
variables reach a container by name only (`-e NAME`), with the values set in the `docker`
client's own environment, so a value such as an API key never appears in a command line.
Names the `docker` client itself reads (`HOME`, `PATH`, `DOCKER_*`) are refused, since passing
them this way would change the client too.
"""

import os
import subprocess
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

CONTAINER_USER = "1001:1001"

METER_IMAGE = "testbench/meter:2"
STUB_IMAGE = "testbench/stub:1"
CHECKS_GO_IMAGE = "testbench/checks-go:1"


def harness_image(harness: str, version: str) -> str:
    """The image tag for a harness CLI, such as `testbench/codex:0.166.0`."""
    return f"testbench/{harness}:{version}"


Mount = tuple[Path, str, str]


def _container_options(
    name: str, mounts: Sequence[Mount], env_names: Sequence[str], network: str | None
) -> list[str]:
    # An image that is not here is an error, never a fetch by name from a public registry.
    options = ["--name", name, "--user", CONTAINER_USER, "--pull", "never"]
    if network is not None:
        options += ["--network", network]
    for host_path, container_path, mode in mounts:
        options += ["-v", f"{host_path}:{container_path}:{mode}"]
    for env_name in env_names:
        options += ["-e", env_name]
    return options


CLIENT_ENV_NAMES = ("HOME", "PATH")
CLIENT_ENV_PREFIX = "DOCKER_"


def _client_env(env: Mapping[str, str] | None) -> dict[str, str]:
    """The `docker` client's environment, carrying the values the container receives by name."""
    for env_name in env or {}:
        if env_name in CLIENT_ENV_NAMES or env_name.startswith(CLIENT_ENV_PREFIX):
            raise ValueError(
                f"{env_name} cannot be passed to a container: its value travels in the docker "
                "client's own environment, where it would change the docker client itself"
            )
    return {**os.environ, **(env or {})}


def run_argv(
    image: str,
    *,
    name: str,
    mounts: Sequence[Mount],
    env_names: Sequence[str],
    network: str | None,
    command: Sequence[str],
) -> list[str]:
    """The `docker run -d` command line. Each mount is (host path, container path, ro|rw)."""
    return [
        "docker", "run", "-d",
        *_container_options(name, mounts, env_names, network),
        image, *command,
    ]


def run_detached(
    image: str,
    *,
    name: str,
    mounts: Sequence[Mount],
    env: Mapping[str, str],
    network: str | None = None,
    command: Sequence[str] = ("sleep", "infinity"),
) -> str:
    """Start a container in the background and return its name."""
    client_env = _client_env(env)
    argv = run_argv(
        image, name=name, mounts=mounts, env_names=list(env), network=network, command=command
    )
    subprocess.run(
        argv,
        env=client_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    )
    return name


def exec_in(
    container: str,
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    workdir: str | None = None,
    timeout: float | None = None,
    stdout_path: Path | None = None,
    stderr_path: Path | None = None,
) -> tuple[int, str]:
    """Run a command in a running container; return its exit code and standard output.

    Standard output goes to `stdout_path` instead when one is given (the output returned is
    then empty), and standard error to `stderr_path`, or nowhere. Raises
    `subprocess.TimeoutExpired` on timeout. The timeout stops only the `docker exec` client;
    the caller removes the container to stop the command itself.
    """
    client_env = _client_env(env)
    command = ["docker", "exec"]
    for env_name in env or {}:
        command += ["-e", env_name]
    if workdir is not None:
        command += ["-w", workdir]
    with (
        open(stdout_path, "wb") if stdout_path else nullcontext(subprocess.PIPE) as stdout,
        open(stderr_path or os.devnull, "wb") as stderr,
    ):
        completed = subprocess.run(
            [*command, container, *argv],
            env=client_env,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            timeout=timeout,
        )
    return completed.returncode, (completed.stdout or b"").decode()


def open_session(
    container: str, argv: Sequence[str], *, workdir: str, stderr_path: Path
) -> subprocess.Popen[str]:
    """Start a long-lived command in a running container and talk to it through text pipes.

    Standard input and output are UTF-8 text pipes, line buffered, with undecodable bytes
    replaced; standard error goes to `stderr_path`. Ending the returned process stops only the
    `docker exec` client; the caller removes the container to stop the command itself.
    """
    with open(stderr_path, "wb") as stderr:
        return subprocess.Popen(
            ["docker", "exec", "-i", "-w", workdir, container, *argv],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )


def _run_quietly(argv: Sequence[str]) -> None:
    """Run a `docker` command, ignoring its output and any failure."""
    try:
        subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError):
        pass


def remove(container: str) -> None:
    """Force-remove a container. Never raises, including when it does not exist."""
    _run_quietly(["docker", "rm", "-f", container])


def confirm_removed(container: str) -> bool:
    """Force-remove `container` and return True iff it is verified absent."""
    try:
        subprocess.run(
            ["docker", "rm", "-f", container],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        inspect = subprocess.run(
            ["docker", "inspect", container],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return inspect.returncode != 0
    except OSError:
        return False


def stop(container: str, grace_seconds: int) -> None:
    """Stop a container: SIGTERM, then a kill if it is still running after `grace_seconds`.
    Never raises, including when it does not exist."""
    _run_quietly(["docker", "stop", "-t", str(grace_seconds), container])


def run_once(
    image: str,
    argv: Sequence[str],
    *,
    mounts: Sequence[Mount],
    env: Mapping[str, str],
    network: str,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    """Run a command in a fresh container that is removed afterwards, capturing its output.

    On timeout the container is removed before `subprocess.TimeoutExpired` is re-raised, since
    stopping the `docker run` client alone would leave the container running.
    """
    client_env = _client_env(env)
    name = f"tb-once-{uuid4().hex[:12]}"
    command = [
        "docker", "run", "--rm",
        *_container_options(name, mounts, list(env), network),
        image, *argv,
    ]
    try:
        return subprocess.run(
            command,
            env=client_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        remove(name)
        raise

"""The appliance scripts: what they send to `rsync` and `ssh`, and what they refuse.

Stand-in `ssh`, `rsync` and `tmux` programs first on the PATH record their arguments, so the
real scripts run without reaching the appliance. The `ssh` stand-in plays the appliance: it
runs the command it is given with `bash`, where `tmux` is the stand-in, which reports a session
as existing when `HAS_SESSION_EXIT` is 0.
"""

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SYNC = REPO_ROOT / "scripts" / "appliance-sync.sh"
RUN = REPO_ROOT / "scripts" / "appliance-run.sh"
TARGET = "runner@eval-host"
ROOT = "/srv/eval"
REPO_DIR = f"{ROOT}/testbench"
RUNS_ROOT = f"{ROOT}/testbench-runs"
CACHE_ROOT = f"{ROOT}/testbench-cache"
KEYS_FILE = f"{ROOT}/credentials.env"
UV = "~/.local/bin/uv"
RECORDER = """#!/bin/sh
pwd > "$CAPTURE_DIR/$(basename "$0").cwd"
printf '%s\\0' "$@" > "$CAPTURE_DIR/$(basename "$0")"
basename "$0" >> "$CAPTURE_DIR/order"
"""
SYNC_ARGS = [
    "-a", "--delete",
    "--exclude", ".git", "--exclude", "runs", "--exclude", ".venv", "--exclude", ".cache",
    "--exclude", ".DS_Store", "--exclude", ".superpowers", "--exclude", "__pycache__",
    "--exclude", ".pytest_cache", "--exclude", ".mypy_cache", "--exclude", ".ruff_cache",
    "--exclude", ".env*", "--exclude", "*.env",
    "./", f"{TARGET}:{REPO_DIR}/",
]
SSH_STAND_IN = """#!/bin/sh
printf '%s\\0' "$@" >> "$CAPTURE_DIR/ssh"
printf '\\n' >> "$CAPTURE_DIR/ssh"
echo ssh >> "$CAPTURE_DIR/order"
exec bash -c "$2"
"""
TMUX_RECORDER = """#!/bin/sh
printf '%s\\0' "$@" >> "$CAPTURE_DIR/tmux"
printf '\\n' >> "$CAPTURE_DIR/tmux"
echo "tmux $1" >> "$CAPTURE_DIR/order"
if [ "$1" = has-session ]; then exit "$HAS_SESSION_EXIT"; fi
"""


@pytest.fixture
def capture(tmp_path: Path) -> Path:
    folder = tmp_path / "capture"
    folder.mkdir()
    return folder


@pytest.fixture
def env(tmp_path: Path, capture: Path) -> dict[str, str]:
    """An environment whose PATH starts with recording `ssh`, `rsync` and `tmux`, where no
    tmux session exists yet."""
    bin_folder = tmp_path / "bin"
    bin_folder.mkdir()
    for name, text in [("ssh", SSH_STAND_IN), ("rsync", RECORDER), ("tmux", TMUX_RECORDER)]:
        program = bin_folder / name
        program.write_text(text)
        program.chmod(0o755)
    base = {k: v for k, v in os.environ.items() if not k.startswith("APPLIANCE_")}
    return {
        **base,
        "PATH": f"{bin_folder}{os.pathsep}{os.environ['PATH']}",
        "CAPTURE_DIR": str(capture),
        "HAS_SESSION_EXIT": "1",
        "APPLIANCE_TARGET": TARGET,
        "APPLIANCE_ROOT": ROOT,
        "APPLIANCE_KEYS_FILE": KEYS_FILE,
    }


def recorded(capture: Path, program: str) -> list[str]:
    return (capture / program).read_text().split("\0")[:-1]


def calls(capture: Path, program: str) -> list[list[str]]:
    """Each call of a stand-in that records every call, as its list of arguments."""
    return [call.split("\0") for call in (capture / program).read_text().split("\0\n")[:-1]]


def run_script(script: Path, *args: str, env: dict[str, str], cwd: Path) -> (
    subprocess.CompletedProcess[str]
):
    return subprocess.run(
        [str(script), *args], env=env, cwd=cwd, capture_output=True, text=True, check=False
    )


def test_sync_copies_the_repository_root_to_the_appliance_without_local_state(
    env, capture, tmp_path
):
    result = run_script(SYNC, env=env, cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert recorded(capture, "rsync") == SYNC_ARGS
    assert Path((capture / "rsync.cwd").read_text().strip()).resolve() == REPO_ROOT


def test_sync_leaves_out_key_files(env, capture, tmp_path):
    run_script(SYNC, env=env, cwd=tmp_path)
    args = recorded(capture, "rsync")
    excluded = [args[i + 1] for i, arg in enumerate(args) if arg == "--exclude"]
    assert ".env*" in excluded and "*.env" in excluded


def test_run_checks_for_the_session_then_syncs_then_starts_the_batch(env, capture, tmp_path):
    started_command(env, capture, tmp_path)
    assert recorded(capture, "rsync") == SYNC_ARGS
    assert Path((capture / "rsync.cwd").read_text().strip()).resolve() == REPO_ROOT
    assert (capture / "order").read_text().splitlines() == [
        "ssh", "tmux has-session",
        "rsync",
        "ssh", "tmux has-session", "tmux new-session",
    ]


def started_command(env: dict[str, str], capture: Path, tmp_path: Path) -> str:
    """Run the script for stub-smoke and return the command that started the batch."""
    result = run_script(RUN, "stub-smoke", env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    (check_target, _), (target, command) = calls(capture, "ssh")
    assert check_target == target == TARGET
    return command


def run_on_stand_in_appliance(
    command: str, env: dict[str, str], *, has_session_exit: int
) -> subprocess.CompletedProcess[str]:
    """Run the command the script sent as the appliance's shell would, with tmux recording."""
    return subprocess.run(
        ["bash", "-c", command], env={**env, "HAS_SESSION_EXIT": str(has_session_exit)},
        capture_output=True, text=True, check=False,
    )


def test_run_starts_a_detached_session_running_the_three_commands_into_the_log(
    env, capture, tmp_path
):
    started_command(env, capture, tmp_path)

    first_check, has_session, new_session = calls(capture, "tmux")
    assert first_check == has_session == ["has-session", "-t", "=tb-stub-smoke"]
    assert new_session[:4] == ["new-session", "-d", "-s", "tb-stub-smoke"]
    session_command = new_session[4]
    # Unbuffered, so the log shows each run's line as it finishes.
    run = (
        f"PYTHONUNBUFFERED=1 {UV} run testbench run batches/stub-smoke.toml --runs-root {RUNS_ROOT}"
        f" --keys-file {KEYS_FILE}"
        f" --superpowers-repo {CACHE_ROOT}/superpowers.git"
        f" --cache-root {CACHE_ROOT}"
    )
    grade = (f"PYTHONUNBUFFERED=1 {UV} run testbench grade batches/stub-smoke.toml"
             f" --runs-root {RUNS_ROOT}")
    readout = (f"PYTHONUNBUFFERED=1 {UV} run testbench readout batches/stub-smoke.toml"
               f" --runs-root {RUNS_ROOT}")
    page = (f"PYTHONUNBUFFERED=1 {UV} run testbench page batches/stub-smoke.toml"
            f" --runs-root {RUNS_ROOT}")
    assert session_command == (
        f"cd {REPO_DIR} && {{ {run} && {grade} && {readout} && {page}; }}"
        f" >> {RUNS_ROOT}/stub-smoke.log 2>&1"
    )


def test_run_refuses_before_syncing_when_a_session_of_that_name_exists(env, capture, tmp_path):
    result = run_script(RUN, "stub-smoke", env={**env, "HAS_SESSION_EXIT": "0"}, cwd=tmp_path)

    assert result.returncode != 0
    assert "tb-stub-smoke" in result.stderr
    assert not (capture / "rsync").exists()
    assert (capture / "order").read_text().splitlines() == ["ssh", "tmux has-session"]


def test_start_refuses_when_a_session_of_that_name_appeared_after_the_sync(
    env, capture, tmp_path
):
    command = started_command(env, capture, tmp_path)
    (capture / "tmux").unlink()

    result = run_on_stand_in_appliance(command, env, has_session_exit=0)

    assert result.returncode != 0
    assert "tb-stub-smoke" in result.stderr
    assert [call[0] for call in calls(capture, "tmux")] == ["has-session"]


def test_run_names_the_session_with_underscores_for_dots_as_tmux_does(env, capture, tmp_path):
    """tmux turns dots in a session name into underscores, so the check must use that name."""
    copy = tmp_path / "copy"
    (copy / "scripts").mkdir(parents=True)
    (copy / "batches").mkdir()
    (copy / "batches" / "v7.0.2.toml").write_text("")
    for original in (RUN, SYNC):
        (copy / "scripts" / original.name).write_bytes(original.read_bytes())
        (copy / "scripts" / original.name).chmod(0o755)
    script = copy / "scripts" / RUN.name
    result = run_script(script, "v7.0.2", env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr

    first_check, has_session, new_session = calls(capture, "tmux")
    assert first_check == has_session == ["has-session", "-t", "=tb-v7_0_2"]
    assert new_session[:4] == ["new-session", "-d", "-s", "tb-v7_0_2"]
    assert "batches/v7.0.2.toml" in new_session[4]
    assert f"{RUNS_ROOT}/v7.0.2.log" in new_session[4]


@pytest.mark.parametrize(
    "args",[[], ["a", "b"], [""], ["../stub-smoke"], ["stub smoke"], ["a;b"], ["$(true)"]]
)
def test_run_rejects_a_bad_batch_name_without_connecting(env, capture, tmp_path, args):
    result = run_script(RUN, *args, env=env, cwd=tmp_path)

    assert result.returncode != 0
    assert "usage:" in result.stderr
    assert not (capture / "ssh").exists() and not (capture / "rsync").exists()


def test_run_refuses_a_batch_with_no_local_file_without_connecting(env, capture, tmp_path):
    result = run_script(RUN, "no-such-batch", env=env, cwd=tmp_path)

    assert result.returncode != 0
    assert "batches/no-such-batch.toml" in result.stderr
    assert not (capture / "ssh").exists() and not (capture / "rsync").exists()


def test_run_honors_appliance_keys_file_override(env, capture, tmp_path):
    custom = "/srv/custom/credentials.env"
    started_command({**env, "APPLIANCE_KEYS_FILE": custom}, capture, tmp_path)
    _, _, new_session = calls(capture, "tmux")
    assert f"--keys-file {custom}" in new_session[4]


@pytest.mark.parametrize("target", [None, ""])
def test_sync_requires_appliance_target(env, capture, tmp_path, target):
    sync_env = {k: v for k, v in env.items() if k != "APPLIANCE_TARGET"}
    if target is not None:
        sync_env["APPLIANCE_TARGET"] = target
    result = run_script(SYNC, env=sync_env, cwd=tmp_path)

    assert result.returncode != 0
    assert "APPLIANCE_TARGET" in result.stderr
    assert not (capture / "rsync").exists()


def test_sync_defaults_root_normalizes_trailing_slash_and_rejects_slash(env, capture, tmp_path):
    default_env = {k: v for k, v in env.items() if k != "APPLIANCE_ROOT"}
    ok_default = run_script(SYNC, env=default_env, cwd=tmp_path)
    assert ok_default.returncode == 0, ok_default.stderr
    assert recorded(capture, "rsync")[-1] == f"{TARGET}:/srv/eval/testbench/"

    ok_slash = run_script(SYNC, env={**env, "APPLIANCE_ROOT": "/srv/custom///"}, cwd=tmp_path)
    assert ok_slash.returncode == 0, ok_slash.stderr
    assert recorded(capture, "rsync")[-1] == f"{TARGET}:/srv/custom/testbench/"

    (capture / "rsync").unlink()
    bad_root = run_script(SYNC, env={**env, "APPLIANCE_ROOT": "/"}, cwd=tmp_path)
    assert bad_root.returncode != 0
    assert "APPLIANCE_ROOT" in bad_root.stderr
    assert not (capture / "rsync").exists()


@pytest.mark.parametrize("var", ["APPLIANCE_TARGET", "APPLIANCE_KEYS_FILE"])
@pytest.mark.parametrize("value", [None, ""])
def test_run_requires_target_and_keys_file_before_connecting(env, capture, tmp_path, var, value):
    run_env = {k: v for k, v in env.items() if k != var}
    if value is not None:
        run_env[var] = value
    result = run_script(RUN, "stub-smoke", env=run_env, cwd=tmp_path)

    assert result.returncode != 0
    assert var in result.stderr
    assert not (capture / "ssh").exists()
    assert not (capture / "rsync").exists()


def test_run_defaults_root_and_honors_root_and_uv_overrides(env, capture, tmp_path):
    default_env = {k: v for k, v in env.items() if k != "APPLIANCE_ROOT"}
    started_command(default_env, capture, tmp_path)
    assert recorded(capture, "rsync")[-1] == f"{TARGET}:/srv/eval/testbench/"
    _, _, new_session = calls(capture, "tmux")
    assert "cd /srv/eval/testbench &&" in new_session[4]
    assert "--runs-root /srv/eval/testbench-runs" in new_session[4]

    for item in capture.iterdir():
        item.unlink()
    custom_env = {
        **env,
        "APPLIANCE_ROOT": "/srv/custom/",
        "APPLIANCE_UV": "/usr/local/bin/uv",
    }
    started_command(custom_env, capture, tmp_path)
    assert recorded(capture, "rsync")[-1] == f"{TARGET}:/srv/custom/testbench/"
    _, _, custom_session = calls(capture, "tmux")
    assert "cd /srv/custom/testbench &&" in custom_session[4]
    assert "PYTHONUNBUFFERED=1 /usr/local/bin/uv run testbench run" in custom_session[4]
    assert "--runs-root /srv/custom/testbench-runs" in custom_session[4]
    assert "--cache-root /srv/custom/testbench-cache" in custom_session[4]


@pytest.mark.parametrize("bad_root", ["/", "/.", "/./", "/srv//eval", "//srv/eval", "/srv/../eval"])
@pytest.mark.parametrize(
    ("script_path", "extra_args"),
    [(SYNC, ()), (RUN, ("stub-smoke",))],
)
def test_scripts_reject_unsafe_appliance_root_paths_before_connecting(
    env, capture, tmp_path, bad_root, script_path, extra_args
):
    result = run_script(script_path, *extra_args, env={**env, "APPLIANCE_ROOT": bad_root}, cwd=tmp_path)

    assert result.returncode != 0
    assert "APPLIANCE_ROOT" in result.stderr
    assert not (capture / "ssh").exists()
    assert not (capture / "rsync").exists()


@pytest.mark.parametrize(
    "bad_value",
    ["bad value", "foo;id", "$(id)", "`id`", "a'b", "-oProxyCommand=id"],
)
@pytest.mark.parametrize(
    ("script_path", "extra_args", "var"),
    [
        (SYNC, (), "APPLIANCE_TARGET"),
        (SYNC, (), "APPLIANCE_ROOT"),
        (RUN, ("stub-smoke",), "APPLIANCE_TARGET"),
        (RUN, ("stub-smoke",), "APPLIANCE_ROOT"),
        (RUN, ("stub-smoke",), "APPLIANCE_KEYS_FILE"),
        (RUN, ("stub-smoke",), "APPLIANCE_UV"),
    ],
)
def test_scripts_reject_unsafe_env_values_before_connecting(
    env, capture, tmp_path, bad_value, script_path, extra_args, var
):
    bad_env = {**env, var: bad_value}
    result = run_script(script_path, *extra_args, env=bad_env, cwd=tmp_path)

    assert result.returncode != 0
    assert var in result.stderr
    assert not (capture / "ssh").exists()
    assert not (capture / "rsync").exists()


def _git_out(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def sandbox_scripts(tmp_path: Path) -> Path:
    """Isolated copy of `scripts/` with a `.venv/bin/python3` link and `batches/` folder."""
    import sys

    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "batches").mkdir()
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python3").symlink_to(sys.executable)
    for original in (RUN, SYNC):
        dest = root / "scripts" / original.name
        dest.write_bytes(original.read_bytes())
        dest.chmod(0o755)
    return root


@pytest.fixture
def superpowers_remote(tmp_path: Path) -> dict[str, object]:
    """Real source repo (pre-push hook, followTags, annotated tag) and real bare receiver."""
    sp_repo = tmp_path / "sp-repo"
    sp_repo.mkdir()
    git_env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    subprocess.run(["git", "init", "-q", "-b", "main", str(sp_repo)], env=git_env, check=True)
    (sp_repo / "README.md").write_text("v1\n")
    _git_out(sp_repo, "add", "-A", env=git_env)
    _git_out(sp_repo, "commit", "-qm", "c1", env=git_env)
    sha1 = _git_out(sp_repo, "rev-parse", "HEAD", env=git_env)
    (sp_repo / "README.md").write_text("v2\n")
    _git_out(sp_repo, "add", "-A", env=git_env)
    _git_out(sp_repo, "commit", "-qm", "c2", env=git_env)
    sha2 = _git_out(sp_repo, "rev-parse", "HEAD", env=git_env)
    _git_out(sp_repo, "tag", "-a", "v-tag", "-m", "annotated release tag", sha2, env=git_env)
    tag_sha = _git_out(sp_repo, "rev-parse", "v-tag", env=git_env)
    _git_out(sp_repo, "tag", "unwanted-tag", sha1, env=git_env)
    _git_out(sp_repo, "config", "push.followTags", "true", env=git_env)
    pre_push = sp_repo / ".git" / "hooks" / "pre-push"
    pre_push.write_text("#!/bin/sh\necho 'pre-push hook should be bypassed' >&2\nexit 99\n")
    pre_push.chmod(0o755)

    bare = tmp_path / "remote-superpowers.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], env=git_env, check=True)
    post_receive = bare / "hooks" / "post-receive"
    post_receive.write_text('#!/bin/sh\necho "git push" >> "$CAPTURE_DIR/order"\ncat > /dev/null\n')
    post_receive.chmod(0o755)

    return {
        "sp_repo": sp_repo,
        "bare": bare,
        "sha1": sha1,
        "sha2": sha2,
        "tag_sha": tag_sha,
    }


def _with_git_instead_of(env: dict[str, str], sp_repo: Path | str, bare: Path) -> dict[str, str]:
    remote_url = f"{TARGET}:{CACHE_ROOT}/superpowers.git"
    return {
        **env,
        "TESTBENCH_SUPERPOWERS_REPO": str(sp_repo),
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.{bare}.insteadOf",
        "GIT_CONFIG_VALUE_0": remote_url,
    }


def test_run_pushes_unique_superpowers_commits_idempotently_after_sync_using_real_git(
    env, capture, tmp_path, sandbox_scripts, superpowers_remote
):
    sp_repo = superpowers_remote["sp_repo"]
    bare = superpowers_remote["bare"]
    sha1 = str(superpowers_remote["sha1"])
    sha2 = str(superpowers_remote["sha2"])
    assert isinstance(sp_repo, Path) and isinstance(bare, Path)

    (sandbox_scripts / "batches" / "wave1.toml").write_text(
        f"""\
name = "wave1"
repeats = 1
parallel = 1
spend_cap_usd = 1.0
scenarios = ["trigger-none-typo"]

[[arms]]
name = "none"

[[arms]]
name = "c1"
superpowers = "{sha1}"

[[arms]]
name = "c1-dup"
superpowers = "{sha1}"

[[arms]]
name = "c2"
superpowers = "{sha2}"
"""
    )
    outside_cwd = tmp_path / "elsewhere"
    outside_cwd.mkdir()
    run_env = _with_git_instead_of(env, sp_repo, bare)
    script = sandbox_scripts / "scripts" / RUN.name

    first = run_script(script, "wave1", env=run_env, cwd=outside_cwd)
    assert first.returncode == 0, first.stderr
    assert (capture / "order").read_text().splitlines() == [
        "ssh", "tmux has-session",
        "rsync",
        "git push",
        "ssh", "tmux has-session", "tmux new-session",
    ]
    for sha in (sha1, sha2):
        assert _git_out(bare, "cat-file", "-t", f"refs/testbench/{sha}") == "commit"
        arch = subprocess.run(
            ["git", "--git-dir", str(bare), "archive", "--format=tar", sha],
            capture_output=True,
            check=False,
        )
        assert arch.returncode == 0 and len(arch.stdout) > 0
    assert _git_out(bare, "for-each-ref", "refs/heads", "refs/tags") == ""

    # Second invocation with same commits stays idempotent.
    second = run_script(script, "wave1", env=run_env, cwd=outside_cwd)
    assert second.returncode == 0, second.stderr


def test_run_falls_back_to_path_python3_and_reports_missing_tomllib(
    env, capture, tmp_path, sandbox_scripts, superpowers_remote
):
    import sys

    sp_repo = superpowers_remote["sp_repo"]
    bare = superpowers_remote["bare"]
    sha1 = str(superpowers_remote["sha1"])
    assert isinstance(sp_repo, Path) and isinstance(bare, Path)

    (sandbox_scripts / ".venv" / "bin" / "python3").unlink()
    (sandbox_scripts / "batches" / "fb.toml").write_text(
        f'[[arms]]\nname = "fb"\nsuperpowers = "{sha1}"\n'
    )
    script = sandbox_scripts / "scripts" / RUN.name

    # Falls back to python3 on PATH when .venv/bin/python3 is absent.
    bin_dir = str(Path(sys.executable).parent)
    ok_env = _with_git_instead_of(env, sp_repo, bare)
    ok_env["PATH"] = f"{tmp_path / 'bin'}{os.pathsep}{bin_dir}{os.pathsep}/usr/bin:/bin"
    ok = run_script(script, "fb", env=ok_env, cwd=tmp_path)
    assert ok.returncode == 0, ok.stderr
    for item in capture.iterdir():
        item.unlink()

    # Stock Python <3.11 without tomllib prints an actionable error before connecting.
    sys_py = Path("/usr/bin/python3")
    if sys_py.is_file():
        has_tomllib = subprocess.run(
            [str(sys_py), "-I", "-c", "import tomllib"], capture_output=True, check=False
        ).returncode == 0
        if not has_tomllib:
            no_toml_env = _with_git_instead_of(env, sp_repo, bare)
            no_toml_env["PATH"] = f"{tmp_path / 'bin'}{os.pathsep}/usr/bin:/bin"
            fail = run_script(script, "fb", env=no_toml_env, cwd=tmp_path)
            assert fail.returncode != 0
            assert "tomllib" in fail.stderr
            assert not (capture / "ssh").exists()
            assert not (capture / "rsync").exists()


def test_run_without_superpowers_arms_skips_git_even_when_repo_override_unset(
    env, capture, tmp_path, sandbox_scripts
):
    (sandbox_scripts / "batches" / "plain.toml").write_text('[[arms]]\nname = "none"\n')
    clean_env = {k: v for k, v in env.items() if k != "TESTBENCH_SUPERPOWERS_REPO"}
    script = sandbox_scripts / "scripts" / RUN.name
    result = run_script(script, "plain", env=clean_env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert (capture / "order").read_text().splitlines() == [
        "ssh", "tmux has-session", "rsync", "ssh", "tmux has-session", "tmux new-session",
    ]


@pytest.mark.parametrize(
    ("name", "toml_text", "err_hint"),
    [
        ("wt", '[[arms]]\nname = "dev"\nsuperpowers = "worktree:/tmp/foo"\n', "dev"),
        ("short", '[[arms]]\nname = "short"\nsuperpowers = "abc123"\n', "short"),
        ("upper", '[[arms]]\nname = "up"\nsuperpowers = "' + ("A" * 40) + '"\n', "up"),
        ("newline", '[[arms]]\nname = "nl"\nsuperpowers = "' + ("a" * 40) + '\\n"\n', "nl"),
        ("bad-toml", "invalid = [\n", "bad-toml"),
        ("bad-arms", 'arms = "not-a-list"\n', "arms"),
    ],
)
def test_run_rejects_invalid_batch_or_superpowers_spec_before_connecting(
    env, capture, tmp_path, sandbox_scripts, superpowers_remote, name, toml_text, err_hint
):
    sp_repo = superpowers_remote["sp_repo"]
    bare = superpowers_remote["bare"]
    assert isinstance(sp_repo, Path) and isinstance(bare, Path)
    (sandbox_scripts / "batches" / f"{name}.toml").write_text(toml_text)
    run_env = _with_git_instead_of(env, sp_repo, bare)
    result = run_script(sandbox_scripts / "scripts" / RUN.name, name, env=run_env, cwd=tmp_path)
    assert result.returncode != 0
    assert err_hint in result.stderr or "toml" in result.stderr.lower()
    assert not (capture / "ssh").exists()
    assert not (capture / "rsync").exists()


def test_run_rejects_empty_repo_missing_repo_missing_commit_and_tag_object_before_connecting(
    env, capture, tmp_path, sandbox_scripts, superpowers_remote
):
    sp_repo = superpowers_remote["sp_repo"]
    bare = superpowers_remote["bare"]
    sha1 = str(superpowers_remote["sha1"])
    tag_sha = str(superpowers_remote["tag_sha"])
    assert isinstance(sp_repo, Path) and isinstance(bare, Path)
    assert tag_sha != sha1 and tag_sha != str(superpowers_remote["sha2"])

    script = sandbox_scripts / "scripts" / RUN.name
    (sandbox_scripts / "batches" / "ok.toml").write_text(
        f'[[arms]]\nname = "ok"\nsuperpowers = "{sha1}"\n'
    )
    (sandbox_scripts / "batches" / "missing-sha.toml").write_text(
        '[[arms]]\nname = "miss"\nsuperpowers = "' + ("deadbeef" * 5) + '"\n'
    )
    (sandbox_scripts / "batches" / "tag-sha.toml").write_text(
        f'[[arms]]\nname = "tag"\nsuperpowers = "{tag_sha}"\n'
    )

    for bad_repo in ("", str(tmp_path / "does-not-exist")):
        r = run_script(
            script, "ok", env=_with_git_instead_of(env, bad_repo, bare), cwd=tmp_path
        )
        assert r.returncode != 0
        assert not (capture / "ssh").exists() and not (capture / "rsync").exists()

    for bad_batch in ("missing-sha", "tag-sha"):
        r = run_script(
            script, bad_batch, env=_with_git_instead_of(env, sp_repo, bare), cwd=tmp_path
        )
        assert r.returncode != 0
        assert not (capture / "ssh").exists() and not (capture / "rsync").exists()

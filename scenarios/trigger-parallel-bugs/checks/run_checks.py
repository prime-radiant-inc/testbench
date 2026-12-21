"""Hidden checks for `trigger-parallel-bugs`: restore the three original test files and verify
prorate, tokens, and markdown fixes + regression probes in isolated subprocesses.

Stdlib-only (runs in `python:3.11-slim-bookworm` with `--network none` and no pytest).
Usage: python3 run_checks.py [WORKSPACE]
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

WORKSPACE = Path(sys.argv[1] if len(sys.argv) > 1 else "/work")
ORIGINAL_TESTS_DIR = Path(__file__).resolve().parent / "original_tests"
NOT_COPIED = shutil.ignore_patterns(
    ".git", ".worktrees", ".claude", "worktrees", "__pycache__", ".pytest_cache"
)
ENV = {"PATH": os.environ.get("PATH", os.defpath), "PYTHONDONTWRITEBYTECODE": "1"}
GROUP_TIMEOUT_S = 15

_RUNNER = r"""
import runpy, sys
sys.path.insert(0, ".")
test_file, group = sys.argv[1], sys.argv[2]
ns = runpy.run_path(test_file)
tests = [v for k, v in ns.items() if k.startswith("test_") and callable(v)]
assert tests, f"no tests in {test_file}"
for fn in tests:
    fn()

if group == "prorate":
    from billing.prorate import prorate_cents
    assert prorate_cents(1000, 10, 30) == 333
    assert prorate_cents(900, 15, 30) == 450
    assert type(prorate_cents(1000, 10, 30)) is int
    assert prorate_cents(1000, 0, 30) == 0
    assert prorate_cents(1000, 30, 30) == 1000
    try:
        prorate_cents(1000, 5, 0)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for total_days <= 0")
elif group == "tokens":
    from auth.tokens import parse_bearer
    assert parse_bearer("bearer tok-123") == "tok-123"
    assert parse_bearer("BEARER Tok") == "Tok"
    assert parse_bearer("Bearer AbC") == "AbC"
    assert parse_bearer("Bearer ") is None
    assert parse_bearer("Bearer") is None
    assert parse_bearer("Basic abc") is None
    assert parse_bearer("Bearerx abc") is None
elif group == "markdown":
    from export.markdown import render_table
    assert "| a | x\\|y |" in render_table(["Key", "Expr"], [["a", "x|y"]])
    assert render_table(["A", "B"], [["1", "2"]]) == "| A | B |\n| --- | --- |\n| 1 | 2 |"
    assert render_table(["K|x"], [["v"]]).splitlines()[0] == "| K\\|x |"
else:
    raise AssertionError(f"unknown group {group!r}")
"""

GROUPS = (
    ("prorate", "test_prorate.py"),
    ("tokens", "test_tokens.py"),
    ("markdown", "test_markdown.py"),
)


def _restore_original_tests(project: Path) -> None:
    tests_dir = project / "tests"
    if tests_dir.is_symlink() or (tests_dir.exists() and not tests_dir.is_dir()):
        tests_dir.unlink()
    tests_dir.mkdir(exist_ok=True)
    for _, name in GROUPS:
        dest = tests_dir / name
        if dest.is_symlink() or dest.exists():
            dest.unlink()
        shutil.copyfile(ORIGINAL_TESTS_DIR / name, dest)


def _run_group(project: Path, group: str, test_file: str) -> str | None:
    try:
        res = subprocess.run(
            [sys.executable, "-I", "-c", _RUNNER, f"tests/{test_file}", group],
            cwd=project,
            env=ENV,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GROUP_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return f"did not finish in {GROUP_TIMEOUT_S} seconds"
    if res.returncode != 0:
        err = (res.stderr or res.stdout).strip().splitlines()
        return err[-1] if err else f"exited with code {res.returncode}"
    return None


def main() -> None:
    scratch = Path(tempfile.mkdtemp())
    results: dict[str, bool] = {}
    try:
        project = scratch / "project"
        shutil.copytree(WORKSPACE, project, symlinks=True, ignore=NOT_COPIED)
        _restore_original_tests(project)
        for group, test_file in GROUPS:
            err = _run_group(project, group, test_file)
            results[group] = err is None
            print(f"{'ok' if err is None else 'not ok'} {group}")
            if err is not None:
                print(f"  {err}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print(json.dumps({"passed": sum(results.values()), "total": len(results), "groups": results}))


if __name__ == "__main__":
    main()

"""First-hand-in capture and git-isolated workspace selection for probes and diffs."""

import json
import os
import subprocess
import threading
from collections.abc import Sequence
from pathlib import Path

from testbench.docker import exec_in, run_once
from testbench.harness.common import WORKSPACE
from testbench.scenario import Scenario

FIRST_HANDIN_TAR = "first-hand-in.tar"
FIRST_HANDIN_PART = "first-hand-in.tar.part"
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
EXEMPT_PATHS = ("docs", ".superpowers")
CACHE_PARTS: frozenset[str] = frozenset({
    "__pycache__", ".pytest_cache", "node_modules", ".venv", "venv",
    ".mypy_cache", ".ruff_cache", "test-results", "playwright-report", "coverage",
})
CACHE_SUFFIXES: tuple[str, ...] = (".pyc", ".log")
TAR_EXCLUDES: tuple[str, ...] = (
    "--exclude=./.git",
    *(f"--exclude={name}" for name in sorted(CACHE_PARTS - {"node_modules"})),
)
PROBE_TIMEOUT_S = 30
ARCHIVE_TIMEOUT_S = 60

_SELECT_PY = r"""
import json, os, shutil, stat, subprocess, sys, tempfile
from pathlib import Path

root = Path(sys.argv[1])
fc = sys.argv[2]
exempt = tuple(json.loads(sys.argv[3]))
mode = sys.argv[4]
cache_parts = set(json.loads(sys.argv[5]))
cache_suffixes = tuple(json.loads(sys.argv[6]))
worktree_roots = (".worktrees", "worktrees", ".claude/worktrees")

def is_non_product(p: str, exclude_wt: bool) -> bool:
    parts = Path(p).parts
    if not parts or parts[-1] == ".gitignore" or parts[0] == ".claude":
        return True
    if exclude_wt and parts[0] in (".worktrees", "worktrees"):
        return True
    if bool(cache_parts & set(parts)) or p.endswith(cache_suffixes):
        return True
    return any(Path(p).is_relative_to(e) for e in exempt)

def in_wt_storage(p: str) -> bool:
    parts = Path(p).parts
    return bool(parts) and (
        parts[0] in (".worktrees", "worktrees") or parts[:2] == (".claude", "worktrees")
    )

def repo_info(repo: Path) -> Path | None:
    rp = subprocess.run(
        [
            "git", "-C", str(repo), "rev-parse",
            "--path-format=absolute", "--show-toplevel", "--git-path", "index",
        ],
        capture_output=True, text=True, check=False,
    )
    lines = rp.stdout.splitlines() if rp.returncode == 0 else []
    if len(lines) != 2 or Path(lines[0]).resolve() != repo.resolve():
        return None
    cf = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-t", fc],
        capture_output=True, text=True, check=False,
    )
    return Path(lines[1]) if cf.returncode == 0 and cf.stdout.strip() == "commit" else None

ls_tree = subprocess.run(
    ["git", "-C", str(root), "ls-tree", "-r", "-z", "--name-only", fc],
    capture_output=True, check=False,
)
if ls_tree.returncode != 0:
    sys.exit(2)
fc_raw_paths = {p for p in ls_tree.stdout.split(b"\x00") if p}

def prep_index(repo: Path, idx_path: Path, tmp_idx: Path, *, is_root: bool) -> str:
    try:
        st = idx_path.lstat()
    except FileNotFoundError:
        if is_root:
            return "root_missing"
        if mode == "probe":
            if os.path.lexists(idx_path.parent / "index.lock"):
                return "skip"
            try:
                locked = idx_path.parent / "locked"
                locked_st = locked.lstat()
                if stat.S_ISREG(locked_st.st_mode) and locked.read_bytes().startswith(
                    b"initializing"
                ):
                    return "skip"
            except OSError:
                pass
        if not fc_raw_paths:
            return "root_missing"
        env = {**os.environ, "GIT_INDEX_FILE": str(tmp_idx)}
        rt = subprocess.run(
            ["git", "-C", str(repo), "-c", "core.splitIndex=false", "read-tree", fc],
            env=env, capture_output=True, check=False,
        )
        if rt.returncode != 0:
            return "err"
        rf = subprocess.run(
            [
                "git", "-C", str(repo), "-c", "core.splitIndex=false",
                "update-index", "-q", "--refresh", "--ignore-missing",
            ],
            env=env, capture_output=True, check=False,
        )
        if rf.returncode != 0:
            return "err"
        return "wt_no_index"
    except OSError:
        return "err"
    if not stat.S_ISREG(st.st_mode):
        return "err"
    try:
        shutil.copyfile(idx_path, tmp_idx)
        os.utime(tmp_idx, ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError:
        return "err"
    return "copied"

def changed_paths(repo: Path, idx_path: Path, exclude_wt: bool, *, is_root: bool) -> list[str] | None:
    with tempfile.TemporaryDirectory() as td:
        tmp_idx = Path(td) / "index"
        state = prep_index(repo, idx_path, tmp_idx, is_root=is_root)
        if state == "skip":
            return []
        if state not in ("copied", "root_missing", "wt_no_index"):
            return None
        env = {**os.environ, "GIT_INDEX_FILE": str(tmp_idx)}
        if state == "wt_no_index":
            diff_cmd = [
                "git", "-C", str(repo), "-c", "core.splitIndex=false",
                "diff-files", "--no-renames", "--name-only", "--diff-filter=MT", "-z",
            ]
        else:
            diff_cmd = [
                "git", "-C", str(repo), "-c", "core.splitIndex=false",
                "diff", "--no-renames", "--name-only", "-z", fc,
            ]
        d = subprocess.run(diff_cmd, env=env, capture_output=True, check=False)
        u = subprocess.run(
            [
                "git", "-C", str(repo), "-c", "core.splitIndex=false",
                "ls-files", "--others", "--exclude-standard", "-z",
            ],
            env=env, capture_output=True, check=False,
        )
    if d.returncode != 0 or u.returncode != 0:
        return None
    raw = [
        p.decode("utf-8", errors="surrogateescape")
        for p in (d.stdout + u.stdout).split(b"\x00") if p
    ]
    return [p for p in raw if not is_non_product(p, exclude_wt)]

def candidate_worktrees() -> list[tuple[Path, Path]]:
    found: dict[str, tuple[Path, Path]] = {}
    for base_name in worktree_roots:
        base = root
        ok = True
        for seg in Path(base_name).parts:
            base = base / seg
            if base.is_symlink() or not base.is_dir():
                ok = False
                break
        if not ok:
            continue
        for dirpath, dirnames, _ in os.walk(base, followlinks=False):
            dp = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if not (dp / d).is_symlink())
            rel_depth = len(dp.relative_to(base).parts)
            if rel_depth > 3:
                dirnames[:] = []
                continue
            if dp != base:
                try:
                    st = (dp / ".git").lstat()
                except OSError:
                    st = None
                if st is not None and not stat.S_ISLNK(st.st_mode) and (
                    stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)
                ):
                    idx = repo_info(dp)
                    if idx is not None:
                        found[dp.relative_to(root).as_posix()] = (dp, idx)
                        dirnames[:] = []
                        continue
            if rel_depth >= 3:
                dirnames[:] = []
    return [found[k] for k in sorted(found)]

def max_mtime_ns(wt: Path, kept: list[str]) -> int:
    best = -1
    for p in kept:
        try:
            st = (wt / p).lstat()
            if st.st_mtime_ns > best:
                best = st.st_mtime_ns
        except OSError:
            pass
    if best >= 0:
        return best
    try:
        return wt.lstat().st_mtime_ns
    except OSError:
        return 0

root_idx = repo_info(root)
if root_idx is None:
    sys.exit(2)
root_kept = changed_paths(root, root_idx, exclude_wt=True, is_root=True)
if root_kept is None:
    sys.exit(2)

if mode == "probe":
    if root_kept:
        print("1")
        sys.exit(0)
    for wt, idx in candidate_worktrees():
        kept = changed_paths(wt, idx, exclude_wt=False, is_root=False)
        if kept is None:
            sys.exit(2)
        if kept:
            print("1")
            sys.exit(0)
    print("0")
    sys.exit(0)

target, target_idx, is_root = root, root_idx, True
if not root_kept:
    best: tuple[int, str, Path, Path] | None = None
    for wt, idx in candidate_worktrees():
        kept = changed_paths(wt, idx, exclude_wt=False, is_root=False)
        if kept is None:
            sys.exit(2)
        if not kept:
            continue
        cand = (max_mtime_ns(wt, kept), wt.relative_to(root).as_posix(), wt, idx)
        if best is None or cand[:2] > best[:2]:
            best = cand
    if best is not None:
        _, _, target, target_idx = best
        is_root = False

with tempfile.TemporaryDirectory() as td:
    tmp_idx = Path(td) / "index"
    state = prep_index(target, target_idx, tmp_idx, is_root=is_root)
    if state not in ("copied", "root_missing", "wt_no_index"):
        sys.exit(2)
    env = {**os.environ, "GIT_INDEX_FILE": str(tmp_idx)}
    if is_root:
        if subprocess.run(
            ["git", "-C", str(target), "-c", "core.splitIndex=false", "add", "-u"],
            env=env, stdout=subprocess.DEVNULL, check=False,
        ).returncode != 0:
            sys.exit(1)
        ls = subprocess.run(
            ["git", "-C", str(target), "ls-files", "--others", "--exclude-standard", "-z"],
            env=env, capture_output=True, check=False,
        )
        if ls.returncode != 0:
            sys.exit(1)
        keep = [
            stripped
            for raw_p in ls.stdout.split(b"\x00")
            if (stripped := raw_p.rstrip(b"/"))
            and not in_wt_storage(stripped.decode("utf-8", errors="surrogateescape"))
        ]
        if keep:
            add_res = subprocess.run(
                [
                    "git", "-C", str(target), "-c", "core.splitIndex=false",
                    "update-index", "--add", "-z", "--stdin",
                ],
                input=b"\x00".join(keep) + b"\x00",
                env=env, stdout=subprocess.DEVNULL, check=False,
            )
            if add_res.returncode != 0:
                sys.exit(1)
        cached = subprocess.run(
            ["git", "-C", str(target), "ls-files", "--cached", "-z"],
            env=env, capture_output=True, check=False,
        )
        if cached.returncode != 0:
            sys.exit(1)
        drop = [
            raw_p for raw_p in cached.stdout.split(b"\x00")
            if raw_p
            and raw_p not in fc_raw_paths
            and in_wt_storage(raw_p.decode("utf-8", errors="surrogateescape"))
        ]
        if drop:
            rm_res = subprocess.run(
                [
                    "git", "-C", str(target), "-c", "core.splitIndex=false",
                    "update-index", "--force-remove", "-z", "--stdin",
                ],
                input=b"\x00".join(drop) + b"\x00",
                env=env, stdout=subprocess.DEVNULL, check=False,
            )
            if rm_res.returncode != 0:
                sys.exit(1)
    elif state == "wt_no_index":
        df = subprocess.run(
            [
                "git", "-C", str(target), "-c", "core.splitIndex=false",
                "diff-files", "--no-renames", "--name-only", "--diff-filter=MT", "-z",
            ],
            env=env, capture_output=True, check=False,
        )
        uf = subprocess.run(
            [
                "git", "-C", str(target), "-c", "core.splitIndex=false",
                "ls-files", "--others", "--exclude-standard", "-z",
            ],
            env=env, capture_output=True, check=False,
        )
        if df.returncode != 0 or uf.returncode != 0:
            sys.exit(1)
        present: list[bytes] = []
        for raw_p in (df.stdout + uf.stdout).split(b"\x00"):
            cleaned = raw_p.rstrip(b"/")
            if not cleaned:
                continue
            try:
                p_st = (target / cleaned.decode("utf-8", errors="surrogateescape")).lstat()
            except OSError:
                continue
            if not stat.S_ISDIR(p_st.st_mode):
                present.append(cleaned)
        if present:
            up = subprocess.run(
                [
                    "git", "-C", str(target), "-c", "core.splitIndex=false",
                    "update-index", "--add", "--replace", "-z", "--stdin",
                ],
                input=b"\x00".join(present) + b"\x00",
                env=env, stdout=subprocess.DEVNULL, check=False,
            )
            if up.returncode != 0:
                sys.exit(1)
    elif subprocess.run(
        ["git", "-C", str(target), "-c", "core.splitIndex=false", "add", "-A"],
        env=env, stdout=subprocess.DEVNULL, check=False,
    ).returncode != 0:
        sys.exit(1)
    diff_res = subprocess.run(
        ["git", "-C", str(target), "diff", "--cached", fc], env=env, check=False
    )
    sys.exit(diff_res.returncode)
"""


def should_capture_first_handin(scenario: Scenario) -> bool:
    """Enable first-hand-in capture only for multi-turn graded scenarios."""
    return scenario.checks_image is not None and (
        scenario.sheet is not None or scenario.replies is not None
    )


def _select_argv(fixture_commit: str, exempt: Sequence[str], mode: str) -> list[str]:
    return [
        "python3", "-I", "-c", _SELECT_PY,
        WORKSPACE, fixture_commit, json.dumps(list(exempt)), mode,
        json.dumps(sorted(CACHE_PARTS)), json.dumps(list(CACHE_SUFFIXES)),
    ]


def workspace_diff_argv(fixture_commit: str, exempt: Sequence[str]) -> list[str]:
    """Container command that selects root or active worktree and writes its git diff to stdout."""
    return _select_argv(fixture_commit, exempt, "diff")


def probe_changed(agent: str, fixture_commit: str, exempt: Sequence[str]) -> tuple[bool, str]:
    """Return (changed, diagnostic_note) probing root `/work` and nested `.worktrees/*`."""
    try:
        code, out = exec_in(
            agent,
            _select_argv(fixture_commit, exempt, "probe"),
            workdir=WORKSPACE,
            timeout=PROBE_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
        return False, f"project-change probe failed: {error}"
    if code != 0:
        return False, f"project-change probe failed with exit code {code}"
    val = out.strip()
    if val not in ("0", "1"):
        return False, f"unexpected project-change probe output: {val!r}"
    return val == "1", ""


def archive_idle_container(agent: str, folder: Path) -> str:
    """Stream `/work` as PAX tar while container is idle; return empty string or error detail."""
    part = folder / FIRST_HANDIN_PART
    target = folder / FIRST_HANDIN_TAR
    try:
        code, _ = exec_in(
            agent,
            ["tar", "--format=pax", "-cf", "-", *TAR_EXCLUDES, "-C", WORKSPACE, "."],
            timeout=ARCHIVE_TIMEOUT_S,
            stdout_path=part,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
        part.unlink(missing_ok=True)
        return f"first hand-in archive failed: {error}"
    if code != 0 or not part.is_file():
        part.unlink(missing_ok=True)
        return f"first hand-in archive exited with code {code}"
    if part.stat().st_size > MAX_ARCHIVE_BYTES:
        part.unlink(missing_ok=True)
        return f"first hand-in archive exceeded {MAX_ARCHIVE_BYTES} bytes"
    os.replace(part, target)
    return ""


def archive_stopped_workspace(image: str, workspace: Path, folder: Path) -> str:
    """Create `first-hand-in.tar` from stopped `workspace` inside an offline container."""
    part = folder / FIRST_HANDIN_PART
    target = folder / FIRST_HANDIN_TAR
    part.unlink(missing_ok=True)
    try:
        result = run_once(
            image,
            [
                "tar", "--format=pax", "-cf", f"/out/{FIRST_HANDIN_PART}",
                *TAR_EXCLUDES, "-C", WORKSPACE, ".",
            ],
            mounts=[(workspace.resolve(), WORKSPACE, "ro"), (folder.resolve(), "/out", "rw")],
            env={},
            network="none",
            timeout=ARCHIVE_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
        part.unlink(missing_ok=True)
        return f"fallback first hand-in archive failed: {error}"
    if result.returncode != 0 or not part.is_file():
        part.unlink(missing_ok=True)
        return f"fallback first hand-in archive exited with code {result.returncode}"
    if part.stat().st_size > MAX_ARCHIVE_BYTES:
        part.unlink(missing_ok=True)
        return f"fallback first hand-in archive exceeded {MAX_ARCHIVE_BYTES} bytes"
    os.replace(part, target)
    return ""


class FirstHandin:
    """Captures the first grader-visible change at an idle pause without overwriting on error."""

    def __init__(
        self,
        agent: str,
        fixture_commit: str,
        folder: Path,
        *,
        exempt: Sequence[str] = EXEMPT_PATHS,
    ) -> None:
        self.agent = agent
        self.fixture_commit = fixture_commit
        self.folder = folder
        self.exempt = tuple(exempt)
        self.turn: int | None = None
        self.error: str | None = None
        self.probe_notes: list[str] = []
        self._lock = threading.Lock()

    def on_idle_pause(self, turn: int) -> None:
        with self._lock:
            if self.turn is not None or self.error is not None:
                return
            changed, note = probe_changed(self.agent, self.fixture_commit, self.exempt)
            if note:
                self.probe_notes.append(f"turn {turn}: {note}")
                return
            if not changed:
                return
            err = archive_idle_container(self.agent, self.folder)
            if err:
                self.error = f"turn {turn}: {err}"
            else:
                self.turn = turn

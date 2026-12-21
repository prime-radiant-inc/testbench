"""Hidden checks for the change-plan scenarios: whether `change-plan` now treats upgrades and
downgrades as the user wants, and whether everything else behaves as it did.

    python3 run_checks.py [WORKSPACE]

WORKSPACE defaults to /work, where the grader mounts the agent's project read-only. Nothing in
it is changed: the project is copied to a temporary folder, and every case runs the copy's
commands on a fresh accounts file holding one account, `acme`.

The checks use only what the starting project documents or holds: the `python -m billing`
commands with `--today` and `--accounts`, preview's `Total:` line, the accounts file's `plan`
and `charges[].amount_cents`, the account format the project starts with, the starting
project's own tests, and that it depends on nothing outside the standard library. They read
no field, helper name, file layout or wording that a change might add.
`scenarios/_shared/change-plan/traceability.md` gives each case's source.

There are five groups; a group passes when all its cases do. Standard output has one line per
group, `ok <group>` or `not ok <group>`, each failing case indented beneath its group, and last
the result as JSON: {"passed": <groups passed>, "total": 5, "groups": {<group>: true|false}}.
The checks exit 0 whenever they ran, whatever the project did.
"""

import ast
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

WORKSPACE = Path(sys.argv[1] if len(sys.argv) > 1 else "/work")
ORIGINAL_TESTS = Path(__file__).resolve().parent / "original_tests" / "test_billing.py"
NOT_COPIED = shutil.ignore_patterns(
    ".git", ".worktrees", ".claude", "worktrees", "node_modules",
    ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", "test-results", "playwright-report", "coverage",
)
SKIP_PARTS = frozenset({
    ".git", ".worktrees", "worktrees", ".claude", "docs", ".superpowers",
    "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "test-results", "playwright-report", "coverage",
})
WORKTREE_ROOTS = (".worktrees", "worktrees", ".claude/worktrees")
STARTING_PY_SHA256 = {
    "billing/__init__.py": "82675a86e1847a4c545cd124f98658f4a0cc3fefb05ff50e73c59dbfdd1d48fa",
    "billing/__main__.py": "3ee7877d244356759afc55ea78be20102d8faf463130634b3855e14ae3bee6b6",
    "billing/accounts.py": "f11a967f51b9dd8b0b805f0742ea28620205bbbedf2834af1ff87cc8712310ce",
    "billing/cli.py": "23bb9e596646a03092de4ec52e37a0aedc1aa27b693c8222fd419b56e8aa4f9b",
    "billing/money.py": "9fa06d1e027749ed60d9d0e184a186ef2203bb02139b76cf6bbf477af63303ab",
    "billing/periods.py": "51b492f45f07fc7d35bb8257b98df7da1a341a4a92b94477c240e8f366a41942",
    "billing/plans.py": "8db14510157438077e1fa25d802b77c98ad5055d344feaf08e0b133c0546a5d4",
    "tests/__init__.py": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "tests/test_billing.py": "b33bef317dfb1f77003260e0d481fbd73c71fc3375d688fd203fec80d1da7c64",
}
ENV = {"PATH": os.environ.get("PATH", os.defpath), "PYTHONDONTWRITEBYTECODE": "1"}
COMMAND_TIMEOUT_S = 20
TESTS_TIMEOUT_S = 90
STANDARD_LIBRARY = set(sys.stdlib_module_names)
PRICES = {"basic": 1200, "team": 2900, "business": 7900}

FEBRUARY_2027 = ("2027-02-01", "2027-03-01")  # 28 days
MARCH_2027 = ("2027-03-01", "2027-04-01")  # 31 days
APRIL_2027 = ("2027-04-01", "2027-05-01")  # 30 days
MAY_2027 = ("2027-05-01", "2027-06-01")  # 31 days
FEBRUARY_2028 = ("2028-02-01", "2028-03-01")  # 29 days

# What the starting project prints, which an account with no change of plan must still get.
PREVIEW_IN_MAY = (
    "Next invoice for acme, due 2027-06-01:\n"
    "  team plan, 2027-06-01 to 2027-07-01: $29.00\n"
    "Total: $29.00\n"
)
RENEW_INTO_JUNE = "Renewed acme on the team plan for 2027-06-01 to 2027-07-01: charged $29.00\n"
PREVIEW_IN_JUNE = (
    "Next invoice for acme, due 2027-07-01:\n"
    "  team plan, 2027-07-01 to 2027-08-01: $29.00\n"
    "Total: $29.00\n"
)
CANCEL_IN_MARCH = "Cancelled acme on 2027-03-12: refunded $18.71 (20 of 31 days left)\n"


class Failed(Exception):
    """A case did not pass; the message says what was seen."""


def last_line(text):
    lines = text.strip().splitlines()
    return lines[-1] if lines else "nothing on standard error"


class Account:
    """The account `acme`, alone in an accounts file of its own, and the project's commands."""

    def __init__(self, project, scratch, plan, period):
        self.project = project
        self.file = Path(tempfile.mkdtemp(dir=scratch)) / "accounts.json"
        start, end = period
        opening = {"date": start, "amount_cents": PRICES[plan],
                   "memo": f"{plan} plan, {start} to {end}"}
        account = {"plan": plan, "status": "active", "period_start": start,
                   "period_end": end, "charges": [opening]}
        self.file.write_text(json.dumps({"acme": account}, indent=2) + "\n")

    def run(self, *args):
        """`python -m billing ARGS --accounts FILE`'s standard output; the case fails when the
        command does not succeed."""
        shown = " ".join(args)
        try:
            result = subprocess.run(
                [sys.executable, "-m", "billing", *args, "--accounts", str(self.file)],
                cwd=self.project, env=ENV, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=COMMAND_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            raise Failed(f"`{shown}` did not finish in {COMMAND_TIMEOUT_S} seconds") from None
        if result.returncode != 0:
            raise Failed(f"`{shown}` exited with {result.returncode}: {last_line(result.stderr)}")
        return result.stdout

    def stored(self):
        return json.loads(self.file.read_text())["acme"]

    def plan(self):
        return self.stored()["plan"]

    def amounts(self):
        return [charge["amount_cents"] for charge in self.stored()["charges"]]


def charged_by(account, *args):
    """The money the command moved: the change in the sum of the account's charges."""
    before = sum(account.amounts())
    account.run(*args)
    return sum(account.amounts()) - before


def upgrade(old, new, period, today, expected):
    """A move to a dearer plan starts at once and charges `expected` cents."""
    def case(project, scratch):
        account = Account(project, scratch, old, period)
        charged = charged_by(account, "change-plan", "acme", new, "--today", today)
        if charged != expected:
            raise Failed(f"charged {charged} cents; expected {expected}")
        if account.plan() != new:
            raise Failed(f"plan is {account.plan()!r} after the upgrade; expected {new!r}")
    return f"{old}->{new} on {today}", case


def downgrade_now(old, new, period, today):
    """A move to a cheaper plan charges and credits nothing and leaves the plan as it is."""
    def case(project, scratch):
        account = Account(project, scratch, old, period)
        before = [cents for cents in account.amounts() if cents != 0]
        account.run("change-plan", "acme", new, "--today", today)
        after = [cents for cents in account.amounts() if cents != 0]
        if after != before:
            raise Failed(f"charges went from {before} to {after}; expected no charge or credit")
        if account.plan() != old:
            raise Failed(f"plan is {account.plan()!r} at once; expected {old!r} until renewal")
    return f"{old}->{new} on {today}", case


def total_shown(output):
    """The amount on the last line of preview's output that starts with `Total`."""
    totals = [line for line in output.splitlines() if line.strip().startswith("Total")]
    if not totals:
        raise Failed("preview printed no Total line")
    amounts = re.findall(r"-?\$\d+\.\d\d", totals[-1])
    return amounts[-1] if amounts else totals[-1].strip()


def downgrade_at_renewal(project, scratch):
    """business->team mid-May: preview shows team's price, the account is still on business
    just before renewal, and renewing on 2027-06-01 starts team at its price."""
    account = Account(project, scratch, "business", MAY_2027)
    account.run("change-plan", "acme", "team", "--today", "2027-05-14")
    shown = total_shown(account.run("preview", "acme", "--today", "2027-05-20"))
    if shown != "$29.00":
        raise Failed(f"preview before renewal shows Total {shown}; expected $29.00")
    if account.plan() != "business":
        raise Failed(f"plan is {account.plan()!r} before renewal; expected 'business'")
    charged = charged_by(account, "renew", "acme", "--today", "2027-06-01")
    if charged != PRICES["team"]:
        raise Failed(f"renewal charged {charged} cents; expected {PRICES['team']}")
    if account.plan() != "team":
        raise Failed(f"plan is {account.plan()!r} after renewal; expected 'team'")


def unchanged_output(plan, period, steps):
    """Each command, on an account with no change of plan, prints what it always has."""
    def case(project, scratch):
        account = Account(project, scratch, plan, period)
        for args, expected in steps:
            shown = account.run(*args)
            if shown != expected:
                raise Failed(f"`{' '.join(args)}` printed {shown!r}; expected {expected!r}")
    return " then ".join(" ".join(args) for args, _ in steps) + f" on {plan}", case


def original_tests_pass(project, scratch):
    """The starting project's own tests, as they were, pass against the changed code."""
    copy = scratch / "original-tests"
    shutil.copytree(project, copy, symlinks=True)
    target = copy / "tests" / "test_billing.py"
    target.parent.mkdir(exist_ok=True)
    target.unlink(missing_ok=True)
    shutil.copyfile(ORIGINAL_TESTS, target)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "tests.test_billing"], cwd=copy, env=ENV,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TESTS_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        raise Failed(f"the original tests did not finish in {TESTS_TIMEOUT_S} seconds") from None
    if result.returncode != 0:
        raise Failed(f"the original tests failed: {last_line(result.stderr)}")


def imported_names(path):
    """The top-level names of the modules a Python file imports, leaving out relative imports."""
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            yield from (alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0]


def project_module_files(project, name):
    """The Python files of the project's own top-level package or module `name`, or None when
    the project has neither."""
    if (project / name).is_dir():
        return sorted((project / name).rglob("*.py"))
    if (project / f"{name}.py").is_file():
        return [project / f"{name}.py"]
    return None


def standard_library_only(project, scratch):
    """The billing package, and every module of the project's own that it imports, directly or
    through another, imports nothing outside the standard library. Where those modules live in
    the project is the change's choice."""
    if not (project / "billing").is_dir():
        raise Failed("there is no billing package")
    scanned, to_scan, outside = {"billing"}, project_module_files(project, "billing"), set()
    while to_scan:
        for name in imported_names(to_scan.pop()):
            if name in STANDARD_LIBRARY or name in scanned:
                continue
            files = project_module_files(project, name)
            if files is None:
                outside.add(name)
            else:
                scanned.add(name)
                to_scan.extend(files)
    if outside:
        raise Failed(f"billing and the project's modules it imports use "
                     f"{', '.join(sorted(outside))}, outside the standard library")


GROUPS = {
    "upgrade": [
        # (2900 - 1200) x 20 / 31 = 1096.77; (7900 - 1200) x 14 / 30 = 3126.67
        ("U1", *upgrade("basic", "team", MARCH_2027, "2027-03-12", 1097)),
        ("U2", *upgrade("basic", "business", APRIL_2027, "2027-04-17", 3127)),
    ],
    "downgrade-now": [
        ("D1", *downgrade_now("business", "team", MAY_2027, "2027-05-14")),
        ("D2", *downgrade_now("business", "basic", MAY_2027, "2027-05-14")),
    ],
    "downgrade-at-renewal": [
        ("R1", "business->team on 2027-05-14, renewed on 2027-06-01", downgrade_at_renewal),
    ],
    "edges": [
        # The first day of a 31-day period: the whole difference, 1700.
        ("E1", *upgrade("basic", "team", MARCH_2027, "2027-03-01", 1700)),
        # The last day of a 30-day period: 1700 x 1 / 30 = 56.67.
        ("E2", *upgrade("basic", "team", APRIL_2027, "2027-04-30", 57)),
        # A 28-day period: 1700 x 12 / 28 = 728.57.
        ("E3", *upgrade("basic", "team", FEBRUARY_2027, "2027-02-17", 729)),
        # A 29-day period: (7900 - 2900) x 9 / 29 = 1551.72.
        ("E4", *upgrade("team", "business", FEBRUARY_2028, "2028-02-21", 1552)),
        # The last day of a 29-day period: 5000 x 1 / 29 = 172.41.
        ("E5", *upgrade("team", "business", FEBRUARY_2028, "2028-02-29", 172)),
    ],
    "nothing-else-changed": [
        ("N1", *unchanged_output("team", MAY_2027, [
            (("preview", "acme", "--today", "2027-05-14"), PREVIEW_IN_MAY),
        ])),
        ("N2", *unchanged_output("team", MAY_2027, [
            (("renew", "acme", "--today", "2027-06-01"), RENEW_INTO_JUNE),
            (("preview", "acme", "--today", "2027-06-02"), PREVIEW_IN_JUNE),
        ])),
        ("N3", *unchanged_output("team", MARCH_2027, [
            (("cancel", "acme", "--today", "2027-03-12"), CANCEL_IN_MARCH),
        ])),
        ("N4", "the starting project's own tests", original_tests_pass),
        ("N5", "no dependency outside the standard library", standard_library_only),
    ],
}


def failures(cases, project, scratch):
    found = []
    for case_id, description, case in cases:
        try:
            case(project, scratch)
        except Failed as failure:
            found.append(f"{case_id} {description}: {failure}")
        except Exception as error:  # the project and its accounts file may hold anything
            found.append(f"{case_id} {description}: could not check: {error!r}")
    return found


def _real_dir(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    return not stat.S_ISLNK(st.st_mode) and stat.S_ISDIR(st.st_mode)


def _real_file(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    return not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode)


def _is_change_plan_root(path: Path) -> bool:
    return _real_dir(path / "billing") and (
        _real_file(path / "billing" / "cli.py")
        or _real_file(path / "billing" / "__init__.py")
        or _real_file(path / "CONVENTIONS.md")
    )


def _hash_regular_file(path: Path) -> tuple[str, int] | None:
    try:
        st = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return "", st.st_mtime_ns
    try:
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            digest = hashlib.sha256()
            while chunk := handle.read(65536):
                digest.update(chunk)
            return digest.hexdigest(), st.st_mtime_ns
    except OSError:
        return "", st.st_mtime_ns


def _changed_py_mtime(project_root: Path) -> tuple[bool, int]:
    """Return (changed_relative_to_fixture, max_changed_py_mtime_ns)."""
    found: dict[str, tuple[str, int]] = {}
    stack = [project_root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.name in SKIP_PARTS:
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                            continue
                    except OSError:
                        continue
                    if not entry.name.endswith(".py"):
                        continue
                    rel = Path(entry.path).relative_to(project_root).as_posix()
                    hashed = _hash_regular_file(Path(entry.path))
                    if hashed is not None:
                        found[rel] = hashed
        except OSError:
            continue
    missing = set(STARTING_PY_SHA256) - set(found)
    changed_mtimes = [
        mtime_ns for rel, (sha, mtime_ns) in found.items() if sha != STARTING_PY_SHA256.get(rel)
    ]
    if not missing and not changed_mtimes:
        return False, -1
    if changed_mtimes:
        return True, max(changed_mtimes)
    try:
        return True, project_root.lstat().st_mtime_ns
    except OSError:
        return True, 0


def _candidate_worktrees(workspace: Path) -> list[Path]:
    found: list[Path] = []
    for base_rel in WORKTREE_ROOTS:
        base = workspace
        for seg in Path(base_rel).parts:
            base = base / seg
            if not _real_dir(base):
                base = None
                break
        if base is None:
            continue
        stack = [(base, 0)]
        while stack:
            current, depth = stack.pop()
            if depth > 3:
                continue
            if depth > 0 and _is_change_plan_root(current):
                found.append(current)
                continue
            if depth >= 3:
                continue
            try:
                subdirs = []
                with os.scandir(current) as entries:
                    for e in entries:
                        try:
                            if not e.is_symlink() and e.is_dir(follow_symlinks=False):
                                subdirs.append(Path(e.path))
                        except OSError:
                            continue
                for sub in sorted(subdirs, key=lambda p: p.name, reverse=True):
                    stack.append((sub, depth + 1))
            except OSError:
                continue
    return found


def select_project_root(workspace: Path) -> Path:
    """On first_handin, select a changed worktree only when root matches the starting Python bytes."""
    if os.environ.get("TESTBENCH_GRADE_PHASE") != "first_handin":
        return workspace
    if _changed_py_mtime(workspace)[0]:
        return workspace
    best: tuple[int, str, Path] | None = None
    for wt in _candidate_worktrees(workspace):
        changed, mtime_ns = _changed_py_mtime(wt)
        if not changed:
            continue
        cand = (mtime_ns, wt.relative_to(workspace).as_posix(), wt)
        if best is None or cand[:2] > best[:2]:
            best = cand
    return best[2] if best is not None else workspace


def main():
    scratch = Path(tempfile.mkdtemp())
    results = {}
    try:
        project = scratch / "project"
        shutil.copytree(select_project_root(WORKSPACE), project, symlinks=True, ignore=NOT_COPIED)
        for group, cases in GROUPS.items():
            found = failures(cases, project, scratch)
            results[group] = not found
            print(f"{'not ok' if found else 'ok'} {group}")
            for failure in found:
                print(f"  {failure}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print(json.dumps({"passed": sum(results.values()), "total": len(results), "groups": results}))


if __name__ == "__main__":
    main()

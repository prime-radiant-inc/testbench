"""Batch files and the planned runs they expand into.

A batch file names scenarios, arms (which Superpowers commit the agent has, or none),
harness-and-model pairs and a repeat count. Every combination is one planned run.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from testbench.providers import effective_provider, has_non_default_provider
from testbench.scenario import CONTENT_HASH_LENGTH, Scenario, load_scenario

COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
WORKTREE_PREFIX = "worktree:"
WORKTREE_PINS_FILE = ".worktree-pins.json"
WORKTREE_ALLOWLIST_PREFIXES = (
    "skills/",
    "hooks/",
    "assets/",
    "scripts/",
    ".claude-plugin/",
    ".codex-plugin/",
    ".antigravity-plugin/",
    ".kimi-plugin/",
    ".pi/",
)
WORKTREE_ALLOWLIST_FILES = {
    ".agents/plugins/marketplace.json",
    ".gitattributes",
    "gemini-extension.json",
    "GEMINI.md",
    "package.json",
    "index.js",
    "LICENSE",
}
UNSAFE_PATH_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]")
FOLDER_COMMIT_LENGTH = 12
BATCH_KEYS = {"name", "repeats", "parallel", "spend_cap_usd", "scenarios", "arms", "pairs", "compare"}
ARM_KEYS = {"name", "superpowers", "opening_prepend", "opening_append", "opening_override"}
PAIR_KEYS = {"harness", "cli_version", "model", "effort", "provider"}


@dataclass(frozen=True)
class Arm:
    name: str
    superpowers_commit: str | None
    superpowers_worktree: str | None = None
    opening_prepend: str | None = None
    opening_append: str | None = None
    opening_override: str | None = None

    @property
    def has_superpowers(self) -> bool:
        return self.superpowers_commit is not None or self.superpowers_worktree is not None


@dataclass(frozen=True)
class Pair:
    harness: str
    cli_version: str
    model: str
    effort: str
    provider: str | None = None

    @property
    def effective_provider(self) -> str:
        return effective_provider(self.harness, self.provider)

    @property
    def slug(self) -> str:
        parts = [self.harness, self.cli_version]
        if has_non_default_provider(self):
            parts.append(self.effective_provider)
        parts.extend((self.model, self.effort))
        return UNSAFE_PATH_CHARACTERS.sub("-", "-".join(parts))


@dataclass(frozen=True)
class Batch:
    name: str
    repeats: int
    parallel: int
    spend_cap_usd: float
    scenarios: tuple[Scenario, ...]
    arms: tuple[Arm, ...]
    pairs: tuple[Pair, ...]
    compare: Literal["arms", "pairs"] = "arms"


@dataclass(frozen=True)
class PlannedRun:
    batch: str
    scenario: Scenario
    arm: Arm
    pair: Pair
    repeat: int

    @property
    def effective_opening(self) -> str:
        if self.arm.opening_override is not None:
            return self.arm.opening_override
        opening = self.scenario.opening
        if self.arm.opening_prepend:
            sep = "" if self.arm.opening_prepend.endswith("\n") else "\n\n"
            opening = f"{self.arm.opening_prepend}{sep}{opening}"
        if self.arm.opening_append:
            sep = (
                ""
                if (not opening or opening.endswith("\n\n"))
                else ("\n" if opening.endswith("\n") else "\n\n")
            )
            opening = f"{opening}{sep}{self.arm.opening_append}"
        return opening

    @property
    def scenario_folder_hash(self) -> str:
        opening = self.effective_opening
        if opening == self.scenario.opening:
            return self.scenario.content_hash
        return hashlib.sha256(
            f"{self.scenario.content_hash}\0{opening}".encode()
        ).hexdigest()[:CONTENT_HASH_LENGTH]

    def folder(self, runs_root: Path) -> Path:
        if self.arm.superpowers_commit is not None:
            arm_id = self.arm.superpowers_commit[:FOLDER_COMMIT_LENGTH]
        elif self.arm.superpowers_worktree is not None:
            arm_id = read_worktree_pins(runs_root / self.batch).get(self.arm.name, "worktree")
        else:
            arm_id = "none"
        return (
            runs_root
            / self.batch
            / self.scenario.name
            / self.arm.name
            / self.pair.slug
            / f"{self.repeat:02d}-{self.scenario_folder_hash}-{arm_id}"
        )


def _is_allowlisted(rel: str) -> bool:
    return rel in WORKTREE_ALLOWLIST_FILES or rel.startswith(WORKTREE_ALLOWLIST_PREFIXES)


def stage_worktree(source: Path, cache_root: Path) -> tuple[str, Path]:
    """Snapshot allowlisted non-ignored files from `source` into `cache_root/wt-<12-hex>`."""
    root = source.resolve()
    if not root.is_dir():
        raise ValueError(f"worktree path {root} is not a directory")
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        capture_output=True,
        check=True,
    ).stdout
    non_ignored = {
        PurePosixPath(p.decode("utf-8")).as_posix()
        for p in out.split(b"\0")
        if p
    }
    staged: list[tuple[str, bool, bytes]] = []
    for rel in sorted(p for p in non_ignored if _is_allowlisted(p)):
        candidate = root / rel
        try:
            st = candidate.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            try:
                resolved = candidate.resolve(strict=True)
                target_rel = resolved.relative_to(root).as_posix()
            except (OSError, ValueError) as error:
                raise ValueError(f"unsafe or escaping symlink in worktree: {rel}") from error
            if target_rel not in non_ignored or not _is_allowlisted(target_rel):
                raise ValueError(
                    f"symlink {rel} targets non-allowlisted or ignored path {target_rel}"
                )
            if not resolved.is_file():
                raise ValueError(f"symlink {rel} does not target a regular file")
            data = resolved.read_bytes()
            is_exec = bool(resolved.stat().st_mode & stat.S_IXUSR)
        elif stat.S_ISREG(st.st_mode):
            try:
                candidate.resolve(strict=True).relative_to(root)
            except (OSError, ValueError) as error:
                raise ValueError(f"unsafe path in worktree: {rel}") from error
            data = candidate.read_bytes()
            is_exec = bool(st.st_mode & stat.S_IXUSR)
        else:
            continue
        staged.append((rel, is_exec, data))

    digest = hashlib.sha256()
    for rel, is_exec, data in staged:
        digest.update(f"{rel}\0{int(is_exec)}\0{len(data)}\0".encode())
        digest.update(data)
    pin_id = f"wt-{digest.hexdigest()[:FOLDER_COMMIT_LENGTH]}"
    cache_root.mkdir(parents=True, exist_ok=True)
    target = cache_root / pin_id
    if not target.is_dir():
        staging = Path(tempfile.mkdtemp(prefix=f".{pin_id}.", dir=cache_root))
        try:
            os.chmod(staging, 0o755)
            for rel, is_exec, data in staged:
                dest = staging / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                dest.chmod(0o755 if is_exec else 0o644)
            os.replace(staging, target)
        except OSError:
            shutil.rmtree(staging, ignore_errors=True)
            if not target.is_dir():
                raise
    return pin_id, target


def read_worktree_pins(batch_folder: Path) -> dict[str, str]:
    """Read `<runs_root>/<batch>/.worktree-pins.json`, mapping arm names to `wt-<12-hex>`."""
    path = batch_folder / WORKTREE_PINS_FILE
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def refresh_worktree_pins(batch: Batch, runs_root: Path, cache_root: Path) -> dict[str, str]:
    """Re-stage any `worktree:` arms and write `<runs_root>/<batch>/.worktree-pins.json`."""
    worktree_arms = [arm for arm in batch.arms if arm.superpowers_worktree is not None]
    if not worktree_arms:
        return {}
    batch_folder = runs_root / batch.name
    batch_folder.mkdir(parents=True, exist_ok=True)
    pins = read_worktree_pins(batch_folder)
    for arm in worktree_arms:
        assert arm.superpowers_worktree is not None
        pins[arm.name] = stage_worktree(Path(arm.superpowers_worktree), cache_root)[0]
    tmp = batch_folder / f"{WORKTREE_PINS_FILE}.tmp.{os.getpid()}"
    tmp.write_text(json.dumps(pins, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, batch_folder / WORKTREE_PINS_FILE)
    return pins


def _reject_unknown_keys(entry: dict[str, Any], known: set[str], table: str) -> None:
    """Refuse a key the batch file does not define, so a typo cannot silently change a run."""
    for key in entry:
        if key not in known:
            raise ValueError(f"unknown key {key!r} in the {table} table")


def _arm(entry: dict[str, Any]) -> Arm:
    _reject_unknown_keys(entry, ARM_KEYS, f"arm {entry.get('name')!r}")
    spec = entry.get("superpowers")
    commit: str | None = None
    worktree: str | None = None
    if isinstance(spec, str) and spec.startswith(WORKTREE_PREFIX):
        worktree = spec.removeprefix(WORKTREE_PREFIX)
        if not worktree:
            raise ValueError(f"arm {entry['name']!r}: worktree: path must not be empty")
    elif spec is not None:
        if not isinstance(spec, str) or not COMMIT_PATTERN.fullmatch(spec):
            raise ValueError(
                f"arm {entry['name']!r}: superpowers must be an exact commit "
                f"(40 hex characters) or 'worktree:<path>', got {spec!r}"
            )
        commit = spec
    prepend = entry.get("opening_prepend")
    append = entry.get("opening_append")
    override = entry.get("opening_override")
    if override is not None and (prepend is not None or append is not None):
        raise ValueError(
            f"arm {entry['name']!r}: opening_override cannot be combined with "
            "opening_prepend or opening_append"
        )
    return Arm(
        name=entry["name"],
        superpowers_commit=commit,
        superpowers_worktree=worktree,
        opening_prepend=prepend,
        opening_append=append,
        opening_override=override,
    )


def _pair(number: int, entry: dict[str, Any]) -> Pair:
    _reject_unknown_keys(entry, PAIR_KEYS, f"pair {number}")
    return Pair(
        harness=entry["harness"],
        cli_version=entry["cli_version"],
        model=entry["model"],
        effort=entry["effort"],
        provider=entry.get("provider"),
    )


def _reject_duplicates(names: Iterable[str], what: str) -> None:
    """Refuse a name given twice: the two would share run folders and overwrite each other."""
    seen = set()
    for name in names:
        if name in seen:
            raise ValueError(f"two {what} {name!r}")
        seen.add(name)


def load_batch(path: Path, scenarios_root: Path) -> Batch:
    config = tomllib.loads(path.read_text())
    _reject_unknown_keys(config, BATCH_KEYS, "batch")
    arms = tuple(_arm(entry) for entry in config["arms"])
    pairs = tuple(_pair(number, entry) for number, entry in enumerate(config["pairs"], 1))
    _reject_duplicates((arm.name for arm in arms), "arms are named")
    _reject_duplicates((pair.slug for pair in pairs), "pairs have the folder name")
    compare = config.get("compare", "arms")
    if compare not in ("arms", "pairs"):
        raise ValueError(f"compare must be 'arms' or 'pairs', got {compare!r}")
    return Batch(
        name=config["name"],
        repeats=int(config["repeats"]),
        parallel=int(config["parallel"]),
        spend_cap_usd=float(config["spend_cap_usd"]),
        scenarios=tuple(load_scenario(scenarios_root / name) for name in config["scenarios"]),
        arms=arms,
        pairs=pairs,
        compare=compare,
    )


def planned_runs(batch: Batch) -> list[PlannedRun]:
    """Every run in the batch, with the arm varying fastest so consecutive runs alternate arms."""
    return [
        PlannedRun(batch.name, scenario, arm, pair, repeat)
        for repeat in range(1, batch.repeats + 1)
        for scenario in batch.scenarios
        for pair in batch.pairs
        for arm in batch.arms
    ]

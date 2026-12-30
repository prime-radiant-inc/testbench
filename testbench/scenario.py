"""Scenarios: folders that each describe one situation to put a coding agent in.

A scenario folder holds `scenario.toml`, `opening.md` (the first message the agent is given),
an optional `fixture/` the workspace starts from, and optional hidden `checks/` that grade
what the agent built. An optional `user.toml` makes the scenario a conversation. When it holds
`replies`, the user is scripted: those are the user's words after the opening, said in order.
When it does not, it is a fact sheet (see `testbench.sheet`) the user answers from.
"""

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard

from testbench.sheet import Sheet, read_sheet

CONTENT_HASH_LENGTH = 16


@dataclass(frozen=True)
class Scenario:
    name: str
    path: Path
    opening: str
    time_limit_seconds: int
    checks_image: str | None
    checks_command: tuple[str, ...]
    # Whether the checks' container has the network, for checks that must install what the
    # agent's project declares.
    checks_network: bool
    content_hash: str
    # `None` for a one-message scenario.
    replies: tuple[str, ...] | None = None
    # Paths relative to the workspace whose changes do not stop a conversation; `None` when
    # changed files never stop it.
    stop_when_files_change_outside: tuple[str, ...] | None = None
    # `None` unless the user answers from a fact sheet.
    sheet: Sheet | None = None


def content_hash(folder: Path) -> str:
    """Hash every file under the folder, in sorted relative-path order, path then bytes.

    The hidden checks are left out: the agent never sees them, so they are no part of what a
    run was, and a changed check is applied by grading the same runs again.
    """
    digest = hashlib.sha256()
    files = sorted(
        (p.relative_to(folder).as_posix(), p)
        for p in folder.rglob("*")
        if p.is_file() and p.relative_to(folder).parts[0] != "checks"
    )
    for relative, path in files:
        digest.update(relative.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:CONTENT_HASH_LENGTH]


def _required_file(folder: Path, name: str) -> Path:
    path = folder / name
    if not path.is_file():
        raise ValueError(f"scenario {folder} has no {name}")
    return path


def _is_list_of_strings(value: object) -> TypeGuard[list[str]]:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _user(path: Path) -> tuple[str, ...] | Sheet | None:
    """The scenario's user from `user.toml`: scripted replies, a fact sheet, or `None` when the
    scenario has no user."""
    user_file = path / "user.toml"
    if not user_file.is_file():
        return None
    try:
        config = tomllib.loads(user_file.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{user_file} is not valid TOML: {error}") from error
    if "replies" not in config:
        return read_sheet(user_file, config)
    unknown = sorted(set(config) - {"replies"})
    if unknown:
        raise ValueError(f"{user_file} holds keys other than replies: {', '.join(unknown)}")
    replies = config["replies"]
    if not _is_list_of_strings(replies):
        raise ValueError(f"{user_file}: replies must be a list of strings")
    if any(not reply.strip() for reply in replies):
        raise ValueError(f"{user_file}: a reply is blank")
    return tuple(replies)


def _stopping_point(
    path: Path, config: dict[str, object], user: tuple[str, ...] | Sheet | None
) -> tuple[str, ...] | None:
    if "stop_when_files_change_outside" not in config:
        return None
    exempt = config["stop_when_files_change_outside"]
    scenario_file = path / "scenario.toml"
    if user is None:
        raise ValueError(
            f"{scenario_file} sets stop_when_files_change_outside, but the scenario has no "
            "user.toml, so it is not a conversation"
        )
    if not _is_list_of_strings(exempt) or not all(_names_a_workspace_path(p) for p in exempt):
        raise ValueError(
            f"{scenario_file}: stop_when_files_change_outside must be a list of paths inside "
            "the workspace, each relative, with no '.' or '..' part"
        )
    return tuple(exempt)


def _names_a_workspace_path(path: str) -> bool:
    """Whether a stop path names something inside the workspace: not blank, not absolute, and
    with no `.` or `..` part, any of which would exempt every file or none."""
    return (
        bool(path.strip())
        and not path.startswith("/")
        and not {".", ".."} & set(path.split("/"))
    )


def _checks_network(scenario_file: Path, checks: dict[str, object]) -> bool:
    network = checks.get("network", False)
    if not isinstance(network, bool):
        raise ValueError(f"{scenario_file}: [checks] network must be true or false")
    return network


def load_scenario(path: Path) -> Scenario:
    scenario_file = _required_file(path, "scenario.toml")
    config = tomllib.loads(scenario_file.read_text())
    opening = _required_file(path, "opening.md").read_text()
    checks = config.get("checks", {})
    user = _user(path)
    stopping_point = _stopping_point(path, config, user)
    if isinstance(user, Sheet) and user.reads_designs and not stopping_point:
        raise ValueError(
            f"{scenario_file}: reads_designs needs non-empty stop_when_files_change_outside"
        )
    return Scenario(
        name=path.name,
        path=path,
        opening=opening,
        time_limit_seconds=int(config["time_limit_seconds"]),
        checks_image=checks.get("image"),
        checks_command=tuple(checks.get("command", ())),
        checks_network=_checks_network(scenario_file, checks),
        content_hash=content_hash(path),
        replies=user if isinstance(user, tuple) else None,
        stop_when_files_change_outside=stopping_point,
        sheet=user if isinstance(user, Sheet) else None,
    )

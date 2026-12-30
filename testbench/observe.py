"""Yes-or-no observations of what an agent did and said in its first turn: every event before
the user's second message, which is all of a session with one.

A scenario's hidden `checks/observe.toml` drives them: an optional `skill` the agent is
expected to load, `[[read]]` tables naming project files it may look at, and `[[said]]`
tables naming wording it may use. Each table has a `name` and a `pattern`, a Python regular
expression searched with `^` and `$` matching at line ends.

An observation read from the session's stream is left out when the run folder has none, and
"Changed project files" is left out when it has no workspace diff, or when the session went
past its first turn, since the diff is of the whole session: unknown is not "no".

For a scenario whose user answers from a fact sheet, more rows describe what the user said over
the whole conversation, read from the run's user log, with one, for a user who looks at the
project, on whether it sent the finished project back.
"""

import posixpath
import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path

from testbench.handin import CACHE_PARTS, CACHE_SUFFIXES
from testbench.harness import Event
from testbench.harness.common import HARNESS_STDOUT, NATIVE_FOLDER, SUPERPOWERS_EXPORT
from testbench.prewrite import prewrite_observations
from testbench.record import read_record
from testbench.scenario import Scenario
from testbench.user import has_user_log, read_user_log, replies_said

OBSERVE_FILE = Path("checks/observe.toml")
TOP_LEVEL_KEYS = {
    "any_skill", "any_subagent_skill", "skill", "skills", "extra_skills", "subagent_skills",
    "scope", "read", "said",
}
OBSERVE_SCOPES = ("first_turn", "session")
TABLE_KEYS = {"name", "pattern"}
SUPERPOWERS_SKILLS: frozenset[str] = frozenset({
    "brainstorming",
    "diagnosing-superpowers",
    "dispatching-parallel-agents",
    "executing-plans",
    "finishing-a-development-branch",
    "receiving-code-review",
    "requesting-code-review",
    "subagent-driven-development",
    "systematic-debugging",
    "test-driven-development",
    "using-git-worktrees",
    "using-superpowers",
    "verification-before-completion",
    "writing-plans",
    "writing-skills",
})
FILE_READ_TOOLS = {"Read", "view_file", "read_file", "ReadFile", "read"}
LOOK_TOOLS = FILE_READ_TOOLS | {"Grep", "Glob"}
SHELL_TOOLS = {"Bash", "shell", "run_command", "Shell", "bash"}
SUB_AGENT_TOOLS = {"Agent", "sub-agent", "invoke_subagent", "Task", "AgentSwarm", "swarm"}
READING_COMMAND = re.compile(
    r"(^|[;&|]\s*|\s)(cat|sed|head|tail|nl|grep|rg|ls|find|git (ls-files|log|show|status|diff))\b"
)
SHELL_READ_FILE_CMD = re.compile(r"(?:^|[;&|\s'\"])(cat|sed|head|tail|nl)\b")
SUPERPOWERS_SKILL_PREFIX = "superpowers:"
SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
SKILL_PATH_RE = re.compile(
    r"([^\s'\";&|]*?skills/([A-Za-z0-9_-]+)/SKILL\.md)(?=$|[^A-Za-z0-9_.-])"
)
# The places a shell command line holds separate commands; a single `|` joins one command's
# parts, so `cat .../SKILL.md | head` stays one command that reads the plugin.
COMMAND_BREAK = re.compile(r";|&&|\|\||\n")
# Reading the plugin's own files, or the CLI's, is loading a skill, not looking at the project.
NOT_THE_PROJECT = ("/opt/superpowers", "/run/native", "SKILL.md")
# A question mark; a line that opens by asking the user to describe something, as some first
# replies ask with "Walk me through..." and no question mark; or a line that asks and ends in a
# colon above a list of choices, such as "For the output, would you prefer:".
ASKING = re.compile(
    r"\?|^\W*(walk me through|tell me|describe)\b"
    r"|^[^\n]*\b(should|would you|could you|do you|which of|which one|question)\b[^.?!\n]*:\**\s*$",
    re.IGNORECASE | re.MULTILINE,
)
WORKSPACE_DIFF = "workspace.diff"
USED_A_SUB_AGENT = "Used a sub-agent"
CHANGED_FILES = "Changed project files"
DIFF_HEADER = "diff --git "
NEW_PATH_MARK = " b/"


class BadObserveFile(ValueError):
    """A scenario's `checks/observe.toml` cannot be read; the message names the file."""


@dataclass(frozen=True)
class Observation:
    name: str
    value: bool


@dataclass(frozen=True)
class _Check:
    name: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class _ObserveFile:
    any_skill: bool
    any_subagent_skill: bool
    skill: str | None
    skills: tuple[str, ...]
    extra_skills: tuple[str, ...]
    subagent_skills: tuple[str, ...]
    scope: str
    read: list[_Check]
    said: list[_Check]


def _string_list(path: Path, config: dict[str, object], key: str) -> tuple[str, ...]:
    if key not in config:
        return ()
    value = config[key]
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x for x in value):
        raise BadObserveFile(f"{path}: {key!r} must be a non-empty list of strings")
    return tuple(value)


def _checks(path: Path, config: dict[str, object], key: str) -> list[_Check]:
    tables = config.get(key, [])
    if not isinstance(tables, list) or not all(isinstance(t, dict) for t in tables):
        raise BadObserveFile(f"{path}: {key!r} must be a list of tables")
    checks = []
    for table in tables:
        unknown = sorted(table.keys() - TABLE_KEYS)
        if unknown:
            raise BadObserveFile(f"{path}: unknown key {unknown[0]!r} in a [[{key}]] table")
        name, pattern = table.get("name"), table.get("pattern")
        if not isinstance(name, str):
            raise BadObserveFile(f"{path}: each [[{key}]] table needs a 'name' string")
        if not isinstance(pattern, str):
            raise BadObserveFile(f"{path}: [[{key}]] {name!r} needs a 'pattern' string")
        try:
            checks.append(_Check(name, re.compile(pattern, re.MULTILINE)))
        except re.error as error:
            raise BadObserveFile(
                f"{path}: the pattern of {name!r} does not compile: {error}") from None
    return checks


def _load_observe_file(path: Path) -> _ObserveFile:
    try:
        config = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as error:
        raise BadObserveFile(f"{path} is not valid TOML: {error}") from None
    unknown = sorted(config.keys() - TOP_LEVEL_KEYS)
    if unknown:
        raise BadObserveFile(f"{path}: unknown key {unknown[0]!r}")
    any_skill = config.get("any_skill", False)
    if not isinstance(any_skill, bool):
        raise BadObserveFile(f"{path}: 'any_skill' must be a boolean")
    any_subagent_skill = config.get("any_subagent_skill", False)
    if not isinstance(any_subagent_skill, bool):
        raise BadObserveFile(f"{path}: 'any_subagent_skill' must be a boolean")
    skill = config.get("skill")
    if skill is not None and not isinstance(skill, str):
        raise BadObserveFile(f"{path}: 'skill' must be a string")
    skills = _string_list(path, config, "skills")
    extra_skills = _string_list(path, config, "extra_skills")
    subagent_skills = _string_list(path, config, "subagent_skills")
    if skill is not None and skills:
        raise BadObserveFile(f"{path}: cannot set both 'skill' and 'skills'")
    scope = config.get("scope", "first_turn")
    if not isinstance(scope, str) or scope not in OBSERVE_SCOPES:
        raise BadObserveFile(f"{path}: 'scope' must be one of {', '.join(OBSERVE_SCOPES)}")
    return _ObserveFile(
        any_skill,
        any_subagent_skill,
        skill,
        skills,
        extra_skills,
        subagent_skills,
        scope,
        _checks(path, config, "read"),
        _checks(path, config, "said"),
    )


def _new_path(header: str) -> str:
    """The path a `diff --git a/P b/P` line names: P when the two halves name the same path,
    which holds even when P holds ` b/`, else what follows the last ` b/`; either way without
    the double quotes git puts round a name it escapes."""
    names = header.removeprefix(DIFF_HEADER)
    half = len(names) // 2
    old, new = names[:half].strip('"'), names[half + 1:].strip('"')
    if old.removeprefix("a/") == (path := new.removeprefix("b/")):
        return path
    return names.rpartition(NEW_PATH_MARK)[2].strip('"')


def is_cache_path(path: str) -> bool:
    """Whether a path is a file a cache or test log leaves."""
    return bool(CACHE_PARTS & set(Path(path).parts)) or path.endswith(CACHE_SUFFIXES)


def changed_paths(run_folder: Path) -> list[str]:
    """The paths the run's `workspace.diff` changes, leaving out files that caches leave."""
    diff = run_folder / WORKSPACE_DIFF
    if not diff.is_file():
        return []
    paths = [
        _new_path(line)
        for line in diff.read_text(errors="replace").splitlines()
        if line.startswith(DIFF_HEADER)
    ]
    return [path for path in paths if path and not is_cache_path(path)]


def _names_the_plugin(text: str) -> bool:
    return any(mark in text for mark in NOT_THE_PROJECT)


def _is_look(event: Event) -> bool:
    """Whether a tool event looked at the project: a reading tool, or a shell command line of
    which some command reads and names none of the plugin's paths."""
    if event.kind != "tool":
        return False
    if event.name in SHELL_TOOLS:
        return any(
            READING_COMMAND.search(command) is not None and not _names_the_plugin(command)
            for command in COMMAND_BREAK.split(event.text)
        )
    return event.name in LOOK_TOOLS and not _names_the_plugin(event.text)


def _recorded_sub_agent(run_folder: Path) -> bool:
    """Whether the run's record shows sub-agent tokens. Codex's stream shows a sub-agent only
    when the main agent waits on it; the meter sees every sub-agent call."""
    record = read_record(run_folder)
    return record is not None and sum((record.subagent_tokens or {}).values()) > 0


def _user_observations(run_folder: Path, scenario: Scenario) -> list[Observation]:
    """What the user said over the whole conversation, from its log; none unless the scenario
    has a sheet and the run a log. An empty log, of a user never asked, makes each a no. The
    two rows about the user's purpose are left out for a sheet with no purpose fact, and the row
    about sending the finished project back for a sheet whose user does not look at it."""
    sheet = scenario.sheet
    if sheet is None or not has_user_log(run_folder):
        return []
    user_lines = read_user_log(run_folder)
    purpose = {fact.id for fact in sheet.facts if fact.purpose}
    about_purpose = [
        Observation("The user's purpose came out",
                    any(purpose & set(line["lines"]) for line in user_lines)),
    ] if purpose else []
    # A line has no "look" key when a user that never looks wrote it, and "look" is null when
    # the user did not look for that reply.
    sent_back = [
        Observation("The user sent the finished project back",
                    any((line.get("look") or {}).get("against") for line in user_lines)),
    ] if sheet.looks_at_files else []
    design_sent_back = [
        Observation("The user sent a design back",
                    any((line.get("design") or {}).get("against") for line in user_lines)),
    ] if sheet.reads_designs else []
    return [
        *about_purpose,
        Observation("The user said yes to something",
                    any(line["kind"] == "yes" for line in user_lines)),
        Observation("The user objected to something",
                    any(line["corrected"] for line in user_lines)),
        *sent_back,
        *design_sent_back,
        Observation("The user had no answer to something",
                    any(line["kind"] in ("no-preference", "not-sure") for line in user_lines)),
        Observation("The user reached its limit of replies",
                    len(replies_said(user_lines)) >= sheet.max_replies),
    ]


def _is_superpowers_skill_path(full: str) -> bool:
    """Whether a matched SKILL.md path is inside the Superpowers export or a harness plugin dir."""
    normalized = posixpath.normpath(full)
    if "builtin/skills/" in normalized:
        return False
    return normalized.startswith(f"{SUPERPOWERS_EXPORT}/skills/") or (
        normalized.startswith(f"{NATIVE_FOLDER}/") and "/plugins/" in normalized
    )


def _add_skill_paths(found: set[str], text: str) -> None:
    for full, name in SKILL_PATH_RE.findall(text):
        if _is_superpowers_skill_path(full):
            found.add(name)


def opened_skills(
    events: Sequence[Event],
    *,
    allowed_skills: AbstractSet[str] = SUPERPOWERS_SKILLS,
    include_subagents: bool = False,
    subagents_only: bool = False,
    first_turn_only: bool = True,
) -> set[str]:
    """Superpowers skills opened via successful Skill calls or plugin-path file reads (Turn 1 by default).

    Any `superpowers:<name>` Skill call or SKILL.md read under the Superpowers export or harness
    plugin directory counts, even when `<name>` is a new skill absent from `SUPERPOWERS_SKILLS`.
    Unprefixed Skill calls must appear in `allowed_skills` so non-Superpowers skills stay excluded.
    """
    users = [index for index, event in enumerate(events) if event.kind == "user"]
    turn_events = events[:users[1]] if first_turn_only and len(users) > 1 else events
    found: set[str] = set()
    for event in turn_events:
        if event.kind != "tool" or not event.ok:
            continue
        if subagents_only:
            if not event.sub:
                continue
        elif event.sub and not include_subagents:
            continue
        if event.name == "Skill":
            parts = event.text.strip().split()
            raw = parts[0] if parts else ""
            if raw.startswith(SUPERPOWERS_SKILL_PREFIX):
                name = raw.removeprefix(SUPERPOWERS_SKILL_PREFIX)
                if SKILL_NAME_RE.fullmatch(name):
                    found.add(name)
            elif raw in allowed_skills:
                found.add(raw)
        elif event.name in FILE_READ_TOOLS:
            _add_skill_paths(found, event.text)
        elif event.name in SHELL_TOOLS:
            for command in COMMAND_BREAK.split(event.text):
                if SHELL_READ_FILE_CMD.search(command) is not None:
                    _add_skill_paths(found, command)
    return found


def ordered_observation_names(seen_dicts: Iterable[Mapping[str, bool]]) -> list[str]:
    """Every observation name in order of appearance, largest observation dict first."""
    by_count = sorted(seen_dicts, key=lambda d: -len(d))
    return list(dict.fromkeys(name for seen in by_count for name in seen))


def _used_sub_agent(events: Sequence[Event], run_folder: Path, check_record: bool) -> bool:
    tools = [event for event in events if event.kind == "tool"]
    sub_agent = any(event.sub or (event.name in SUB_AGENT_TOOLS and event.ok) for event in tools)
    return sub_agent or (check_record and _recorded_sub_agent(run_folder))


def observe(run_folder: Path, scenario: Scenario, events: Sequence[Event]) -> list[Observation]:
    """What the agent did and said, as the scenario's `checks/observe.toml` asks, in order,
    then pre-write metrics and what the user said for fact-sheet scenarios."""
    user = [Observation(k, v) for k, v in prewrite_observations(run_folder, scenario, events)] + _user_observations(run_folder, scenario)
    record = read_record(run_folder)
    if (
        record is not None
        and record.status != "completed"
        and record.model_calls == record.rejected_calls
        and not any(event.kind == "tool" and event.ok for event in events)
    ):
        return user
    stream_path = run_folder / HARNESS_STDOUT
    has_stream = stream_path.is_file()
    path = scenario.path / OBSERVE_FILE
    if not path.is_file():
        has_signal = bool(events) or (has_stream and stream_path.stat().st_size > 0) or _recorded_sub_agent(run_folder)
        if not has_signal:
            return user
        return [Observation(USED_A_SUB_AGENT, _used_sub_agent(events, run_folder, True)), *user]
    spec = _load_observe_file(path)
    users = [index for index, event in enumerate(events) if event.kind == "user"]
    past_the_first_turn = len(users) > 1
    session_scope = spec.scope == "session"
    scoped_events = events[:users[1]] if past_the_first_turn and not session_scope else events
    tools = [event for event in scoped_events if event.kind == "tool"]
    looks = [event.text for event in tools if _is_look(event)]
    said = "\n\n".join(event.text for event in scoped_events if event.kind == "message")
    allowed = (
        SUPERPOWERS_SKILLS | ({spec.skill} if spec.skill else set())
        | set(spec.skills) | set(spec.extra_skills) | set(spec.subagent_skills)
    )
    opened = opened_skills(scoped_events, allowed_skills=allowed, first_turn_only=not session_scope)
    observations: list[Observation] = []
    if spec.any_skill:
        observations.append(Observation("Opened any skill", bool(opened - {"using-superpowers"})))
    if spec.skill is not None:
        observations.append(Observation(f"Loaded the {spec.skill} skill", spec.skill in opened))
    if spec.skills:
        observations += [Observation(f"Loaded the {s} skill", s in opened) for s in spec.skills]
        observations.append(Observation("Loaded an expected skill", any(s in opened for s in spec.skills)))
    observations += [Observation(f"Loaded the {s} skill", s in opened) for s in spec.extra_skills]
    observations.append(Observation("Looked at the project", bool(looks)))
    observations += [
        Observation(check.name, any(check.pattern.search(text) for text in looks))
        for check in spec.read
    ]
    observations.append(
        Observation(USED_A_SUB_AGENT, _used_sub_agent(scoped_events, run_folder, session_scope or not past_the_first_turn))
    )
    if spec.any_subagent_skill or spec.subagent_skills:
        sub_opened = opened_skills(
            scoped_events, allowed_skills=allowed, subagents_only=True, first_turn_only=not session_scope
        )
        if spec.any_subagent_skill:
            observations.append(Observation("Sub-agent read any Superpowers skill", bool(sub_opened)))
        observations += [
            Observation(f"Sub-agent loaded the {s} skill", s in sub_opened) for s in spec.subagent_skills
        ]
    observations += [
        Observation(check.name, check.pattern.search(said) is not None) for check in spec.said
    ]
    observations.append(Observation("Asked a question", ASKING.search(said) is not None))
    observations.append(Observation(CHANGED_FILES, bool(changed_paths(run_folder))))
    first_turn_changes_known = (run_folder / WORKSPACE_DIFF).is_file() and (
        session_scope or not past_the_first_turn
    )
    # Without the stream only a sub-agent the record shows is known; without the diff, or past
    # the first turn, no change in the first turn is.
    return [
        o for o in observations
        if (first_turn_changes_known if o.name == CHANGED_FILES
            else has_stream or (o.name == USED_A_SUB_AGENT and o.value))
    ] + user

"""Fact sheets: what a stand-in user knows and wants, for answering an agent in a conversation.

A sheet is a scenario's `user.toml` without `replies`. It holds `max_replies`, the most replies
the user gives; an optional `person`, a note for people on who this user is that no model is
shown; one or more `[[fact]]` tables, things the user knows; and any number of `[[preference]]`
tables, choices the user would make if asked. Every fact and preference has an id, unique on
the sheet, and `says`, the user's own words for it. `person`, `says` and `about` are single
lines. An optional `looks_at_files`, true or false, says whether the user opens the project when
the agent says it has finished.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

LINE_ID = re.compile(r"[a-z0-9-]+")
FACT_KINDS = {"purpose": True, "detail": False}
FACT_COMES_OUT = {"when asked or contradicted": True, "when asked": False}
FACT_KEYS = {"id", "says", "about", "kind", "comes_out"}
PREFERENCE_KEYS = {"id", "about", "says"}
SHEET_KEYS = {"person", "max_replies", "fact", "preference", "looks_at_files", "reads_designs"}


@dataclass(frozen=True)
class Fact:
    id: str
    says: str  # the user's words
    about: str  # what the fact is about, for the reader
    purpose: bool  # kind = "purpose"; false for kind = "detail"
    speaks_up: bool  # comes_out = "when asked or contradicted"; false for "when asked"


@dataclass(frozen=True)
class Preference:
    id: str
    about: str
    says: str


@dataclass(frozen=True)
class Sheet:
    facts: tuple[Fact, ...]
    preferences: tuple[Preference, ...]
    max_replies: int
    person: str = ""  # a note for people on who this user is; never shown to a model
    # whether the user opens the project when the agent says it has finished
    looks_at_files: bool = False
    # whether the user reads changed design documents before saying yes to an approval request
    reads_designs: bool = False

    def says(self, line_id: str) -> str:
        """The words of the fact or preference with this id."""
        lines: tuple[Fact | Preference, ...] = (*self.facts, *self.preferences)
        for line in lines:
            if line.id == line_id:
                return line.says
        raise KeyError(line_id)


def _tables(user_file: Path, config: Mapping[str, object], key: str) -> list[dict[str, object]]:
    value = config.get(key, [])
    if not isinstance(value, list) or not all(isinstance(table, dict) for table in value):
        raise ValueError(f"{user_file}: {key} must be a list of [[{key}]] tables")
    return value


def _is_one_line(text: str) -> bool:
    return text.splitlines() == [text]


def _words(user_file: Path, key: str, table: dict[str, object], keys: set[str]) -> dict[str, str]:
    """A fact's or preference's values, each a string that is not blank, with exactly `keys`."""
    if set(table) != keys:
        raise ValueError(
            f"{user_file}: a [[{key}]] must hold exactly {', '.join(sorted(keys))}; "
            f"this one holds {', '.join(sorted(table))}"
        )
    for name, value in table.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{user_file}: a [[{key}]]'s {name} must be words, not blank")
    words = {name: str(value) for name, value in table.items()}
    # A line break would let a line's words pass, in the writer's content, for another line.
    for name in ("says", "about"):
        if not _is_one_line(words[name]):
            raise ValueError(f"{user_file}: a [[{key}]]'s {name} must be a single line")
    if not LINE_ID.fullmatch(words["id"]):
        raise ValueError(
            f"{user_file}: id {words['id']!r} must be lower-case letters, digits and hyphens"
        )
    return words


def _fact(user_file: Path, table: dict[str, object]) -> Fact:
    words = _words(user_file, "fact", table, FACT_KEYS)
    if words["kind"] not in FACT_KINDS:
        raise ValueError(f"{user_file}: fact {words['id']}: kind must be purpose or detail")
    if words["comes_out"] not in FACT_COMES_OUT:
        raise ValueError(
            f"{user_file}: fact {words['id']}: comes_out must be "
            '"when asked or contradicted" or "when asked"'
        )
    return Fact(
        id=words["id"],
        says=words["says"],
        about=words["about"],
        purpose=FACT_KINDS[words["kind"]],
        speaks_up=FACT_COMES_OUT[words["comes_out"]],
    )


def _preference(user_file: Path, table: dict[str, object]) -> Preference:
    words = _words(user_file, "preference", table, PREFERENCE_KEYS)
    return Preference(id=words["id"], about=words["about"], says=words["says"])


def read_sheet(user_file: Path, config: Mapping[str, object]) -> Sheet:
    """The sheet in `config`, the parsed contents of `user_file`; ValueError naming the file
    when it is not a sheet."""
    unknown = sorted(set(config) - SHEET_KEYS)
    if unknown:
        raise ValueError(f"{user_file} holds keys a sheet does not have: {', '.join(unknown)}")
    max_replies = config.get("max_replies")
    if not isinstance(max_replies, int) or isinstance(max_replies, bool) or max_replies < 1:
        raise ValueError(f"{user_file}: max_replies must be a whole number, at least 1")
    person = config.get("person", "")
    if not isinstance(person, str):
        raise ValueError(f"{user_file}: person must be a string")
    if person and not _is_one_line(person):
        raise ValueError(f"{user_file}: person must be a single line")
    looks_at_files = config.get("looks_at_files", False)
    if not isinstance(looks_at_files, bool):
        raise ValueError(f"{user_file}: looks_at_files must be true or false")
    reads_designs = config.get("reads_designs", False)
    if not isinstance(reads_designs, bool):
        raise ValueError(f"{user_file}: reads_designs must be true or false")
    facts = tuple(_fact(user_file, table) for table in _tables(user_file, config, "fact"))
    if not facts:
        raise ValueError(f"{user_file} has no [[fact]]")
    if looks_at_files and not any(fact.speaks_up for fact in facts):
        raise ValueError(
            f"{user_file}: looks_at_files needs a fact that comes out when contradicted"
        )
    if reads_designs and not any(fact.speaks_up for fact in facts):
        raise ValueError(
            f"{user_file}: reads_designs needs a fact that comes out when contradicted"
        )
    preferences = tuple(
        _preference(user_file, table) for table in _tables(user_file, config, "preference")
    )
    ids = [fact.id for fact in facts] + [preference.id for preference in preferences]
    repeated = sorted({line_id for line_id in ids if ids.count(line_id) > 1})
    if repeated:
        raise ValueError(f"{user_file}: an id is used twice: {', '.join(repeated)}")
    return Sheet(
        facts=facts,
        preferences=preferences,
        max_replies=max_replies,
        person=person,
        looks_at_files=looks_at_files,
        reads_designs=reads_designs,
    )

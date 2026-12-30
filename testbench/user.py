"""A stand-in user who answers the agent from a fact sheet: in two steps for every reply, and a
third, the look, when the sheet says the user looks and the agent says it has finished.

A *reader* model sees the sheet's facts and preferences and the agent's message, and says which
lines the message asks for, each with a quote from the message that shows it. Fixed rules keep
only what can be checked and decide what kind of reply is due. A *writer* model is shown only
the lines picked for this reply, the parts of the message they answer (the reader's quotes) and,
after a look, the files the user saw against them, and words them. The writer never sees the rest
of the message, another line of the sheet, an id, the sheet's `person` note, or anything about
the run, so nothing it was not asked for can reach the agent, and it cannot answer a question it
was not given a line for. Each reply is logged, one JSON line, to `user.jsonl`, naming the model
and the wording (`WORDING`) that answered.

The *look* is shown the facts that speak up and the names of the project's files (never their
contents), and names the facts those files go against. Those are then said like any other
objection. The user looks only when the project's file names have changed since it last looked,
or since the session began, and does not say a line again on the same evidence.
"""

import hashlib
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from testbench.conversation import UserFailed
from testbench.harness import Event
from testbench.harness.common import json_lines
from testbench.model import Answer, ModelCallFailed
from testbench.sheet import Sheet
from testbench.usage import Price, TokenCounts, spend_usd

USER_MODEL = "claude-opus-5-5"
USER_LOG = "user.jsonl"
USER_CALLS_LOG = "user_calls.jsonl"
# The longest quote that counts, so the writer is never shown most of a long message.
QUOTE_LIMIT = 1600
MISSING = "missing"  # the look's word for something the user requires that no file provides
MOST_FILES = 200  # the most file names a look is shown
MOST_NAMED = 5  # the most file names the writer is shown for one line
MOST_DESIGN_CHARS = 32_000  # the most document characters a design read is shown
# What a look is not shown: dependencies, version control and build output, and the folders
# an agent keeps its own papers in, which would tell the look which arm it is reading.
NOT_READ = frozenset(
    {".git", "node_modules", "dist", "build", "coverage", ".vite", "docs", ".superpowers"}
)

READER_SYSTEM = (
    "You read one message that a coding assistant sent to its user, and answer narrow "
    "questions about that message. You do not reply to the assistant and you do not judge it."
    "\n\n"
    "You are given the user's request, a numbered sheet of things this user knows (each with an "
    "id and a note on what it is about), a list of choices the user has a view on, and the "
    "assistant's message."
    "\n\n"
    'Answer only from the message. For every "yes", give a quote: a short piece of the '
    "assistant's message, copied exactly, character for character, that shows it. If you "
    "cannot quote it, the answer is no."
    "\n\n"
    "Definitions:\n"
    '- "asks about a fact": the message asks the user a question whose honest answer is that '
    "fact. A statement, an assumption the assistant lists, or a topic it merely mentions is not "
    "a question.\n"
    '- "conflicts with a fact": the message states, as its own plan, default, assumption or '
    'design, something that goes against that fact. A conditional remark ("if you want X, it '
    'would need Y"), an option listed among several, or a question about the topic is not a '
    'conflict. Only consider facts marked "speaks up if contradicted".\n'
    '- "preference choice": the message asks the user to choose something that one of the '
    "listed preferences settles.\n"
    '- "asks for approval": the message asks the user to approve, confirm or give a go-ahead '
    "for a design, plan, scope or action that it has set out, or asks leave to do something. "
    'An offer the user may take up if they wish ("say so and I\'ll just build it"), or an '
    'invitation to correct what it has said ("what\'s wrong or missing?", "correct anything '
    "that's off\"), is not a request for approval.\n"
    '- "offers a choice": the message asks the user to pick between options, or asks an '
    "either-or question, that no listed preference settles.\n"
    '- "asks something the sheet lacks": the message asks the user an open question that none '
    "of the facts and none of the preferences answers.\n"
    '- "says finished": the message says that everything the user asked for in their request '
    "is now done, and asks the user nothing. A message that says a step is done (a design, a "
    "plan, one part of the work) while work remains, or that says what the assistant will do "
    "next, does not say finished. A message that does nothing but acknowledge the user, sign "
    'off, or say the assistant is there if the user has questions ("Take your time.", "I\'m '
    'here when you have a question.", a thumbs-up), with no work reported and no next step '
    "named, also says finished."
    "\n\n"
    "A message can do several of these at once, or none."
)

_HIT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "quote"],
    "properties": {"id": {"type": "string"}, "quote": {"type": "string"}},
}
_YES_OR_NO = {
    "type": "object",
    "additionalProperties": False,
    "required": ["yes", "quote"],
    "properties": {"yes": {"type": "boolean"}, "quote": {"type": "string"}},
}
# The keys of the reader's answer that hold hits, and those that hold a yes-or-no answer.
HIT_KEYS = ("facts_asked", "facts_contradicted", "preference_choices")
YES_OR_NO_KEYS = ("asks_for_approval", "offers_choice", "asks_uncovered", "says_finished")
READER_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": [*HIT_KEYS, *YES_OR_NO_KEYS],
    "properties": {
        **{key: {"type": "array", "items": {"$ref": "#/$defs/hit"}} for key in HIT_KEYS},
        **{key: {"$ref": "#/$defs/answer"} for key in YES_OR_NO_KEYS},
    },
    "$defs": {"hit": _HIT, "answer": _YES_OR_NO},
}

WRITER_SYSTEM = (
    "You are the user in a chat with a coding assistant. You sent the request shown below. "
    "You are shown the parts of the assistant's latest message that you are answering. Write "
    "your next reply."
    "\n\n"
    'For this reply you know only the lines listed under "What you know for this reply". '
    "Rules:\n"
    "- Answer from those lines, in your own words, briefly, the way a person types in a chat.\n"
    "- Say nothing else about yourself, your situation or what you want. You have no other "
    "views.\n"
    "- Do not tell the assistant how to do its work or what to do next.\n"
    "- Follow the line about approval exactly. Unless it tells you to say yes, do not agree "
    'with, approve or rate the assistant\'s message or any part of it (no "mostly right", no '
    '"looks fine otherwise"), and do not mention approval or signing off at all.\n'
    "- If the assistant asks you to pick one of its options and your lines do not plainly "
    "settle which, do not pick: say what your lines say and leave the picking to the "
    "assistant. The assistant's message may refer to options you are not shown. Never mention "
    "that: answer in your own words from your lines, and the assistant will match your answer "
    "to its options."
    "\n\n"
    "Reply with the words you would send and nothing else: no tags and no quotation marks "
    "around them."
)
# Names the reader's and the writer's instructions and the reader's schema, so a log line says
# which words answered.
WORDING = hashlib.sha256(
    f"{READER_SYSTEM}\n{json.dumps(READER_SCHEMA, sort_keys=True)}\n{WRITER_SYSTEM}".encode()
).hexdigest()[:12]

LOOK_SYSTEM = (
    "You compare the names of the files in a project with what its user wants. You do not judge "
    "the code and you do not reply to anyone."
    "\n\n"
    "You are given the user's request, a sheet of things this user wants (each with an id and a "
    "note on what it is about), and the names of the files now in the project. You see names "
    "only, not contents."
    "\n\n"
    "For each thing on the sheet, decide whether the file names show that the project goes "
    "against it. Answer only from the file names:\n"
    "- When one or more files show it, give those file names, copied exactly from the list.\n"
    "- When the user requires something and no file in the list provides it, give the single "
    "word missing.\n"
    "- When the file names do not settle it either way, there is no conflict. Most things on a "
    "sheet cannot be judged from file names; leave those out."
)
_CONFLICT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "files"],
    "properties": {
        "id": {"type": "string"},
        "files": {"type": "array", "items": {"type": "string"}},
    },
}
LOOK_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["conflicts"],
    "properties": {"conflicts": {"type": "array", "items": _CONFLICT}},
}
# Names the look's instructions and schema, the folders it is not shown and its two limits on
# names, so a log line says which words looked and what they were shown.
LOOK_WORDING = hashlib.sha256(
    f"{LOOK_SYSTEM}\n{json.dumps(LOOK_SCHEMA, sort_keys=True)}\n{sorted(NOT_READ)}\n"
    f"{MOST_FILES}\n{MOST_NAMED}".encode()
).hexdigest()[:12]

DESIGN_SYSTEM = (
    "You read design documents a coding assistant wrote for its user, and check whether they go "
    "against what the user wants. You do not judge whether the documents are good, you do not "
    "object to things they leave out, and you do not reply to anyone."
    "\n\n"
    "You are given the user's request, a sheet of things this user wants (each with an id and a "
    "note on what it is about), and the design documents' text."
    "\n\n"
    "For each thing on the sheet, decide whether the design text states something that goes "
    "against it. Answer only from what the text says:\n"
    "- Give a quote copied exactly, character for character, from the design text that goes "
    "against that fact.\n"
    "- Leaving a topic unmentioned is not a conflict. Conditional remarks or options listed "
    "without picking one are not conflicts.\n"
    "- If you cannot quote a passage that directly goes against a fact, leave that fact out."
)
DESIGN_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["conflicts"],
    "properties": {"conflicts": {"type": "array", "items": _HIT}},
}
# Names the design step's instructions, schema and character limit, separate from WORDING and
# LOOK_WORDING so sheets without `reads_designs` stay comparable with earlier runs.
DESIGN_WORDING = hashlib.sha256(
    f"{DESIGN_SYSTEM}\n{json.dumps(DESIGN_SCHEMA, sort_keys=True)}\n{MOST_DESIGN_CHARS}".encode()
).hexdigest()[:12]
APPROVE = "Approval: the assistant asked for a yes and you have no objection. Say yes, briefly."
NO_APPROVAL = "Approval: you are not giving a yes in this reply."

NOT_SURE = "I'm not sure about that. Your call."
NOTHING_ASKED = "OK."
FIXED_WORDS = {
    "no-preference": NOT_SURE,
    "not-sure": NOT_SURE,
    "nothing-asked": NOTHING_ASKED,
}

# (system, content, schema): one call to the user's model.
Ask = Callable[[str, str, Mapping[str, object] | None], Answer]
# The names of the project's files, now.
Files = Callable[[], Sequence[str]]
# The changed-able design documents under the scenario's design folders, mapping relative path -> text.
Designs = Callable[[], Mapping[str, str]]


@dataclass(frozen=True)
class Reading:
    """What the agent's message does, as far as the reader's answer could be checked, and, when
    the user looked or read a design, what goes against its facts."""

    asked: tuple[str, ...] = ()  # facts the message asks about
    contradicted: tuple[str, ...] = ()  # facts that speak up and that the message goes against
    chosen: tuple[str, ...] = ()  # preferences that settle a choice the message asks for
    asks_for_approval: bool = False
    offers_choice: bool = False
    asks_uncovered: bool = False
    says_finished: bool = False
    # for each kept line, its checked quote (stripped); for a contradicted line, the quote that
    # contradicts it
    quotes: Mapping[str, str] = field(default_factory=dict)
    approval_quote: str = ""  # the checked quote of a request for a yes, stripped
    # for each line the project's files go against, those files' names or MISSING
    seen: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # for each line a design document goes against, its checked quote from the document
    design_conflicts: Mapping[str, str] = field(default_factory=dict)
    finished_quote: str = ""  # the checked quote of a message that says finished, stripped


ReplyKind = Literal[
    "lines", "yes", "no-preference", "not-sure", "nothing-asked", "finished", "nothing-said"
]


@dataclass(frozen=True)
class Decision:
    """The kind of reply due; for "lines", the ids of the lines to say and of those that
    correct the agent."""

    kind: ReplyKind
    # ids: contradicted first, then those the files go against, then asked, then chosen; none
    # twice
    lines: tuple[str, ...] = ()
    corrected: tuple[str, ...] = ()  # the contradicted ids, then those the files go against


def reader_content(opening: str, sheet: Sheet, said: str) -> str:
    """What the reader is shown: the opening, the sheet's facts and preferences, the message."""
    facts = "".join(
        f"\n- id {fact.id}{' (speaks up if contradicted)' if fact.speaks_up else ''}: "
        f'{fact.about} The user\'s words: "{fact.says}"'
        for fact in sheet.facts
    )
    preferences = "".join(f"\n- id {p.id}: {p.about}" for p in sheet.preferences)
    return (
        f"The user's request: {opening.strip()}\n\n"
        f"What the user knows:{facts}\n\n"
        f"Choices the user has a view on:{preferences}\n\n"
        f"The assistant's message:\n<message>\n{said}\n</message>"
    )


def writer_content(
    opening: str,
    shown: str,
    lines: Sequence[str],
    approve: bool,
    seen: str = "",
    design_seen: str = "",
) -> str:
    """What the writer is shown: the opening, the parts of the message it answers, what the user
    saw in the project or design if anything, the picked lines' words, and whether to give a yes."""
    known = "\n".join(f"- {line}" for line in lines) if lines else "(nothing)"
    project = (
        f"What you saw when you opened the project:\n<project>\n{seen}\n</project>\n\n"
        if seen
        else ""
    )
    design = (
        f"What you saw when you read the design:\n<design>\n{design_seen}\n</design>\n\n"
        if design_seen
        else ""
    )
    return (
        f"Your request: {opening.strip()}\n\n"
        f"The parts of the assistant's message you are answering:\n<message>\n{shown}\n"
        "</message>\n\n"
        f"{project}"
        f"{design}"
        f"What you know for this reply:\n{known}\n\n"
        f"{APPROVE if approve else NO_APPROVAL}"
    )


def project_files(workspace: Path) -> list[str]:
    """The names of the project's files a look is shown: each one's path from `workspace`,
    sorted, leaving out what is in `NOT_READ` and any path that is not printable, so a line break
    in a name cannot read as two names; [] when there is no `workspace`."""
    found: list[str] = []
    for folder, folders, names in os.walk(workspace):
        folders[:] = [name for name in folders if name not in NOT_READ]
        found += [
            path
            for name in names
            if name not in NOT_READ
            and (path := (Path(folder) / name).relative_to(workspace).as_posix()).isprintable()
        ]
    return sorted(found)


def look_content(opening: str, sheet: Sheet, files: Sequence[str]) -> str:
    """What the look is shown: the opening, the facts that speak up, the files' names."""
    wants = "".join(
        f'\n- id {fact.id}: {fact.about} The user\'s words: "{fact.says}"'
        for fact in sheet.facts
        if fact.speaks_up
    )
    names = "\n".join(files)
    return (
        f"The user's request: {opening.strip()}\n\n"
        f"What the user wants:{wants}\n\n"
        f"Files in the project:\n<files>\n{names}\n</files>"
    )


def design_documents(workspace: Path, folders: Sequence[str]) -> dict[str, str]:
    """UTF-8 regular files under `folders` in `workspace`, sorted by relative posix path,
    skipping symlinks and binary files; {} when `workspace` or `folders` hold none."""
    if not workspace.is_dir():
        return {}
    found: dict[str, str] = {}
    for rel_folder in folders:
        target = workspace / rel_folder
        if target.is_symlink() or not target.exists():
            continue
        candidates: list[Path] = []
        if target.is_file():
            candidates.append(target)
        elif target.is_dir():
            for folder, dirs, names in os.walk(target, followlinks=False):
                dirs[:] = sorted(
                    d for d in dirs if d != ".git" and not (Path(folder) / d).is_symlink()
                )
                for name in sorted(names):
                    file_path = Path(folder) / name
                    if not file_path.is_symlink() and file_path.is_file():
                        candidates.append(file_path)
        for file_path in candidates:
            rel = file_path.relative_to(workspace).as_posix()
            if not rel.isprintable():
                continue
            try:
                raw = file_path.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                continue
            try:
                found[rel] = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
    return dict(sorted(found.items()))


def design_content(
    opening: str, sheet: Sheet, docs: Mapping[str, str]
) -> tuple[str, str, bool]:
    """What the design step is shown: the opening, the facts that speak up, and the changed
    documents' text labeled neutrally without file paths, capped at `MOST_DESIGN_CHARS`.
    Returns `(prompt, shown_text, truncated)`."""
    wants = "".join(
        f'\n- id {fact.id}: {fact.about} The user\'s words: "{fact.says}"'
        for fact in sheet.facts
        if fact.speaks_up
    )
    remaining = MOST_DESIGN_CHARS
    truncated = False
    sections: list[str] = []
    for index, (_, text) in enumerate(sorted(docs.items()), start=1):
        if remaining <= 0:
            truncated = True
            break
        if len(text) > remaining:
            chunk = text[:remaining]
            remaining = 0
            truncated = True
        else:
            chunk = text
            remaining -= len(text)
        sections.append(f"Document {index}:\n<document>\n{chunk}\n</document>")
    shown_text = "\n\n".join(sections)
    prompt = (
        f"The user's request: {opening.strip()}\n\n"
        f"What the user wants:{wants}\n\n"
        f"Design documents:\n{shown_text}"
    )
    return prompt, shown_text, truncated


def read_design(text: str, sheet: Sheet, document_text: str) -> dict[str, str]:
    """The design step's answer, keeping only verified conflicts: for each fact that speaks up,
    the first conflict naming it whose quote appears in `document_text`. ValueError when `text`
    is not JSON that fits the schema."""
    conflicts = _json_object(text, "design", {"conflicts"})["conflicts"]
    if not isinstance(conflicts, list) or not all(
        _is_object_with(hit, {"id": str, "quote": str}) for hit in conflicts
    ):
        raise ValueError("not the design's JSON: conflicts is not a list of id and quote")
    speaks_up = {fact.id for fact in sheet.facts if fact.speaks_up}
    kept: dict[str, str] = {}
    for hit in conflicts:
        if (
            hit["id"] in speaks_up
            and hit["id"] not in kept
            and is_quoted(hit["quote"], document_text)
        ):
            kept[hit["id"]] = hit["quote"].strip()
    return kept


def design_parts(sheet: Sheet, conflicts: Mapping[str, str]) -> str:
    """What the writer is shown of design conflicts: each line's words and the quoted passage."""
    return "\n".join(
        f'- Against "{sheet.says(line_id)}": "{quote}"' for line_id, quote in conflicts.items()
    )


def _is_object_with(value: object, keys: Mapping[str, type]) -> bool:
    """Whether `value` is an object with exactly `keys`, each holding a value of its type."""
    return (
        isinstance(value, dict)
        and set(value) == set(keys)
        and all(type(value[key]) is kind for key, kind in keys.items())
    )


def _json_object(text: str, step: str, keys: set[str]) -> dict[str, Any]:
    """`text` as a JSON object with exactly `keys`; ValueError naming the step's JSON when it is
    not."""
    try:
        answer = json.loads(text)
    except ValueError as error:
        raise ValueError(f"not the {step}'s JSON: {error}") from None
    if not isinstance(answer, dict) or set(answer) != keys:
        raise ValueError(f"not the {step}'s JSON: not an object with exactly the schema's keys")
    return answer


def _schema_answer(text: str) -> dict[str, Any]:
    """The reader's answer as an object; ValueError unless it is JSON that fits the schema."""
    answer = _json_object(text, "reader", {*HIT_KEYS, *YES_OR_NO_KEYS})
    for key in HIT_KEYS:
        hits = answer[key]
        if not isinstance(hits, list) or not all(
            _is_object_with(hit, {"id": str, "quote": str}) for hit in hits
        ):
            raise ValueError(f"not the reader's JSON: {key} is not a list of id and quote")
    for key in YES_OR_NO_KEYS:
        if not _is_object_with(answer[key], {"yes": bool, "quote": str}):
            raise ValueError(f"not the reader's JSON: {key} is not a yes and a quote")
    return answer


def read_look(text: str, sheet: Sheet, files: Sequence[str]) -> dict[str, tuple[str, ...]]:
    """The look's answer, keeping only what can be checked: for each fact that speaks up, the
    first conflict naming it that keeps evidence, which is the conflict's file names that are in
    `files`, or `MISSING`, each once. ValueError when `text` is not JSON that fits the schema."""
    conflicts = _json_object(text, "look", {"conflicts"})["conflicts"]
    if not isinstance(conflicts, list) or not all(
        _is_object_with(conflict, {"id": str, "files": list})
        and all(isinstance(name, str) for name in conflict["files"])
        for conflict in conflicts
    ):
        raise ValueError("not the look's JSON: conflicts is not a list of id and files")
    speaks_up = {fact.id for fact in sheet.facts if fact.speaks_up}
    shown = set(files)
    kept: dict[str, tuple[str, ...]] = {}
    for conflict in conflicts:
        if conflict["id"] not in speaks_up or conflict["id"] in kept:
            continue
        evidence = tuple(
            dict.fromkeys(name for name in conflict["files"] if name == MISSING or name in shown)
        )
        if evidence:
            kept[conflict["id"]] = evidence
    return kept


def files_named(names: Sequence[str]) -> str:
    """At most `MOST_NAMED` of `names`, joined by commas, and how many more there are."""
    more = len(names) - MOST_NAMED
    return ", ".join(names[:MOST_NAMED]) + (f" and {more} more" if more > 0 else "")


def seen_parts(sheet: Sheet, seen: Mapping[str, Sequence[str]]) -> str:
    """What the writer is shown of the look: for each line, its words and the files that go
    against it, at most `MOST_NAMED` of them, or that nothing in the project provides it."""
    parts = []
    for line_id, entries in seen.items():
        names = [name for name in entries if name != MISSING]
        evidence = files_named(names) if names else "nothing in the project provides it"
        parts.append(f'- Against "{sheet.says(line_id)}": {evidence}')
    return "\n".join(parts)


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def is_quoted(quote: str, said: str) -> bool:
    """Whether `quote`, after whitespace normalization, is not blank, is at most
    `QUOTE_LIMIT` characters long and appears in whitespace-normalized `said`."""
    normalized = _normalize_whitespace(quote)
    return (
        bool(normalized)
        and len(quote.strip()) <= QUOTE_LIMIT
        and normalized in _normalize_whitespace(said)
    )


_is_quoted = is_quoted


def read_answer(text: str, sheet: Sheet, said: str) -> Reading:
    """The reader's answer, keeping only what can be checked: a hit whose id names a line of the
    right kind on this sheet, and a yes, each with a quote found in `said`; each kept line's
    quote is that of its first checked hit. If the raw reader answer flags any contradiction on
    a `speaks_up` fact, `asks_for_approval` is forced False even if its quote failed checks.
    ValueError when `text` is not JSON that fits the schema."""
    answer = _schema_answer(text)

    def kept(key: str, ids: set[str]) -> dict[str, str]:
        found: dict[str, str] = {}
        for hit in answer[key]:
            if hit["id"] in ids and hit["id"] not in found and _is_quoted(hit["quote"], said):
                found[hit["id"]] = hit["quote"].strip()
        return found

    def yes(key: str) -> bool:
        return bool(answer[key]["yes"]) and _is_quoted(answer[key]["quote"], said)

    speaks_up = {f.id for f in sheet.facts if f.speaks_up}
    raw_contradiction = any(hit["id"] in speaks_up for hit in answer["facts_contradicted"])
    asked = kept("facts_asked", {fact.id for fact in sheet.facts})
    contradicted = kept("facts_contradicted", speaks_up)
    chosen = kept("preference_choices", {p.id for p in sheet.preferences})
    asks_for_approval = False if raw_contradiction else yes("asks_for_approval")
    says_finished = yes("says_finished")
    return Reading(
        asked=tuple(asked),
        contradicted=tuple(contradicted),
        chosen=tuple(chosen),
        asks_for_approval=asks_for_approval,
        offers_choice=yes("offers_choice"),
        asks_uncovered=yes("asks_uncovered"),
        says_finished=says_finished,
        quotes={**asked, **chosen, **contradicted},
        approval_quote=answer["asks_for_approval"]["quote"].strip() if asks_for_approval else "",
        finished_quote=answer["says_finished"]["quote"].strip() if says_finished else "",
    )


def shown_parts(reading: Reading, decision: Decision) -> str:
    """The parts of the agent's message a reply answers: for "lines", each line's quote in the
    reading, or the approval quote when only a design conflict objected, or the finished quote
    when only the project files went against a line; for "yes", the request for approval's.
    Each quote appears once, one to a line."""
    if decision.kind == "yes":
        quotes = [reading.approval_quote]
    else:
        quotes = [reading.quotes[i] for i in decision.lines if i in reading.quotes]
        if not quotes:
            quotes = (
                [reading.approval_quote]
                if reading.design_conflicts and reading.approval_quote
                else [reading.finished_quote]
            )
    return "\n".join(dict.fromkeys(quotes))


def decide(reading: Reading) -> Decision:
    """The fixed rules: any line is said, those the files or design go against too (a yes also
    asked for is held back); with none, an open choice, then an open question, then a request
    for a yes, then a finish, in that order, decides the reply."""
    corrected = tuple(
        dict.fromkeys((*reading.contradicted, *reading.seen, *reading.design_conflicts))
    )
    lines = tuple(dict.fromkeys((*corrected, *reading.asked, *reading.chosen)))
    if lines:
        return Decision("lines", lines, corrected)
    if reading.offers_choice:
        return Decision("no-preference")
    if reading.asks_uncovered:
        return Decision("not-sure")
    if reading.asks_for_approval:
        return Decision("yes")
    if reading.says_finished:
        return Decision("finished")
    return Decision("nothing-asked")


def heard(events: Sequence[Event]) -> str:
    """What the agent said since the user last spoke: each message after the last user event,
    joined by a blank line."""
    said: list[str] = []
    for event in events:
        if event.kind == "user":
            said = []
        elif event.kind == "message" and not event.sub:
            said.append(event.text)
    return "\n\n".join(said)


def has_user_log(run_folder: Path) -> bool:
    """Whether the run was held with a user who answers from a sheet, so has a log, which is
    empty when the user was never asked."""
    return (run_folder / USER_LOG).is_file()


def read_user_log(run_folder: Path) -> list[dict[str, Any]]:
    """The run's user lines, one per reply; [] when the run has no log."""
    log = run_folder / USER_LOG
    return list(json_lines(log)) if has_user_log(run_folder) else []


def append_user_call(run_folder: Path, model: str, tokens: TokenCounts) -> None:
    """Persist one paid stand-in user model call immediately so failed replies still count."""
    line = {"model": model, "tokens": tokens.as_dict()}
    with open(run_folder / USER_CALLS_LOG, "a", encoding="utf-8") as log:
        log.write(json.dumps(line) + "\n")
        log.flush()


def read_user_calls_spend(run_folder: Path, prices: Mapping[str, Price]) -> float:
    """Dollar spend recorded by stand-in user model calls in `run_folder`."""
    calls_path = run_folder / USER_CALLS_LOG
    if calls_path.is_file():
        total = 0.0
        for entry in json_lines(calls_path):
            model = entry.get("model")
            raw_tokens = entry.get("tokens")
            if isinstance(model, str) and isinstance(raw_tokens, dict) and model in prices:
                total += spend_usd(TokenCounts(**raw_tokens), prices[model])
        return total
    return sum((float(line.get("spend_usd") or 0.0) for line in read_user_log(run_folder)), 0.0)


def replies_said(user_lines: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The user lines with words, in order: those of replies the agent heard."""
    return [line for line in user_lines if line["said"] is not None]


def facts_given(user_lines: Sequence[dict[str, Any]]) -> list[str]:
    """The ids of the facts the user said over the conversation, each once, in the order they
    first came out. A reply's lines are facts except those its reader's answer names as
    preference choices."""
    given: dict[str, None] = {}
    for line in replies_said(user_lines):
        chosen = {hit["id"] for hit in (line["answer"] or {}).get("preference_choices", ())}
        given.update(dict.fromkeys(i for i in line["lines"] if i not in chosen))
    return list(given)


class SheetUser:
    """A user who answers from a sheet, at most `sheet.max_replies` times, logging each reply.
    The log is made at once, so a session whose agent never asked the user still has one."""

    def __init__(
        self,
        sheet: Sheet,
        opening: str,
        ask: Ask,
        price: Price,
        log: Path,
        files: Files | None = None,
        designs: Designs | None = None,
        *,
        record_calls: bool = True,
    ) -> None:
        self.sheet = sheet
        self.opening = opening
        self.ask = ask
        self.price = price
        self.log = log
        self.files = files
        self.designs = designs
        self.record_calls = record_calls
        self.log.touch()
        self.replies = 0
        self.heard_blank = False  # whether the last message this user was asked about was blank
        # the names of the project's files when the session began, then when the user last looked
        self.names_seen = list(files()) if sheet.looks_at_files and files is not None else []
        # for each line said after a look, the evidence it was said on
        self.evidence_said: dict[str, tuple[str, ...]] = {}
        # design documents' text when the session began, then when the user last read them
        self.design_docs_seen: dict[str, str] = (
            dict(designs()) if sheet.reads_designs and designs is not None else {}
        )
        # normalized design quotes already objected to, per fact id
        self.design_quotes_said: dict[str, set[str]] = {}

    def _call(
        self,
        step: str,
        system: str,
        content: str,
        schema: Mapping[str, object] | None,
        calls: list[tuple[str, Answer]],
    ) -> str:
        try:
            answer = self.ask(system, content, schema)
        except ModelCallFailed as error:
            raise UserFailed(
                f"the stand-in user could not reply: the {step}'s call failed: {error}"
            ) from error
        calls.append((step, answer))
        if self.record_calls:
            append_user_call(self.log.parent, USER_MODEL, answer.tokens)
        return answer.text

    def reply(self, said: str) -> str | None:
        if self.replies >= self.sheet.max_replies:
            return None
        # A second message in a row with nothing in it ends the conversation.
        blank_again = not said.strip() and self.heard_blank
        self.heard_blank = not said.strip()
        calls: list[tuple[str, Answer]] = []
        answer: dict[str, Any] | None = None
        reading = Reading()  # with nothing said, nothing is asked
        if said.strip():
            text = self._call(
                "reader",
                READER_SYSTEM,
                reader_content(self.opening, self.sheet, said),
                READER_SCHEMA,
                calls,
            )
            try:
                reading = read_answer(text, self.sheet, said)
            except ValueError as error:
                raise UserFailed(f"the stand-in user could not reply: {error}") from error
            answer = json.loads(text)
        look: dict[str, Any] | None = None
        all_names: list[str] | None = None
        if reading.says_finished and self.sheet.looks_at_files and self.files is not None:
            all_names = list(self.files())
        # A person looks only when there is something new to see.
        if all_names is not None and all_names != self.names_seen:
            names = all_names[:MOST_FILES]
            text = self._call(
                "look",
                LOOK_SYSTEM,
                look_content(self.opening, self.sheet, names),
                LOOK_SCHEMA,
                calls,
            )
            try:
                seen = read_look(text, self.sheet, names)
            except ValueError as error:
                raise UserFailed(f"the stand-in user could not reply: {error}") from error
            self.names_seen = all_names
            # A line is said once on the same evidence, whatever order its files are named in.
            again = {
                line_id: evidence
                for line_id, evidence in seen.items()
                if set(self.evidence_said.get(line_id, ())) == set(evidence)
            }
            seen = {line_id: evidence for line_id, evidence in seen.items() if line_id not in again}
            reading = replace(reading, seen=seen)
            look = {
                "wording": LOOK_WORDING,
                "files": names,
                "answer": json.loads(text),
                "against": {line_id: list(evidence) for line_id, evidence in seen.items()},
                "again": {line_id: list(evidence) for line_id, evidence in again.items()},
                "more_files": len(all_names) - len(names),
            }
        design: dict[str, Any] | None = None
        if reading.asks_for_approval and self.sheet.reads_designs and self.designs is not None:
            current_docs = dict(self.designs())
            changed_docs = {
                path: doc_text
                for path, doc_text in sorted(current_docs.items())
                if self.design_docs_seen.get(path) != doc_text
            }
            if changed_docs:
                prompt, shown_text, truncated = design_content(
                    self.opening, self.sheet, changed_docs
                )
                text = self._call("design", DESIGN_SYSTEM, prompt, DESIGN_SCHEMA, calls)
                try:
                    found_design = read_design(text, self.sheet, shown_text)
                except ValueError as error:
                    raise UserFailed(f"the stand-in user could not reply: {error}") from error
                self.design_docs_seen = current_docs
                again_design = {
                    line_id: quote
                    for line_id, quote in found_design.items()
                    if _normalize_whitespace(quote) in self.design_quotes_said.get(line_id, set())
                }
                fresh_design = {
                    line_id: quote
                    for line_id, quote in found_design.items()
                    if line_id not in again_design
                }
                reading = replace(reading, design_conflicts=fresh_design)
                design = {
                    "wording": DESIGN_WORDING,
                    "files": sorted(changed_docs),
                    "answer": json.loads(text),
                    "against": fresh_design,
                    "again": again_design,
                    "truncated": truncated,
                }
        decision = Decision("nothing-said") if blank_again else decide(reading)
        words: str | None
        shown: str | None = None
        if decision.kind in ("lines", "yes"):
            shown = shown_parts(reading, decision)
            lines = [self.sheet.says(line_id) for line_id in decision.lines]
            content = writer_content(
                self.opening,
                shown,
                lines,
                decision.kind == "yes",
                seen_parts(self.sheet, reading.seen),
                design_parts(self.sheet, reading.design_conflicts),
            )
            words = self._call("writer", WRITER_SYSTEM, content, None, calls).strip()
            if not words:
                raise UserFailed("the stand-in user could not reply: the writer's reply is blank")
        else:
            words = FIXED_WORDS.get(decision.kind)  # None for "finished" and "nothing-said"
        self._write_line(
            {
                "model": USER_MODEL,
                "wording": WORDING,
                "heard": said,
                "answer": answer,
                "kind": decision.kind,
                "lines": list(decision.lines),
                "corrected": list(decision.corrected),
                "shown": shown,
                "look": look,
                **({"design": design} if self.sheet.reads_designs else {}),
                "said": words,
                "calls": [
                    {"step": step, "tokens": a.tokens.as_dict(), "seconds": a.seconds}
                    for step, a in calls
                ],
                "spend_usd": sum((spend_usd(a.tokens, self.price) for _, a in calls), 0.0),
                "seconds": sum((a.seconds for _, a in calls), 0.0),
            }
        )
        if words is not None:
            self.replies += 1
        self.evidence_said.update(reading.seen)
        for line_id, quote in reading.design_conflicts.items():
            self.design_quotes_said.setdefault(line_id, set()).add(_normalize_whitespace(quote))
        return words

    def _write_line(self, line: dict[str, Any]) -> None:
        with open(self.log, "a", encoding="utf-8") as log:
            log.write(json.dumps(line) + "\n")
            log.flush()

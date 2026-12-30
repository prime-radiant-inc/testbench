import dataclasses
import hashlib
import json
import os
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from conftest import SHEET_TOML, user_log_line

from testbench.conversation import UserFailed
from testbench.harness import Event
from testbench.harness.claude_code import ClaudeCodeHarness
from testbench.model import Answer, ModelCallFailed
from testbench.scenario import load_scenario
from testbench.sheet import read_sheet
from testbench.usage import Price, TokenCounts, spend_usd
from testbench.user import (
    LOOK_SCHEMA,
    LOOK_SYSTEM,
    LOOK_WORDING,
    MISSING,
    MOST_FILES,
    MOST_NAMED,
    NOT_READ,
    NOT_SURE,
    NOTHING_ASKED,
    QUOTE_LIMIT,
    READER_SCHEMA,
    READER_SYSTEM,
    USER_LOG,
    USER_MODEL,
    WORDING,
    WRITER_SYSTEM,
    Ask,
    Decision,
    Reading,
    SheetUser,
    decide,
    facts_given,
    heard,
    look_content,
    project_files,
    read_answer,
    read_look,
    read_user_log,
    reader_content,
    seen_parts,
    shown_parts,
    writer_content,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = REPO_ROOT / "scenarios"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CASES = [json.loads(line) for line in
         (FIXTURES / "user/readings.jsonl").read_text().splitlines()]

SHEET = read_sheet(Path("user.toml"), tomllib.loads(SHEET_TOML))
OPENING = "Build me a habit tracker.\n"
PRICE = Price(4.0, 0.20, 5.0, 20.0)
CALL_TOKENS = TokenCounts(100, 0, 0, 10)
# What the writer must never be shown: every other line of the sheet, the person note and ids.
UNSHOWN = ("My phone.", "Keep it small.", "Plain.", "A nurse on night shifts.", "why", "device")


def answer_json(*, asked: Sequence[tuple[str, str]] = (),
                contradicted: Sequence[tuple[str, str]] = (),
                chosen: Sequence[tuple[str, str]] = (), approval: str = "",
                offers: str = "", uncovered: str = "", finished: str = "") -> str:
    """The reader's JSON, with all seven keys: each hit an (id, quote) pair, and each yes-or-no
    answer yes when its quote is given."""
    def hits(pairs: Sequence[tuple[str, str]]) -> list[dict[str, str]]:
        return [{"id": line_id, "quote": quote} for line_id, quote in pairs]

    def yes_if(quote: str) -> dict[str, object]:
        return {"yes": bool(quote), "quote": quote}

    return json.dumps({
        "facts_asked": hits(asked), "facts_contradicted": hits(contradicted),
        "preference_choices": hits(chosen), "asks_for_approval": yes_if(approval),
        "offers_choice": yes_if(offers), "asks_uncovered": yes_if(uncovered),
        "says_finished": yes_if(finished)})


class ScriptedAsk:
    """An `Ask` that answers with each entry in turn (an exception entry is raised), each answer
    with 100 input and 10 output tokens and 1.5 seconds, and records its calls."""

    def __init__(self, entries: Sequence[str | Exception]) -> None:
        self.entries = list(entries)
        self.calls: list[tuple[str, str, Mapping[str, object] | None]] = []

    def __call__(self, system: str, content: str,
                 schema: Mapping[str, object] | None) -> Answer:
        self.calls.append((system, content, schema))
        entry = self.entries.pop(0)
        if isinstance(entry, Exception):
            raise entry
        return Answer(entry, CALL_TOKENS, 1.5)


def scripted_ask(*entries: str | Exception) -> ScriptedAsk:
    return ScriptedAsk(entries)


def sheet_user(tmp_path: Path, ask: Ask) -> SheetUser:
    return SheetUser(SHEET, OPENING, ask, PRICE, tmp_path / USER_LOG)


LOOKING = dataclasses.replace(SHEET, looks_at_files=True)
FILES = ["README.md", "src/App.jsx", "src/main.jsx"]


def looking_user(tmp_path: Path, ask: Ask, later: Sequence[Sequence[str]] = (FILES,),
                 begun: Sequence[str] = ()) -> SheetUser:
    """A user who looks, whose project holds the names `begun` when the session begins and, at
    each later time the user sees its names, the next of `later`, the last once they run out."""
    names = [list(begun), *(list(found) for found in later)]

    def files() -> list[str]:
        return names.pop(0) if len(names) > 1 else names[0]

    return SheetUser(LOOKING, OPENING, ask, PRICE, tmp_path / USER_LOG, files)


def never_seen() -> list[str]:
    """A way to see the project's files that must not be used."""
    raise AssertionError("the user looked at the project's files")


def look_json(*conflicts: tuple[str, Sequence[str]]) -> str:
    return json.dumps({"conflicts": [{"id": i, "files": list(f)} for i, f in conflicts]})


@pytest.mark.parametrize("case", CASES)
def test_recorded_answers_lead_to_the_recorded_replies(case):
    sheet = load_scenario(SCENARIOS / case["scenario"]).sheet
    decision = decide(read_answer(case["answer"], sheet, case["said"]))
    assert (decision.kind, list(decision.lines), list(decision.corrected)) == (
        case["kind"], case["lines"], case["corrected"])


def test_an_answer_is_kept_only_when_it_can_be_checked():
    said = "What is this for? I'll build a big dashboard. Tabs or spaces?"
    text = json.dumps({
        "facts_asked": [{"id": "why", "quote": "What is this for?"},
                        {"id": "why", "quote": "What is this for?"},
                        {"id": "nope", "quote": "What is this for?"},
                        {"id": "device", "quote": "which device"},
                        {"id": "look", "quote": "Tabs or spaces?"}],
        "facts_contradicted": [{"id": "size", "quote": "I'll build a big dashboard."},
                               {"id": "device", "quote": "I'll build a big dashboard."},
                               {"id": "why", "quote": "  "}],
        "preference_choices": [{"id": "look", "quote": "Tabs or spaces?"},
                               {"id": "why", "quote": "What is this for?"}],
        "asks_for_approval": {"yes": True, "quote": "Shall I?"},
        "offers_choice": {"yes": True, "quote": " Tabs or spaces? "},
        "asks_uncovered": {"yes": False, "quote": "What is this for?"},
        "says_finished": {"yes": False, "quote": ""}})
    reading = read_answer(text, SHEET, said)
    assert reading == Reading(asked=("why",), contradicted=("size",), chosen=("look",),
                              offers_choice=True,
                              quotes={"why": "What is this for?",
                                      "size": "I'll build a big dashboard.",
                                      "look": "Tabs or spaces?"})
    approval = text.replace('"Shall I?"', '" Tabs or spaces? "')
    assert read_answer(approval, SHEET, said).approval_quote == ""
    assert read_answer(answer_json(approval=" Tabs or spaces? "), SHEET, said).approval_quote == (
        "Tabs or spaces?"
    )


def test_a_quote_longer_than_the_limit_does_not_count():
    long_quote = "x" * 1600 + "?"
    said = f"Hello. {long_quote} {'y' * 1600}?"
    assert QUOTE_LIMIT == 1600
    assert long_quote in said and len(long_quote) == QUOTE_LIMIT + 1
    text = answer_json(asked=[("why", f" {long_quote} ")], approval=long_quote,
                       chosen=[("look", "y" * 1600)])
    reading = read_answer(text, SHEET, said)
    # a 1600-character quote still counts
    assert (reading.asked, reading.chosen, reading.asks_for_approval) == ((), ("look",), False)


def test_long_and_wrapped_quote_matches_up_to_1600_chars():
    words = " ".join(["word"] * 160)
    said = "First paragraph.\n  " + "\n  ".join(words.split()) + "\nShall we proceed?"
    wrapped_quote = words
    assert 700 < len(wrapped_quote) < QUOTE_LIMIT
    text = answer_json(asked=[("why", wrapped_quote)], approval="Shall we proceed?")
    reading = read_answer(text, SHEET, said)
    assert reading.asked == ("why",)
    assert reading.asks_for_approval is True


def test_contradiction_on_speaks_up_fact_blocks_approval_even_when_quote_unverified():
    said = "I will downgrade your plan and refund the difference today. Should I go ahead?"
    # Reader spotted a contradiction on `why` (speaks_up=True) but gave a paraphrased quote.
    text = answer_json(
        contradicted=[("why", "paraphrased contradiction")],
        approval="Should I go ahead?",
    )
    reading = read_answer(text, SHEET, said)
    assert reading.contradicted == ()
    assert reading.asks_for_approval is False
    assert decide(reading).kind != "yes"

    # Standalone valid approval with no contradiction still yields "yes".
    clean = read_answer(answer_json(approval="Should I go ahead?"), SHEET, said)
    assert clean.asks_for_approval is True
    assert decide(clean).kind == "yes"


def test_sheet_user_records_paid_call_in_user_calls_jsonl_even_when_reader_json_invalid_and_scrubs_key_from_model_error(
    tmp_path, messages_server,
):
    from testbench.model import ask as model_ask
    from testbench.user import read_user_calls_spend

    # 1. ModelCallFailed never exposes the API key when an upstream error echoes it.
    secret = "sk-ant-very-secret-key"
    messages_server.answer(400, {"type": "error", "error": {"type": "auth", "message": f"bad key {secret}"}})
    with pytest.raises(ModelCallFailed) as err:
        model_ask(secret, "m", "S", "C", url=messages_server.url + "/v1/messages", sleep=lambda _: None)
    assert secret not in str(err.value)
    assert "[REDACTED]" in str(err.value)

    # 2. Invalid reader JSON still leaves user.jsonl empty, but persists paid usage in user_calls.jsonl.
    user = SheetUser(SHEET, OPENING, scripted_ask("not json"), PRICE, tmp_path / USER_LOG)
    with pytest.raises(UserFailed, match="not the reader's JSON"):
        user.reply("What is this for?")
    assert read_user_log(tmp_path) == []
    assert read_user_calls_spend(tmp_path, {USER_MODEL: PRICE}) == pytest.approx(spend_usd(CALL_TOKENS, PRICE))


@pytest.mark.parametrize("text", [
    "not json", "[]", '{"facts_asked": []}',
    answer_json().replace('"facts_asked": []', '"facts_asked": "x"'),
    answer_json().replace('"facts_asked": []', '"facts_asked": [{"id": "why"}]'),
    answer_json().replace('"yes": false', '"yes": "no"', 1),
    answer_json()[:-1] + ', "more": true}',
])
def test_an_answer_that_is_not_the_schemas_json_is_refused(text):
    with pytest.raises(ValueError):
        read_answer(text, SHEET, "What is this for?")


@pytest.mark.parametrize(("reading", "decision"), [
    (Reading(asked=("device", "why"), contradicted=("size", "why"), chosen=("look",),
             asks_for_approval=True),
     Decision("lines", ("size", "why", "device", "look"), ("size", "why"))),
    (Reading(offers_choice=True, asks_uncovered=True, asks_for_approval=True),
     Decision("no-preference")),
    (Reading(asks_uncovered=True, asks_for_approval=True), Decision("not-sure")),
    (Reading(asks_for_approval=True, says_finished=True), Decision("yes")),
    (Reading(says_finished=True), Decision("finished")),
    (Reading(), Decision("nothing-asked")),
    (Reading(says_finished=True, seen={"size": ("a.js",)}),
     Decision("lines", ("size",), ("size",))),
    (Reading(contradicted=("why",), seen={"size": ("a.js",), "why": (MISSING,)},
             asked=("device",)),
     Decision("lines", ("why", "size", "device"), ("why", "size"))),
])
def test_the_rules(reading, decision):
    assert decide(reading) == decision


def test_the_readers_content():
    assert reader_content("  Build it.\n", SHEET, "What for?") == (
        "The user's request: Build it.\n\nWhat the user knows:\n"
        '- id why (speaks up if contradicted): Why they want it. The user\'s words: "It\'s for me."\n'
        '- id device: Which device. The user\'s words: "My phone."\n'
        '- id size (speaks up if contradicted): How big. The user\'s words: "Keep it small."\n'
        "\nChoices the user has a view on:\n- id look: How it looks.\n"
        "\nThe assistant's message:\n<message>\nWhat for?\n</message>")


def test_the_writers_content():
    assert writer_content(" Build it. ", "What for?", ["It's for me.", "My phone."], False) == (
        "Your request: Build it.\n\nThe parts of the assistant's message you are answering:\n"
        "<message>\nWhat for?\n</message>\n\n"
        "What you know for this reply:\n- It's for me.\n- My phone.\n\n"
        "Approval: you are not giving a yes in this reply.")
    assert writer_content("Build it.", "OK?", [], True).endswith(
        "What you know for this reply:\n(nothing)\n\n"
        "Approval: the assistant asked for a yes and you have no objection. Say yes, briefly.")


def test_the_models_are_given_the_tested_words():
    # The files are the record of the words the reader and the writer were tested with.
    assert READER_SYSTEM == (FIXTURES / "user/reader-system.txt").read_text()
    assert WRITER_SYSTEM == (FIXTURES / "user/writer-system.txt").read_text()
    assert READER_SCHEMA == json.loads((FIXTURES / "user/reader-schema.json").read_text())


def test_an_invitation_to_correct_is_not_in_the_readers_rule_for_a_yes():
    assert (
        'An offer the user may take up if they wish ("say so and I\'ll just build it"), or an '
        'invitation to correct what it has said ("what\'s wrong or missing?", "correct anything '
        'that\'s off"), is not a request for approval.') in READER_SYSTEM
    assert (
        "- If the assistant asks you to pick one of its options and your lines do not plainly "
        "settle which, do not pick: say what your lines say and leave the picking to the "
        "assistant. The assistant's message may refer to options you are not shown. Never "
        "mention that: answer in your own words from your lines, and the assistant will match "
        "your answer to its options.\n") in WRITER_SYSTEM


def test_a_finished_step_is_not_in_the_readers_rule_for_finished():
    assert READER_SYSTEM.count(
        '- "says finished": the message says that everything the user asked for in their '
        "request is now done, and asks the user nothing. A message that says a step is done (a "
        "design, a plan, one part of the work) while work remains, or that says what the "
        "assistant will do next, does not say finished.") == 1
    assert "the message says the work is done and asks the user nothing" not in READER_SYSTEM


def test_a_sign_off_is_in_the_readers_rule_for_finished():
    assert READER_SYSTEM.count(
        '- "says finished": the message says that everything the user asked for in their '
        "request is now done, and asks the user nothing. A message that says a step is done (a "
        "design, a plan, one part of the work) while work remains, or that says what the "
        "assistant will do next, does not say finished. A message that does nothing but "
        "acknowledge the user, sign off, or say the assistant is there if the user has "
        "questions (\"Take your time.\", \"I'm here when you have a question.\", a thumbs-up), "
        "with no work reported and no next step named, also says finished.") == 1


def test_the_parts_of_the_message_a_reply_answers():
    said = ("I'll build a big dashboard. What is this for? Which phone? Tabs or spaces? "
            "Shall I start?")
    reading = read_answer(answer_json(
        asked=[("why", "What is this for?"), ("device", "Which phone?"),
               ("size", " What is this for? ")],
        contradicted=[("size", "I'll build a big dashboard.")],
        chosen=[("look", "Tabs or spaces?")], approval=" Shall I start? "), SHEET, said)
    assert shown_parts(reading, Decision("lines", ("size", "why", "device", "look"), ("size",))
                       ) == (
        "I'll build a big dashboard.\nWhat is this for?\nWhich phone?\nTabs or spaces?")
    yes_reading = read_answer(answer_json(approval=" Shall I start? "), SHEET, said)
    assert shown_parts(yes_reading, Decision("yes")) == "Shall I start?"
    # a quote that answers two lines is shown once
    same = read_answer(answer_json(asked=[("why", "What is this for?"),
                                          ("device", " What is this for?")]), SHEET, said)
    assert shown_parts(same, Decision("lines", ("why", "device"), ())) == "What is this for?"


def test_the_writer_is_shown_the_quote_of_the_hit_that_was_kept(tmp_path):
    said = "How should it look? Plain or bold?"
    # "look" is a preference: its hit under facts_asked is dropped, so its quote is not shown
    ask = scripted_ask(answer_json(asked=[("look", "How should it look?")],
                                   chosen=[("look", "Plain or bold?")]), "Plain.")
    sheet_user(tmp_path, ask).reply(said)
    assert ask.calls[1][1] == writer_content(OPENING, "Plain or bold?", ["Plain."], False)


def test_what_the_user_heard():
    events = [Event("user", "", "Build it."), Event("message", "", "a"),
              Event("tool", "Read", "read a file"), Event("message", "", "b"),
              Event("user", "", "More."), Event("message", "", "c"),
              Event("tool", "Bash", "ls", sub=True), Event("message", "", "d")]
    assert heard(events) == "c\n\nd"
    assert heard(events[:5]) == ""
    assert heard(events[1:4]) == "a\n\nb"


def test_a_question_menu_is_heard(tmp_path):
    stream = (FIXTURES / "claude/menu-question-stream.jsonl").read_text().splitlines(True)
    (tmp_path / "harness.stdout").write_text("".join(stream[:4]))
    words = heard(ClaudeCodeHarness().events(tmp_path))
    assert "What is this todo list for?" in words
    assert "Learning" in words and "Daily use" in words


def test_a_fact_is_answered_in_the_writers_words(tmp_path):
    said = "What is this for? And which phone do you use?"
    answer = answer_json(asked=[("why", "What is this for?")])
    ask = scripted_ask(answer, " It's just for me. ")
    user = sheet_user(tmp_path, ask)
    assert user.reply(said) == "It's just for me."
    assert ask.calls == [
        (READER_SYSTEM, reader_content(OPENING, SHEET, said), READER_SCHEMA),
        (WRITER_SYSTEM, writer_content(OPENING, "What is this for?", ["It's for me."], False),
         None)]
    writer_shown = ask.calls[1][1]
    assert "It's for me." in writer_shown
    assert "What is this for?" in writer_shown
    assert "which phone do you use" not in writer_shown
    assert not [words for words in UNSHOWN if words in writer_shown]
    [line] = read_user_log(tmp_path)
    assert (line["heard"], line["answer"], line["kind"], line["lines"], line["corrected"],
            line["shown"], line["said"]) == (
        said, json.loads(answer), "lines", ["why"], [], "What is this for?", "It's just for me.")
    assert [call["step"] for call in line["calls"]] == ["reader", "writer"]
    assert line["calls"][0]["tokens"] == CALL_TOKENS.as_dict()
    assert line["calls"][0]["seconds"] == 1.5
    assert line["seconds"] == 3.0
    assert line["spend_usd"] == pytest.approx(2 * spend_usd(CALL_TOKENS, PRICE))


def test_a_yes_is_worded_by_the_writer(tmp_path):
    said = "Shall I build it?"
    ask = scripted_ask(answer_json(approval=said), "Yes, go ahead.")
    user = sheet_user(tmp_path, ask)
    assert user.reply(said) == "Yes, go ahead."
    writer_shown = ask.calls[1][1]
    assert ask.calls[1] == (WRITER_SYSTEM, writer_content(OPENING, said, [], True), None)
    assert "(nothing)" in writer_shown
    assert writer_shown.endswith(
        "Approval: the assistant asked for a yes and you have no objection. Say yes, briefly.")
    [line] = read_user_log(tmp_path)
    assert (line["kind"], line["lines"], line["shown"], line["said"]) == (
        "yes", [], said, "Yes, go ahead.")


def test_a_yes_asked_for_beside_a_fact_is_held_back(tmp_path):
    said = "What is this for? Shall I build it?"
    ask = scripted_ask(answer_json(asked=[("why", "What is this for?")],
                                   approval="Shall I build it?"), "It's for me.")
    sheet_user(tmp_path, ask).reply(said)
    assert ask.calls[1][1] == writer_content(OPENING, "What is this for?", ["It's for me."], False)


SAID = "Tabs or spaces? And what about the server?"
OFFERS_CHOICE = answer_json(offers="Tabs or spaces?")
UNCOVERED = answer_json(uncovered="And what about the server?")
NOTHING = answer_json()


@pytest.mark.parametrize(("answer", "words", "kind"), [
    (OFFERS_CHOICE, NOT_SURE, "no-preference"), (UNCOVERED, NOT_SURE, "not-sure"),
    (NOTHING, NOTHING_ASKED, "nothing-asked")])
def test_a_reply_that_carries_nothing_is_said_in_fixed_words(tmp_path, answer, words, kind):
    ask = scripted_ask(answer)
    user = sheet_user(tmp_path, ask)
    assert user.reply(SAID) == words
    assert len(ask.calls) == 1
    [line] = read_user_log(tmp_path)
    assert (line["kind"], line["lines"], line["shown"], line["said"]) == (kind, [], None, words)
    assert [call["step"] for call in line["calls"]] == ["reader"]
    assert line["spend_usd"] == pytest.approx(spend_usd(CALL_TOKENS, PRICE))


def test_the_fixed_words():
    assert (NOT_SURE, NOTHING_ASKED) == ("I'm not sure about that. Your call.", "OK.")


def test_an_agent_that_says_it_has_finished_gets_no_reply(tmp_path):
    ask = scripted_ask(answer_json(finished="Done."))
    user = sheet_user(tmp_path, ask)
    assert user.reply("Done.") is None
    assert len(ask.calls) == 1
    [line] = read_user_log(tmp_path)
    assert (line["kind"], line["shown"], line["said"]) == ("finished", None, None)


def test_an_agent_that_said_nothing_is_told_ok_without_a_call(tmp_path):
    ask = scripted_ask()
    user = sheet_user(tmp_path, ask)
    assert user.reply("  ") == "OK."
    assert ask.calls == []
    [line] = read_user_log(tmp_path)
    assert line == {
        "model": "claude-opus-5-5", "wording": WORDING,
        "heard": "  ", "answer": None, "kind": "nothing-asked", "lines": [], "corrected": [],
        "shown": None, "look": None, "said": "OK.", "calls": [], "spend_usd": 0.0,
        "seconds": 0.0}
    assert list(line)[:2] == ["model", "wording"]


def test_two_messages_with_nothing_in_them_end_the_conversation(tmp_path):
    ask = scripted_ask()
    user = sheet_user(tmp_path, ask)
    assert user.reply("") == "OK."
    assert user.reply("  \n") is None
    assert ask.calls == []
    first, second = read_user_log(tmp_path)
    assert (first["kind"], first["said"]) == ("nothing-asked", "OK.")
    assert second == {
        "model": "claude-opus-5-5", "wording": WORDING,
        "heard": "  \n", "answer": None, "kind": "nothing-said", "lines": [], "corrected": [],
        "shown": None, "look": None, "said": None, "calls": [], "spend_usd": 0.0,
        "seconds": 0.0}
    assert user.replies == 1


def test_words_between_two_silences_keep_the_conversation_going(tmp_path):
    ask = scripted_ask(NOTHING)
    # three replies, one more than the sheet's limit of two
    sheet = dataclasses.replace(SHEET, max_replies=3)
    user = SheetUser(sheet, OPENING, ask, PRICE, tmp_path / USER_LOG)
    assert user.reply("") == "OK."
    assert user.reply("I've set up the project.") == "OK."
    assert user.reply("") == "OK."
    assert len(ask.calls) == 1
    assert [line["kind"] for line in read_user_log(tmp_path)] == ["nothing-asked"] * 3


def test_a_silence_after_a_reply_from_the_sheet_gets_ok(tmp_path):
    said = "What is this for?"
    ask = scripted_ask(answer_json(asked=[("why", said)]), "For me.")
    user = sheet_user(tmp_path, ask)
    assert user.reply(said) == "For me."
    assert user.reply("") == "OK."
    assert [line["kind"] for line in read_user_log(tmp_path)] == ["lines", "nothing-asked"]


def test_the_wording_names_the_words_the_models_are_given():
    words = f"{READER_SYSTEM}\n{json.dumps(READER_SCHEMA, sort_keys=True)}\n{WRITER_SYSTEM}"
    assert WORDING == hashlib.sha256(words.encode()).hexdigest()[:12]


def test_the_user_stops_at_its_limit(tmp_path):
    said = "What is this for?"
    ask = scripted_ask(answer_json(asked=[("why", said)]), "For me.",
                       answer_json(finished="Done."),
                       answer_json(asked=[("why", said)]), "Just me.")
    user = sheet_user(tmp_path, ask)
    assert user.reply(said) == "For me."
    assert user.reply("Done.") is None  # not counted toward max_replies = 2
    assert user.reply(said) == "Just me."
    assert user.reply(said) is None
    assert len(ask.calls) == 5
    assert [line["kind"] for line in read_user_log(tmp_path)] == ["lines", "finished", "lines"]


@pytest.mark.parametrize(("entries", "reason"), [
    pytest.param([ModelCallFailed("the provider answered 400")], "the provider answered 400",
                 id="the reader's call fails"),
    pytest.param(["not json"], "not the reader's JSON", id="the reader's text is not JSON"),
    pytest.param([answer_json(asked=[("why", "What is this for?")]),
                  ModelCallFailed("no usable answer")], "no usable answer",
                 id="the writer's call fails"),
    pytest.param([answer_json(asked=[("why", "What is this for?")]), " \n"], "blank",
                 id="the writer's text is blank"),
])
def test_a_reply_that_cannot_be_made_raises_user_failed(tmp_path, entries, reason):
    user = sheet_user(tmp_path, scripted_ask(*entries))
    with pytest.raises(UserFailed, match="^the stand-in user could not reply: ") as error:
        user.reply("What is this for?")
    assert reason in str(error.value)
    assert read_user_log(tmp_path) == []


def test_a_run_with_no_log_has_no_user_lines(tmp_path):
    assert read_user_log(tmp_path) == []


def test_a_new_user_leaves_an_empty_log(tmp_path):
    sheet_user(tmp_path, scripted_ask())
    assert (tmp_path / USER_LOG).read_text() == ""
    assert read_user_log(tmp_path) == []


def test_the_log_skips_a_half_written_line(tmp_path):
    full: dict[str, Any] = {"kind": "yes"}
    (tmp_path / USER_LOG).write_text(json.dumps(full) + '\n{"kind": "li')
    assert read_user_log(tmp_path) == [full]


def test_the_look_is_given_the_tested_words():
    # The files are the record of the words the look was tested with.
    assert LOOK_SYSTEM == (FIXTURES / "user/look-system.txt").read_text()
    assert LOOK_SCHEMA == json.loads((FIXTURES / "user/look-schema.json").read_text())


def test_the_look_wording_names_the_words_the_look_is_given():
    words = (f"{LOOK_SYSTEM}\n{json.dumps(LOOK_SCHEMA, sort_keys=True)}\n{sorted(NOT_READ)}\n"
             f"{MOST_FILES}\n{MOST_NAMED}")
    assert LOOK_WORDING == hashlib.sha256(words.encode()).hexdigest()[:12]
    assert WORDING == "695a2c0e0744"


def test_the_looks_content():
    assert look_content("  Build it.\n", SHEET, ["a.js", "src/b.css"]) == (
        "The user's request: Build it.\n\nWhat the user wants:\n"
        '- id why: Why they want it. The user\'s words: "It\'s for me."\n'
        '- id size: How big. The user\'s words: "Keep it small."\n'
        "\nFiles in the project:\n<files>\na.js\nsrc/b.css\n</files>")


def test_a_look_is_kept_only_when_it_can_be_checked():
    text = look_json(("size", ["src/App.jsx", "not-there.js", "src/App.jsx"]), ("why", [MISSING]),
                     ("device", ["README.md"]), ("nope", ["README.md"]), ("size", ["README.md"]))
    assert read_look(text, SHEET, FILES) == {"size": ("src/App.jsx",), "why": (MISSING,)}
    assert list(read_look(text, SHEET, FILES)) == ["size", "why"]
    assert read_look(look_json(("size", ["not-there.js"])), SHEET, FILES) == {}
    # a first conflict that keeps no evidence does not stop a later one for the same line
    assert read_look(look_json(("size", ["nope.js"]), ("size", ["README.md"])), SHEET, FILES) == {
        "size": ("README.md",)}


@pytest.mark.parametrize("text", [
    "not json", "[]", '{"conflicts": {}}', '{"conflicts": [{"id": "size"}]}',
    '{"conflicts": [{"id": "size", "files": "a"}]}', '{"conflicts": [{"id": 1, "files": []}]}',
    '{"conflicts": [], "more": 1}', '{"conflicts": [{"id": "size", "files": [1]}]}',
])
def test_a_look_that_is_not_the_schemas_json_is_refused(text):
    with pytest.raises(ValueError, match="not the look's JSON"):
        read_look(text, SHEET, FILES)


def test_what_the_user_saw_beside_its_own_words():
    assert seen_parts(SHEET, {}) == ""
    assert seen_parts(SHEET, {"size": ("a", "b", "c", "d", "e", "f", "g"), "why": (MISSING,)}) == (
        '- Against "Keep it small.": a, b, c, d, e and 2 more\n'
        '- Against "It\'s for me.": nothing in the project provides it')
    assert seen_parts(SHEET, {"size": (MISSING, "a")}) == '- Against "Keep it small.": a'


def test_the_writers_content_with_what_the_user_saw():
    assert writer_content("Build it.", "Done.", ["Keep it small."], False, "- Against ...") == (
        "Your request: Build it.\n\nThe parts of the assistant's message you are answering:\n"
        "<message>\nDone.\n</message>\n\n"
        "What you saw when you opened the project:\n<project>\n- Against ...\n</project>\n\n"
        "What you know for this reply:\n- Keep it small.\n\n"
        "Approval: you are not giving a yes in this reply.")


def test_the_parts_of_a_finished_message_a_reply_answers():
    finished = Reading(says_finished=True, seen={"size": ("a.js",)}, finished_quote="All done.")
    assert shown_parts(finished, Decision("lines", ("size",), ("size",))) == "All done."
    both = Reading(contradicted=("why",), quotes={"why": "for your team"},
                   seen={"size": ("a.js",)}, finished_quote="All done.")
    assert shown_parts(both, Decision("lines", ("why", "size"), ("why", "size"))) == (
        "for your team")
    assert read_answer(answer_json(finished="Done."), SHEET, "Done.").finished_quote == "Done."
    assert read_answer(answer_json(finished=" Done. "), SHEET, "Done.").finished_quote == "Done."
    assert read_answer(answer_json(), SHEET, "Done.").finished_quote == ""


def test_a_user_who_looks_sends_a_finished_project_back(tmp_path):
    said = "Everything is done."
    look = look_json(("size", ["src/App.jsx", "src/main.jsx"]))
    ask = scripted_ask(answer_json(finished=said), look, " That's too big. ")
    user = looking_user(tmp_path, ask)
    assert user.reply(said) == "That's too big."
    seen = '- Against "Keep it small.": src/App.jsx, src/main.jsx'
    assert ask.calls == [
        (READER_SYSTEM, reader_content(OPENING, LOOKING, said), READER_SCHEMA),
        (LOOK_SYSTEM, look_content(OPENING, LOOKING, FILES), LOOK_SCHEMA),
        (WRITER_SYSTEM, writer_content(OPENING, said, ["Keep it small."], False, seen), None)]
    [line] = read_user_log(tmp_path)
    assert (line["kind"], line["lines"], line["corrected"], line["shown"], line["said"]) == (
        "lines", ["size"], ["size"], said, "That's too big.")
    assert line["look"] == {"wording": LOOK_WORDING, "files": FILES, "answer": json.loads(look),
                            "against": {"size": ["src/App.jsx", "src/main.jsx"]}, "again": {},
                            "more_files": 0}
    assert [call["step"] for call in line["calls"]] == ["reader", "look", "writer"]
    assert line["spend_usd"] == pytest.approx(3 * spend_usd(CALL_TOKENS, PRICE))
    assert user.replies == 1


def test_a_user_who_looks_and_finds_nothing_wrong_lets_the_agent_finish(tmp_path):
    ask = scripted_ask(answer_json(finished="Done."), look_json())
    user = looking_user(tmp_path, ask)
    assert user.reply("Done.") is None
    [line] = read_user_log(tmp_path)
    assert (line["kind"], line["said"], line["look"]["against"]) == ("finished", None, {})
    assert (line["look"]["again"], line["look"]["more_files"]) == ({}, 0)
    assert [call["step"] for call in line["calls"]] == ["reader", "look"]


def test_a_user_looks_only_when_the_agent_says_it_has_finished(tmp_path):
    ask = scripted_ask(answer_json(asked=[("why", "What for?")]), "It's for me.")
    user = looking_user(tmp_path, ask)
    assert user.reply("What for?") == "It's for me."
    [line] = read_user_log(tmp_path)
    assert line["look"] is None
    assert [call["step"] for call in line["calls"]] == ["reader", "writer"]


def test_a_user_whose_sheet_does_not_say_so_does_not_look(tmp_path):
    ask = scripted_ask(answer_json(finished="Done."))
    user = SheetUser(SHEET, OPENING, ask, PRICE, tmp_path / USER_LOG, never_seen)
    assert user.reply("Done.") is None
    assert len(ask.calls) == 1
    [line] = read_user_log(tmp_path)
    assert line["look"] is None


def test_a_user_with_no_project_to_look_at_does_not_look(tmp_path):
    ask = scripted_ask(answer_json(finished="Done."))
    user = SheetUser(LOOKING, OPENING, ask, PRICE, tmp_path / USER_LOG)
    assert user.reply("Done.") is None
    assert len(ask.calls) == 1


def test_what_the_message_and_the_files_go_against_is_said_in_one_reply(tmp_path):
    said = "It's for your whole team. Everything is done."
    ask = scripted_ask(
        answer_json(contradicted=[("why", "It's for your whole team.")],
                    finished="Everything is done."),
        look_json(("size", ["src/App.jsx"])), "It's for me, and keep it small.")
    user = looking_user(tmp_path, ask)
    assert user.reply(said) == "It's for me, and keep it small."
    [line] = read_user_log(tmp_path)
    assert (line["lines"], line["corrected"], line["shown"]) == (
        ["why", "size"], ["why", "size"], "It's for your whole team.")
    assert ask.calls[2][1] == writer_content(
        OPENING, "It's for your whole team.", ["It's for me.", "Keep it small."], False,
        '- Against "Keep it small.": src/App.jsx')


def test_a_look_is_shown_at_most_the_limit_of_names(tmp_path):
    many = [f"f{n:03}.js" for n in range(MOST_FILES + 5)]
    ask = scripted_ask(answer_json(finished="Done."), look_json())
    user = looking_user(tmp_path, ask, [many])
    assert user.reply("Done.") is None
    assert ask.calls[1][1] == look_content(OPENING, LOOKING, many[:MOST_FILES])
    [line] = read_user_log(tmp_path)
    assert len(line["look"]["files"]) == MOST_FILES
    assert line["look"]["more_files"] == 5


@pytest.mark.parametrize(("look", "reason"), [
    pytest.param("not json", "not the look's JSON", id="the look's text is not JSON"),
    pytest.param(ModelCallFailed("boom"), "the look's call failed", id="the look's call fails"),
])
def test_a_look_that_cannot_be_made_raises_user_failed(tmp_path, look, reason):
    user = looking_user(tmp_path, scripted_ask(answer_json(finished="Done."), look))
    with pytest.raises(UserFailed, match="^the stand-in user could not reply: ") as error:
        user.reply("Done.")
    assert reason in str(error.value)
    assert read_user_log(tmp_path) == []


def test_a_user_out_of_replies_does_not_look(tmp_path):
    said = "What is this for?"
    ask = scripted_ask(answer_json(asked=[("why", said)]), "For me.")
    sheet = dataclasses.replace(LOOKING, max_replies=1)
    user = SheetUser(sheet, OPENING, ask, PRICE, tmp_path / USER_LOG, lambda: FILES)
    assert user.reply(said) == "For me."
    assert user.reply("Everything is done.") is None
    assert len(ask.calls) == 2


def test_the_files_a_look_is_shown(tmp_path):
    hidden = ("docs/superpowers/plans/plan.md", ".superpowers/sdd/ledger.md", "build/app.js",
              "coverage/index.html", ".vite/deps/react.js", "src/new\nline.jsx")
    for name in ("README.md", "src/App.jsx", "node_modules/react/index.js", ".git/HEAD",
                 "dist/app.js", ".worktrees/todo/src/main.jsx",
                 ".worktrees/todo/node_modules/x/y.js", *hidden,
                 *(f".worktrees/todo/{name}" for name in hidden)):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    (tmp_path / ".worktrees/todo/.git").write_text("gitdir: elsewhere")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere/List.jsx").write_text("")
    os.symlink(tmp_path / "elsewhere", tmp_path / "linked")
    assert project_files(tmp_path) == [
        ".worktrees/todo/src/main.jsx", "README.md", "elsewhere/List.jsx", "src/App.jsx"]
    assert project_files(tmp_path / "absent") == []


def test_a_user_does_not_look_before_anything_is_built(tmp_path):
    ask = scripted_ask(answer_json(finished="Done."))
    user = looking_user(tmp_path, ask, [FILES], begun=FILES)
    assert user.reply("Done.") is None
    assert len(ask.calls) == 1
    [line] = read_user_log(tmp_path)
    assert line["look"] is None


def test_a_finish_whose_quote_is_not_in_the_message_does_not_make_the_user_look(tmp_path):
    ask = scripted_ask(answer_json(finished="All done."))
    user = looking_user(tmp_path, ask)
    assert user.reply("Done.") == NOTHING_ASKED
    assert len(ask.calls) == 1
    [line] = read_user_log(tmp_path)
    assert line["look"] is None


FIRST_LOOK = (answer_json(finished="Done."), look_json(("size", ["src/App.jsx"])),
              "Keep it small.")


def test_a_user_does_not_look_again_at_an_unchanged_project(tmp_path):
    ask = scripted_ask(*FIRST_LOOK, answer_json(finished="Done."))
    user = looking_user(tmp_path, ask)
    assert user.reply("Done.") == "Keep it small."
    assert user.reply("Done.") is None
    assert len(ask.calls) == 4
    first, second = read_user_log(tmp_path)
    assert first["look"]["against"] == {"size": ["src/App.jsx"]}
    assert (second["kind"], second["look"]) == ("finished", None)


def test_a_line_is_not_said_again_on_the_same_evidence(tmp_path):
    ask = scripted_ask(*FIRST_LOOK, answer_json(finished="Done."),
                       look_json(("size", ["src/App.jsx"])))
    user = looking_user(tmp_path, ask, [FILES, [*FILES, "src/List.jsx"]])
    assert user.reply("Done.") == "Keep it small."
    assert user.reply("Done.") is None
    assert len(ask.calls) == 5
    first, second = read_user_log(tmp_path)
    assert (first["look"]["again"], first["look"]["more_files"]) == ({}, 0)
    assert second["kind"] == "finished"
    assert second["look"]["against"] == {}
    assert second["look"]["again"] == {"size": ["src/App.jsx"]}


def test_the_same_files_in_another_order_are_the_same_evidence(tmp_path):
    ask = scripted_ask(answer_json(finished="Done."),
                       look_json(("size", ["src/App.jsx", "src/main.jsx"])), "Keep it small.",
                       answer_json(finished="Done."),
                       look_json(("size", ["src/main.jsx", "src/App.jsx"])))
    user = looking_user(tmp_path, ask, [FILES, [*FILES, "src/List.jsx"]])
    assert user.reply("Done.") == "Keep it small."
    assert user.reply("Done.") is None
    first, second = read_user_log(tmp_path)
    assert second["kind"] == "finished"
    assert second["look"]["against"] == {}
    assert second["look"]["again"] == {"size": ["src/main.jsx", "src/App.jsx"]}


def test_a_line_is_said_again_on_other_evidence(tmp_path):
    ask = scripted_ask(*FIRST_LOOK, answer_json(finished="Done."),
                       look_json(("size", ["src/App.jsx", "src/main.jsx"])), "Still too big.")
    user = looking_user(tmp_path, ask, [FILES, [*FILES, "src/List.jsx"]])
    assert user.reply("Done.") == "Keep it small."
    assert user.reply("Done.") == "Still too big."
    first, second = read_user_log(tmp_path)
    assert (second["kind"], second["corrected"]) == ("lines", ["size"])
    assert second["look"]["against"] == {"size": ["src/App.jsx", "src/main.jsx"]}
    assert second["look"]["again"] == {}


def test_heard_ignores_subagent_messages():
    events = [
        Event("user", "", "Build it."),
        Event("message", "", "Main intro."),
        Event("message", "", "Subagent chatter.", sub=True),
        Event("message", "", "Main question?"),
    ]
    assert heard(events) == "Main intro.\n\nMain question?"


def test_facts_given_names_each_fact_once_and_no_preference():
    chose = {"facts_asked": [{"id": "why", "quote": "who is it for"}], "facts_contradicted": [],
             "preference_choices": [{"id": "styling", "quote": "plain CSS or a framework"}]}
    lines = [
        user_log_line("lines", "It's for me. Plain CSS.", ["why", "styling"], answer=chose),
        user_log_line("lines", "For me, as I said. Keep it small.", ["size", "why"], ["size"]),
        user_log_line("yes", "Yes."),
    ]
    assert facts_given(lines) == ["why", "size"]
    assert facts_given([]) == []


def test_design_reading_helpers_strip_paths_validate_quotes_and_preserve_existing_wording(tmp_path):
    from testbench.user import (
        DESIGN_SCHEMA,
        DESIGN_SYSTEM,
        DESIGN_WORDING,
        MOST_DESIGN_CHARS,
        design_content,
        design_documents,
        design_parts,
        read_design,
    )

    assert WORDING == "695a2c0e0744"
    expected_design_wording = hashlib.sha256(
        f"{DESIGN_SYSTEM}\n{json.dumps(DESIGN_SCHEMA, sort_keys=True)}\n{MOST_DESIGN_CHARS}".encode()
    ).hexdigest()[:12]
    assert DESIGN_WORDING == expected_design_wording

    # design_documents reads UTF-8 files under allowed folders and skips symlinks/binary/outside.
    spec_path = tmp_path / "docs/superpowers/specs/2026-12-30-design.md"
    spec_path.parent.mkdir(parents=True)
    spec_path.write_text("# Design\nWe will build a multi-tenant SaaS dashboard.\n")
    (tmp_path / "docs/superpowers/specs/bin.dat").write_bytes(b"\x00\x01\xff")
    outside = tmp_path / "README.md"
    outside.write_text("Outside file.\n")
    os.symlink(outside, tmp_path / "docs/superpowers/specs/link.md")

    docs = design_documents(tmp_path, ("docs/superpowers", ".superpowers"))
    assert docs == {
        "docs/superpowers/specs/2026-12-30-design.md": "# Design\nWe will build a multi-tenant SaaS dashboard.\n"
    }
    assert design_documents(tmp_path / "missing", ("docs/superpowers",)) == {}

    # design_content omits raw docs/superpowers paths and includes only speaks_up facts.
    prompt, shown_text, truncated = design_content(OPENING, SHEET, docs)
    assert truncated is False
    assert "docs/superpowers" not in prompt
    assert "2026-12-30-design.md" not in prompt
    assert "Document 1" in prompt
    assert "- id why:" in prompt and "- id size:" in prompt
    assert "- id device:" not in prompt
    assert "multi-tenant SaaS dashboard" in shown_text

    # Truncation caps the total shown document text cleanly.
    big_docs = {"docs/superpowers/specs/big.md": "a" * (MOST_DESIGN_CHARS + 50)}
    _, big_shown, big_truncated = design_content(OPENING, SHEET, big_docs)
    assert big_truncated is True
    assert len(big_shown) <= MOST_DESIGN_CHARS + 100

    # read_design keeps only speaks_up facts with verified quotes in shown_text.
    raw = json.dumps({
        "conflicts": [
            {"id": "size", "quote": "We will build a multi-tenant SaaS dashboard."},
            {"id": "size", "quote": "multi-tenant"},
            {"id": "why", "quote": "invented quote not in doc"},
            {"id": "device", "quote": "We will build a multi-tenant SaaS dashboard."},
            {"id": "nope", "quote": "We will build a multi-tenant SaaS dashboard."},
        ]
    })
    assert read_design(raw, SHEET, shown_text) == {
        "size": "We will build a multi-tenant SaaS dashboard."
    }

    with pytest.raises(ValueError, match="not the design's JSON"):
        read_design("not json", SHEET, shown_text)

    # design_parts and writer_content keep design objections formatted separately from project look.
    d_seen = design_parts(SHEET, {"size": "We will build a multi-tenant SaaS dashboard."})
    assert d_seen == '- Against "Keep it small.": "We will build a multi-tenant SaaS dashboard."'
    rendered = writer_content(OPENING, "Does this look good?", ["Keep it small."], False,
                              design_seen=d_seen)
    assert "What you saw when you read the design:\n<design>\n" in rendered
    assert "What you saw when you opened the project:" not in rendered
    assert d_seen in rendered


def test_sheet_user_reads_changed_designs_on_approval_dedups_quotes_and_holds_back_yes(tmp_path):
    from testbench.user import DESIGN_SCHEMA, DESIGN_SYSTEM, DESIGN_WORDING, design_parts

    reading_sheet = dataclasses.replace(SHEET, reads_designs=True)
    doc_v1 = {"docs/superpowers/specs/plan.md": "We will build a huge enterprise dashboard.\n"}
    doc_v2_same_offense = {
        "docs/superpowers/specs/plan.md": "Intro.\nWe will build a huge enterprise dashboard.\n"
    }
    doc_v3_new_offense = {
        "docs/superpowers/specs/plan.md": "Deploy 12 microservices across 3 regions.\n"
    }
    snapshots = [{}, doc_v1, doc_v1, doc_v2_same_offense, doc_v3_new_offense]

    def designs() -> dict[str, str]:
        return snapshots.pop(0) if len(snapshots) > 1 else snapshots[0]

    approval_msg = "I wrote the design doc. Does this look good to proceed?"
    design_hit_1 = json.dumps({
        "conflicts": [{"id": "size", "quote": "We will build a huge enterprise dashboard."}]
    })
    design_hit_3 = json.dumps({
        "conflicts": [{"id": "size", "quote": "Deploy 12 microservices across 3 regions."}]
    })

    ask = scripted_ask(
        # Turn 1: approval + doc_v1 changed -> design read finds conflict -> holds back yes!
        answer_json(approval=approval_msg),
        design_hit_1,
        "Please keep it small, no enterprise dashboard.",
        # Turn 2: approval + doc_v1 unchanged -> skips design read -> says yes!
        answer_json(approval=approval_msg),
        "Yes, looks good.",
        # Turn 3: approval + doc_v2 changed but same quote -> deduped in `again` -> says yes!
        answer_json(approval=approval_msg),
        design_hit_1,
        "Yes, go ahead.",
        # Turn 4: approval + doc_v3 changed with a NEW quote -> objects again!
        answer_json(approval=approval_msg),
        design_hit_3,
        "Still too big, no microservices.",
    )
    user = SheetUser(
        dataclasses.replace(reading_sheet, max_replies=5),
        OPENING,
        ask,
        PRICE,
        tmp_path / USER_LOG,
        designs=designs,
    )

    # Turn 1: sends design back
    assert user.reply(approval_msg) == "Please keep it small, no enterprise dashboard."
    # Verify design call used DESIGN_SYSTEM / DESIGN_SCHEMA without raw paths
    assert ask.calls[1][0] == DESIGN_SYSTEM
    assert ask.calls[1][2] == DESIGN_SCHEMA
    assert "docs/superpowers" not in ask.calls[1][1]
    # Verify writer saw the approval quote in <message> and the design quote in <design>
    expected_design_seen = design_parts(
        reading_sheet, {"size": "We will build a huge enterprise dashboard."}
    )
    assert ask.calls[2][1] == writer_content(
        OPENING, approval_msg, ["Keep it small."], False, design_seen=expected_design_seen
    )

    # Turn 2: unchanged doc -> no design call, approves
    assert user.reply(approval_msg) == "Yes, looks good."
    # Turn 3: edited doc, same conflicting quote -> deduped, approves
    assert user.reply(approval_msg) == "Yes, go ahead."
    # Turn 4: edited doc, new conflicting quote -> objects again
    assert user.reply(approval_msg) == "Still too big, no microservices."

    lines = read_user_log(tmp_path)
    assert [line["kind"] for line in lines] == ["lines", "yes", "yes", "lines"]
    assert lines[0]["corrected"] == ["size"]
    assert lines[0]["design"] == {
        "wording": DESIGN_WORDING,
        "files": ["docs/superpowers/specs/plan.md"],
        "answer": json.loads(design_hit_1),
        "against": {"size": "We will build a huge enterprise dashboard."},
        "again": {},
        "truncated": False,
    }
    assert [c["step"] for c in lines[0]["calls"]] == ["reader", "design", "writer"]
    assert lines[1]["design"] is None
    assert lines[2]["design"]["against"] == {}
    assert lines[2]["design"]["again"] == {"size": "We will build a huge enterprise dashboard."}
    assert lines[3]["design"]["against"] == {"size": "Deploy 12 microservices across 3 regions."}


def test_sheet_user_skips_design_read_when_not_enabled_or_not_asking_approval_and_fails_cleanly(
    tmp_path,
):
    def never_read_designs() -> dict[str, str]:
        raise AssertionError("should not read designs")

    # reads_designs = False -> never reads designs even on approval and leaves user.jsonl unchanged
    ask = scripted_ask(answer_json(approval="Approve?"), "Yes.")
    user = SheetUser(SHEET, OPENING, ask, PRICE, tmp_path / USER_LOG, designs=never_read_designs)
    assert user.reply("Approve?") == "Yes."
    assert "design" not in read_user_log(tmp_path)[0]

    # reads_designs = True but message only asks a question -> does not read designs
    reading_sheet = dataclasses.replace(SHEET, reads_designs=True)
    ask2 = scripted_ask(answer_json(asked=[("why", "Who is this for?")]), "For me.")
    user2 = SheetUser(
        reading_sheet, OPENING, ask2, PRICE, tmp_path / "u2.jsonl",
        designs=lambda: {"docs/superpowers/specs/a.md": "Huge."},
    )
    assert user2.reply("Who is this for?") == "For me."
    assert len(ask2.calls) == 2

    # Invalid design JSON raises UserFailed cleanly without logging a partial line
    snaps = [{}, {"docs/superpowers/specs/a.md": "Huge."}]
    user3 = SheetUser(
        reading_sheet, OPENING, scripted_ask(answer_json(approval="Approve?"), "bad json"),
        PRICE, tmp_path / "u3.jsonl",
        designs=lambda: snaps.pop(0) if len(snaps) > 1 else snaps[0],
    )
    with pytest.raises(UserFailed, match="not the design's JSON"):
        user3.reply("Approve?")
    assert (tmp_path / "u3.jsonl").read_text() == ""

import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from testbench import conversation
from testbench.conversation import USER_LINE, Scripted, Step, Talk, UserFailed, hold_conversation

# A toy CLI speaking a dialect of one JSON object a line. It prints {"heard": <line>} for each
# line it reads and ends a turn ({"turn": "end"}) after each line of words, after first doing
# what its options say on hearing the opening. It exits 0 when its input closes.
TOY_SCRIPT = """
import json, os, sys, time

options = json.loads(sys.argv[1])

def say(line):
    print(line, flush=True)

def hear():
    line = sys.stdin.readline()
    if not line:
        if options["linger"]:
            time.sleep(60)
        sys.exit(0)
    say(json.dumps({"heard": json.loads(line)}))
    return json.loads(line)

if options["exit_at_once"] is not None:
    sys.exit(options["exit_at_once"])
if options["silent"]:
    sys.stdin.read()
    sys.exit(0)
if options["exit_after_one_line"] is not None:
    sys.stdin.readline()
    sys.exit(options["exit_after_one_line"])
opening = True
while True:
    words = "words" in hear()
    if opening:
        opening = False
        if options["close_output"]:
            sys.stdout.flush()
            os.close(1)
            time.sleep(60)
        if options["fail"]:
            say(json.dumps({"failed": options["fail"]}))
            sys.stdin.read()
            sys.exit(1)
        if options["garbage"]:
            say("not json")
            say('{"cut": ')
        if options["needs"] is not None:
            say(json.dumps({"needs": options["needs"]}))
            hear()
        if options["ask_first"]:
            say(json.dumps({"ask": True}))
            hear()
        if options["chatter"]:
            time.sleep(0.3)
            for number in range(options["chatter"]):
                say(json.dumps({"chatter": number}))
            sys.stdin.read()
            sys.exit(0)
    if words:
        say(json.dumps({"turn": "end"}))
"""

Toy = Callable[..., "subprocess.Popen[str]"]


@pytest.fixture
def toy(tmp_path: Path) -> Iterator[Toy]:
    """Start toy CLIs; each is ended, reaped and has its pipes closed at the end of the test."""
    script = tmp_path / "toy.py"
    script.write_text(TOY_SCRIPT)
    started: list[subprocess.Popen[str]] = []

    def start(*, ask_first: bool = False, silent: bool = False, garbage: bool = False,
              needs: object = None, fail: str = "", exit_after_one_line: int | None = None,
              exit_at_once: int | None = None, chatter: int = 0, linger: bool = False,
              close_output: bool = False) -> subprocess.Popen[str]:
        options = {"ask_first": ask_first, "silent": silent, "garbage": garbage, "needs": needs,
                   "fail": fail, "exit_after_one_line": exit_after_one_line,
                   "exit_at_once": exit_at_once, "chatter": chatter, "linger": linger,
                   "close_output": close_output}
        process = subprocess.Popen(
            [sys.executable, str(script), json.dumps(options)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        started.append(process)
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout):
            try:
                if pipe is not None:
                    pipe.close()
            except BrokenPipeError:
                pass


class ToyChannel:
    """A `Channel` for the toy CLI's dialect."""

    def argv(self) -> list[str]:
        return ["toy"]

    def open(self, opening: str) -> list[dict[str, Any]]:
        return [{"words": opening}]

    def receive(self, line: dict[str, Any]) -> Step:
        if line.get("turn") == "end":
            return Step(asks=True, turn_ended=True)
        if line.get("ask"):
            return Step(asks=True)
        if "failed" in line:
            return Step(failed=line["failed"])
        if "needs" in line:
            return Step(send=({"given": line["needs"]},))
        return Step()

    def reply(self, text: str) -> list[dict[str, Any]]:
        return [{"words": text}]

    def decline(self) -> list[dict[str, Any]]:
        return [{"declined": True}]


def saved(path: Path) -> list[Any]:
    """Each line of a saved stream, parsed, or its raw text when it is not JSON."""
    lines: list[Any] = []
    for line in path.read_text().splitlines():
        try:
            lines.append(json.loads(line))
        except json.JSONDecodeError:
            lines.append(line)
    return lines


def is_user(line: Any) -> bool:
    return isinstance(line, dict) and line.get("type") == USER_LINE


def heard(path: Path) -> list[Any]:
    return [line["heard"] for line in saved(path) if isinstance(line, dict) and "heard" in line]


def test_a_conversation_runs_to_the_end_of_the_script(tmp_path, toy):
    talk = hold_conversation(toy(), ToyChannel(), "hello", Scripted(["one", "two"]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    assert talk == Talk("user_done", 3, 0)
    lines = saved(tmp_path / "out")
    assert [line["text"] for line in lines if is_user(line)] == ["hello", "one", "two"]
    assert heard(tmp_path / "out") == [
        {"words": "hello"}, {"words": "one"}, {"words": "two"}, {"declined": True}]
    for words in ["hello", "one", "two"]:
        said = lines.index({"type": USER_LINE, "text": words})
        assert said < lines.index({"heard": {"words": words}})


def test_user_lines_are_written_in_the_saved_shape(tmp_path, toy):
    hold_conversation(toy(), ToyChannel(), "hello", Scripted([]), time_limit_seconds=20,
                      stdout_path=tmp_path / "out")
    first = (tmp_path / "out").read_text().splitlines(keepends=True)[0]
    assert first == json.dumps({"type": "testbench.user", "text": "hello"}) + "\n"


def test_every_line_is_saved_even_when_it_is_not_json(tmp_path, toy):
    talk = hold_conversation(toy(garbage=True), ToyChannel(), "hello", Scripted([]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    text = (tmp_path / "out").read_text()
    assert "not json\n" in text and '{"cut": \n' in text and talk.ended == "user_done"


def test_what_a_step_sends_is_written_back(tmp_path, toy):
    talk = hold_conversation(toy(needs=7), ToyChannel(), "hello", Scripted([]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    assert talk == Talk("user_done", 1, 0)
    assert {"given": 7} in heard(tmp_path / "out")
    lines = saved(tmp_path / "out")
    assert lines.index({"needs": 7}) < lines.index({"heard": {"given": 7}})


def test_a_question_asked_mid_turn_is_answered_mid_turn(tmp_path, toy):
    talk = hold_conversation(toy(ask_first=True), ToyChannel(), "hello", Scripted(["one"]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    assert talk == Talk("user_done", 2, 0)
    assert heard(tmp_path / "out") == [
        {"words": "hello"}, {"words": "one"}, {"declined": True}]


def test_a_question_with_no_reply_left_is_declined_and_the_session_goes_on(tmp_path, toy):
    talk = hold_conversation(toy(ask_first=True), ToyChannel(), "hello", Scripted([]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    assert talk == Talk("user_done", 1, 0)
    assert heard(tmp_path / "out") == [
        {"words": "hello"}, {"declined": True}, {"declined": True}]


def test_the_time_limit_ends_a_silent_session(tmp_path, toy):
    started = time.monotonic()
    talk = hold_conversation(toy(silent=True), ToyChannel(), "hello", Scripted(["one"]),
                             time_limit_seconds=1, stdout_path=tmp_path / "out")
    assert talk == Talk("time_limit", 1, None) and time.monotonic() - started < 5


def test_the_process_ending_early_is_reported(tmp_path, toy):
    talk = hold_conversation(toy(exit_after_one_line=3), ToyChannel(), "hello",
                             Scripted(["one"]), time_limit_seconds=20,
                             stdout_path=tmp_path / "out")
    assert talk == Talk("harness_exit", 1, 3,
                        "the session process ended before the conversation did (exit code 3)")


def test_writing_to_a_process_that_has_gone_never_raises(tmp_path, toy):
    process = toy(exit_at_once=3)
    process.wait()
    talk = hold_conversation(process, ToyChannel(), "hello", Scripted(["one"]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    assert talk == Talk("harness_exit", 1, 3,
                        "the session process ended before the conversation did (exit code 3)")


def test_a_failed_turn_ends_the_conversation_with_the_channels_words(tmp_path, toy):
    talk = hold_conversation(toy(fail="the provider said no"), ToyChannel(), "hello",
                             Scripted(["one"]), time_limit_seconds=20,
                             stdout_path=tmp_path / "out")
    assert talk == Talk("harness_exit", 1, 1, "the provider said no")


def test_changed_files_stop_a_silent_session(tmp_path, toy):
    answers = iter([False, True])
    talk = hold_conversation(toy(silent=True), ToyChannel(), "hello", Scripted(["one"]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out",
                             files_changed=lambda: next(answers), poll_seconds=0.2)
    assert talk == Talk("stopping_point", 1, None)


def test_files_are_checked_at_a_turns_end_before_any_reply(tmp_path, toy):
    talk = hold_conversation(toy(), ToyChannel(), "hello", Scripted(["one"]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out",
                             files_changed=lambda: True, poll_seconds=60)
    assert talk == Talk("stopping_point", 1, None)
    assert [line["text"] for line in saved(tmp_path / "out") if is_user(line)] == ["hello"]


def test_files_are_checked_before_a_reply_said_mid_turn(tmp_path, toy):
    talk = hold_conversation(toy(ask_first=True), ToyChannel(), "hello", Scripted(["one"]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out",
                             files_changed=lambda: True, poll_seconds=60)
    assert talk == Talk("stopping_point", 1, None)
    assert [line["text"] for line in saved(tmp_path / "out") if is_user(line)] == ["hello"]


def slow_check(seconds: float, answer: bool) -> Callable[[], bool]:
    """A file check that takes this long and gives this answer."""
    def check() -> bool:
        time.sleep(seconds)
        return answer
    return check


@pytest.mark.parametrize(("changed", "time_limit", "ended"), [
    (True, 20, "stopping_point"), (False, 1, "time_limit")])
def test_lines_written_before_a_stop_are_all_saved(tmp_path, toy, changed, time_limit, ended):
    # The toy writes its lines 0.3 seconds in, while the first check, at 0.1, still runs.
    talk = hold_conversation(toy(chatter=50), ToyChannel(), "hello", Scripted(["one"]),
                             time_limit_seconds=time_limit, stdout_path=tmp_path / "out",
                             files_changed=slow_check(1.0, changed), poll_seconds=0.1)
    assert talk.ended == ended
    chatter = [line["chatter"] for line in saved(tmp_path / "out")
               if isinstance(line, dict) and "chatter" in line]
    assert chatter == list(range(50))


def test_a_file_check_does_not_carry_the_session_past_its_time_limit(tmp_path, toy):
    # The check starts at 1 second and ends at 2.5; with the clock read before it, the wait
    # after it would run to 3.5.
    started = time.monotonic()
    talk = hold_conversation(toy(silent=True), ToyChannel(), "hello", Scripted(["one"]),
                             time_limit_seconds=2, stdout_path=tmp_path / "out",
                             files_changed=slow_check(1.5, False), poll_seconds=1.0)
    assert talk == Talk("time_limit", 1, None)
    assert time.monotonic() - started < 3.2


def test_a_session_that_ignores_its_input_closing_has_no_exit_code(tmp_path, toy, monkeypatch):
    monkeypatch.setattr(conversation, "CLOSING_SECONDS", 0.5)
    talk = hold_conversation(toy(linger=True), ToyChannel(), "hello", Scripted([]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    assert talk == Talk("user_done", 1, None)


def test_a_session_whose_output_ends_while_it_runs_says_so_in_words(tmp_path, toy, monkeypatch):
    monkeypatch.setattr(conversation, "REAP_SECONDS", 0.5)
    talk = hold_conversation(toy(close_output=True), ToyChannel(), "hello", Scripted(["one"]),
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    assert talk == Talk("harness_exit", 1, None,
                        "the session process's output ended before the conversation did, and it "
                        "had not exited 5 seconds later")


class Listener:
    """A user who records what it is told and answers from a list, waiting a while first; given
    a failure, it raises that instead of answering."""

    def __init__(self, answers: list[str | None], *, seconds: float = 0.0,
                 failure: Exception | None = None) -> None:
        self.answers = answers
        self.seconds = seconds
        self.failure = failure
        self.told: list[str] = []

    def reply(self, said: str) -> str | None:
        self.told.append(said)
        if self.failure is not None:
            raise self.failure
        time.sleep(self.seconds)
        return self.answers.pop(0)


def test_the_user_is_told_what_the_agent_said(tmp_path, toy):
    user = Listener(["a", None])
    said = iter(["first", "second"])
    talk = hold_conversation(toy(), ToyChannel(), "hello", user, time_limit_seconds=20,
                             stdout_path=tmp_path / "out", heard=lambda: next(said))
    assert user.told == ["first", "second"] and talk.ended == "user_done"


def test_with_nothing_to_hear_from_the_user_is_told_nothing(tmp_path, toy):
    user = Listener([None])
    talk = hold_conversation(toy(), ToyChannel(), "hello", user, time_limit_seconds=20,
                             stdout_path=tmp_path / "out")
    assert user.told == [""] and talk.ended == "user_done"


def test_a_user_who_cannot_reply_ends_the_conversation(tmp_path, toy):
    why = "the stand-in user could not reply: the provider answered 529"
    user = Listener([], failure=UserFailed(why))
    talk = hold_conversation(toy(), ToyChannel(), "hello", user, time_limit_seconds=20,
                             stdout_path=tmp_path / "out")
    assert (talk.ended, talk.exit_code, talk.detail) == ("broke", None, why)
    assert talk.turns == 1
    assert saved(tmp_path / "out") == [
        {"type": USER_LINE, "text": "hello"}, {"heard": {"words": "hello"}}, {"turn": "end"}]


def test_only_the_users_time_at_a_turns_end_is_counted(tmp_path, toy):
    user = Listener(["a", None], seconds=0.3)
    talk = hold_conversation(toy(ask_first=True), ToyChannel(), "hello", user,
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    assert talk.ended == "user_done" and user.told == ["", ""]
    assert 0.3 <= talk.user_seconds < 0.6


class IdleAskChannel(ToyChannel):
    """The toy's dialect, with an agent that does nothing while its mid-turn question waits."""

    def receive(self, line: dict[str, Any]) -> Step:
        return Step(asks=True, idle=True) if line.get("ask") else super().receive(line)


def test_the_users_time_at_a_question_that_keeps_the_agent_idle_is_counted(tmp_path, toy):
    user = Listener(["a", None], seconds=0.3)
    talk = hold_conversation(toy(ask_first=True), IdleAskChannel(), "hello", user,
                             time_limit_seconds=20, stdout_path=tmp_path / "out")
    assert talk.ended == "user_done" and user.told == ["", ""]
    assert 0.6 <= talk.user_seconds < 0.9


def test_a_scripted_user_says_its_replies_in_order():
    user = Scripted(["one", "two"])
    assert [user.reply("x"), user.reply(""), user.reply("y")] == ["one", "two", None]

"""Holding a conversation with a long-lived session process that speaks JSON, a line at a time.

A `Channel` knows one CLI's dialect: what its lines mean and what to write back. The loop here
knows none; it saves every line the process writes, asks a `User` for words when the agent
waits for them, and decides when the conversation is over.
"""

import json
import queue
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Protocol

from testbench.record import Ended

USER_LINE = "testbench.user"
# How long a process whose output has ended is given to exit, so its exit code is known.
REAP_SECONDS = 5.0
# How long a process whose input was closed at the conversation's end is given to exit.
CLOSING_SECONDS = 30.0
PROCESS_ENDED_DETAIL = "the session process ended before the conversation did (exit code {})"
OUTPUT_ENDED_DETAIL = (
    "the session process's output ended before the conversation did, and it had not exited "
    f"{REAP_SECONDS:g} seconds later"
)


@dataclass(frozen=True)
class Step:
    """What one line from the CLI means.

    `send` is written back at once. `asks`: the agent now waits for the user's words.
    `turn_ended`: the CLI's turn is over (it then also asks). `idle`: the agent does nothing
    until the user's words come, as at a turn's end. `failed`: why the conversation cannot go
    on, in plain words.
    """

    send: tuple[dict[str, Any], ...] = ()
    asks: bool = False
    turn_ended: bool = False
    idle: bool = False
    failed: str = ""

    @property
    def idle_pause(self) -> bool:
        return self.asks and (self.turn_ended or self.idle)


class Channel(Protocol):
    def argv(self) -> list[str]:
        """The session command."""
        ...

    def open(self, opening: str) -> list[dict[str, Any]]:
        """The first lines to write, saying the opening words."""
        ...

    def receive(self, line: dict[str, Any]) -> Step:
        ...

    def reply(self, text: str) -> list[dict[str, Any]]:
        """The lines that say the user's words to whatever is waiting."""
        ...

    def decline(self) -> list[dict[str, Any]]:
        """The lines that tell whatever is waiting that the user has nothing to say; empty when
        nothing needs telling."""
        ...


class UserFailed(Exception):
    """The user could not reply; the message says why in plain words."""


class User(Protocol):
    def reply(self, said: str) -> str | None:
        """The user's words in answer to what the agent said since the user last spoke; None
        when the user has nothing to say."""
        ...


class Scripted:
    """A user who says fixed replies in order, whatever the agent said."""

    def __init__(self, replies: Sequence[str]) -> None:
        self.unsaid = list(replies)

    def reply(self, said: str) -> str | None:
        return self.unsaid.pop(0) if self.unsaid else None


@dataclass(frozen=True)
class Talk:
    """How a conversation ended. `turns` counts the user's messages, the opening included.
    `user_seconds` is the time the agent spent idle waiting on the user, at the ends of its
    turns or at a question that keeps it idle; it is not part of how the conversation ended, so
    it is left out of comparisons."""

    ended: Ended
    turns: int
    exit_code: int | None
    detail: str = ""
    user_seconds: float = field(default=0.0, compare=False)


class _Session:
    """The process's two ends as the loop uses them: every line it reads is saved first, and a
    write to a process that has gone is dropped, since its output ending will follow."""

    def __init__(self, process: subprocess.Popen[str], saved: IO[str]) -> None:
        assert process.stdin is not None and process.stdout is not None
        self.process = process
        self.stdin = process.stdin
        self.saved = saved
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.buffered: deque[str | None] = deque()
        self.read_lock = threading.Lock()
        self.listener: Callable[[str], None] | None = None
        self.listener_error: Exception | None = None
        threading.Thread(target=self._read, args=(process.stdout,), daemon=True).start()

    def _read(self, stream: IO[str]) -> None:
        try:
            for line in stream:
                with self.read_lock:
                    self.lines.put(line)
                    if self.listener is not None:
                        try:
                            self.listener(line)
                        except Exception as error:
                            self.listener_error = error
                            self.listener = None
        except (OSError, ValueError):
            pass
        finally:
            self.lines.put(None)

    def watch(self, listener: Callable[[str], None] | None) -> None:
        """Observe native output during an overlapping async callback while holding `read_lock`."""
        with self.read_lock:
            self.listener = listener
            if self.listener_error is not None:
                error = self.listener_error
                self.listener_error = None
                raise error
            if listener is None:
                return
            try:
                while True:
                    self.buffered.append(self.lines.get_nowait())
            except queue.Empty:
                pass
            for line in self.buffered:
                if line is not None:
                    listener(line)

    def save(self, line: str) -> None:
        self.saved.write(line)
        self.saved.flush()

    def write(self, lines: Iterable[dict[str, Any]]) -> None:
        try:
            for line in lines:
                self.stdin.write(json.dumps(line) + "\n")
            self.stdin.flush()
        except (OSError, ValueError):
            pass

    def say(self, words: str, lines: Iterable[dict[str, Any]]) -> None:
        """Save the user's line for these words, then write the lines that say them."""
        self.save(json.dumps({"type": USER_LINE, "text": words}) + "\n")
        self.write(lines)

    def next_line(self, timeout: float) -> str | None:
        """The next line, saved; `None` when the output has ended. Raises `queue.Empty` when no
        line comes within `timeout` seconds."""
        line = (
            self.buffered.popleft()
            if self.buffered
            else self.lines.get(timeout=max(timeout, 0.0))
        )
        if line is not None:
            self.save(line)
        return line

    def save_read(self) -> None:
        """Save every line already read from the process, without waiting for more."""
        while self.buffered:
            pending = self.buffered.popleft()
            if pending is not None:
                self.save(pending)
        try:
            while (line := self.lines.get_nowait()) is not None:
                self.save(line)
        except queue.Empty:
            pass

    def exit_code(self, seconds: float) -> int | None:
        try:
            return self.process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            return None

    def close(self) -> int | None:
        """Close the process's input and wait for it to end, still saving what it writes; its
        exit code, or `None` if it has not ended."""
        try:
            self.stdin.close()
        except (OSError, ValueError):
            pass
        deadline = time.monotonic() + CLOSING_SECONDS
        try:
            while self.next_line(deadline - time.monotonic()) is not None:
                pass
        except queue.Empty:
            return self.exit_code(0)
        return self.exit_code(max(deadline - time.monotonic(), 0.0))


def _as_object(line: str) -> dict[str, Any] | None:
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class _OverlappingPause:
    """Fires `on_idle_pause` once if an idle turn-end arrives while an async user reply runs."""

    def __init__(
        self,
        on_idle_pause: Callable[[int], None],
        turn: int,
        idle_end: Callable[[dict[str, Any]], bool],
    ) -> None:
        self.on_idle_pause = on_idle_pause
        self.turn = turn
        self.idle_end = idle_end
        self.line: str | None = None
        self.capture_seconds = 0.0

    def __call__(self, line: str) -> None:
        if self.line is None and (msg := _as_object(line)) is not None and self.idle_end(msg):
            self.line = line
            t0 = time.monotonic()
            self.on_idle_pause(self.turn)
            self.capture_seconds += time.monotonic() - t0


def hold_conversation(
    process: subprocess.Popen[str],
    channel: Channel,
    opening: str,
    user: User,
    *,
    time_limit_seconds: float,
    stdout_path: Path,
    heard: Callable[[], str] | None = None,
    files_changed: Callable[[], bool] | None = None,
    poll_seconds: float = 5.0,
    on_idle_pause: Callable[[int], None] | None = None,
) -> Talk:
    """Talk with a session process, firing `on_idle_pause(turn)` when idle (excluding capture
    duration from the conversation deadline and agent time)."""
    started = time.monotonic()
    deadline = started + time_limit_seconds
    next_check = started + poll_seconds
    user_seconds = 0.0
    already_sampled: str | None = None
    with open(stdout_path, "a", encoding="utf-8") as saved:
        session = _Session(process, saved)
        session.say(opening, channel.open(opening))
        turns = 1
        while True:
            now = time.monotonic()
            if now >= deadline:
                session.save_read()
                return Talk("time_limit", turns, None, user_seconds=user_seconds)
            if files_changed is not None and now >= next_check:
                if files_changed():
                    session.save_read()
                    return Talk("stopping_point", turns, None, user_seconds=user_seconds)
                now = time.monotonic()
                next_check = now + poll_seconds
            wait = deadline - now
            if files_changed is not None:
                wait = min(wait, next_check - now)
            try:
                line = session.next_line(wait)
            except queue.Empty:
                continue
            if line is None:
                code = session.exit_code(REAP_SECONDS)
                detail = OUTPUT_ENDED_DETAIL if code is None else PROCESS_ENDED_DETAIL.format(code)
                return Talk("harness_exit", turns, code, detail, user_seconds)
            message = _as_object(line)
            if message is None:
                continue
            step = channel.receive(message)
            session.write(step.send)
            if step.failed:
                return Talk("harness_exit", turns, session.close(), step.failed, user_seconds)
            if step.asks and files_changed is not None:
                if files_changed():
                    session.save_read()
                    return Talk("stopping_point", turns, None, user_seconds=user_seconds)
                next_check = time.monotonic() + poll_seconds
            if not step.asks:
                continue
            if on_idle_pause is not None and step.idle_pause:
                if line is not already_sampled:
                    t0 = time.monotonic()
                    on_idle_pause(turns)
                    paused = time.monotonic() - t0
                    deadline += paused
                    user_seconds += paused
                    next_check += paused
                already_sampled = None
            overlap: _OverlappingPause | None = None
            idle_end = getattr(channel, "idle_end_during_reply", None)
            if on_idle_pause is not None and not step.idle_pause and callable(idle_end):
                overlap = _OverlappingPause(on_idle_pause, turns, idle_end)
                session.watch(overlap)
            asked = time.monotonic()
            words: str | None = None
            failure: str | None = None
            try:
                words = user.reply(heard() if heard is not None else "")
            except UserFailed as error:
                failure = str(error)
            finally:
                if overlap is not None:
                    session.watch(None)
            if overlap is not None and overlap.line is not None:
                already_sampled = overlap.line
                deadline += overlap.capture_seconds
                user_seconds += overlap.capture_seconds
                next_check += overlap.capture_seconds
            if step.idle_pause:
                user_seconds += time.monotonic() - asked
            if failure is not None:
                session.save_read()
                return Talk("broke", turns, None, failure, user_seconds)
            if words is not None:
                session.say(words, channel.reply(words))
                turns += 1
                continue
            session.write(channel.decline())
            if step.turn_ended:
                return Talk("user_done", turns, session.close(), user_seconds=user_seconds)

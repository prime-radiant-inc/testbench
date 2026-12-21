"""The interface every coding-agent harness implements, and the registry of harnesses.

A harness knows how to start one CLI in its container, point it at the meter, give it an
arm's Superpowers (or none), check that the arm took, and read the CLI's own usage files and
what the agent did and said.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from testbench.batch import Arm, Pair
from testbench.conversation import Channel
from testbench.usage import TokenCounts


@dataclass(frozen=True)
class NativeUsage:
    """Usage as the harness itself reports it, to compare against the meter."""

    tokens: TokenCounts
    spend_usd: float | None


@dataclass(frozen=True)
class Event:
    """One thing the agent did or said in a session, or one thing the user said to it.

    `kind` is "tool", "message" or "user". For a tool, `name` is the tool's name, `text` is one
    line saying what it was asked to do, and `sub` is true when a sub-agent made the call. For
    a message, `name` is "" and `text` is the message with the whitespace around it removed.
    For the user, `name` is "" and `text` is what the user said, as it was said.
    """

    kind: str
    name: str
    text: str
    sub: bool = False
    ok: bool = True


class SetupFailed(Exception):
    """The arm could not be installed, or the check found it was not what was asked for."""


class Harness(Protocol):
    name: str
    provider: str
    upstream: str
    marks_subagents: bool

    def image(self, pair: Pair) -> str: ...

    def env(self, pair: Pair) -> dict[str, str]: ...

    def install_arm(self, container: str, arm: Arm) -> None: ...

    def check_arm(self, container: str, arm: Arm) -> None: ...

    def start_argv(self, pair: Pair, arm: Arm, opening: str) -> list[str]: ...

    def channel(self, pair: Pair, arm: Arm, run_folder: Path | None = None) -> Channel: ...

    def native_usage(self, run_folder: Path) -> NativeUsage | None: ...

    def transcript_markdown(self, run_folder: Path) -> str: ...

    def events(self, run_folder: Path) -> list[Event]: ...


def get_harness(name: str) -> Harness:
    from testbench.harness.agy import AgyHarness
    from testbench.harness.claude_code import ClaudeCodeHarness
    from testbench.harness.codex import CodexHarness
    from testbench.harness.kimi import KimiHarness
    from testbench.harness.pi import PiHarness
    from testbench.harness.stub import StubHarness

    harnesses: dict[str, type[Harness]] = {
        "agy": AgyHarness,
        "claude-code": ClaudeCodeHarness,
        "codex": CodexHarness,
        "kimi": KimiHarness,
        "pi": PiHarness,
        "stub": StubHarness,
    }
    if name not in harnesses:
        raise ValueError(f"unknown harness {name!r}; known: {', '.join(sorted(harnesses))}")
    return harnesses[name]()

"""What the CLI harnesses share: the agent container's layout, running a setup step in it,
reading the JSON-lines files a CLI leaves in the run folder, and the words a channel uses.
"""

import fnmatch
import json
import os
import stat
import subprocess
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

from testbench.conversation import USER_LINE
from testbench.docker import exec_in
from testbench.harness import Event, SetupFailed
from testbench.meter_proxy import DEFAULT_PORT

RUN_FOLDER = "/run"
NATIVE_FOLDER = f"{RUN_FOLDER}/native"
WORKSPACE = "/work"
SUPERPOWERS_EXPORT = "/opt/superpowers"
METER_URL = f"http://127.0.0.1:{DEFAULT_PORT}"
SETUP_COMMAND_TIMEOUT_S = 120
HARNESS_STDOUT = "harness.stdout"
# How a transcript shows the user's words, before them in the same paragraph.
USER_IN_TRANSCRIPT = "**User:** "
# What a channel says to a request from the CLI that it does not serve.
UNANSWERED_REQUEST = "testbench does not answer this request"


def setup_step(container: str, script: str, step: str, workdir: str | None = None) -> str:
    """Run one setup script in the agent container; return its output or raise SetupFailed.

    The script runs in `workdir`, or the image's own working directory when none is given.
    The error names the step.
    """
    try:
        code, output = exec_in(
            container, ["sh", "-c", script], workdir=workdir, timeout=SETUP_COMMAND_TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        raise SetupFailed(f"{step} passed its {SETUP_COMMAND_TIMEOUT_S}-second limit") from None
    if code != 0:
        raise SetupFailed(f"{step} failed with exit code {code}")
    return output


def safe_native_files(root: Path, pattern: str = "*.jsonl") -> list[Path]:
    """Return sorted regular files under `root` matching `pattern`, never following symlinks or FIFOs."""
    if root.is_symlink() or not root.is_dir():
        return []
    found: list[Path] = []
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False) and fnmatch.fnmatch(
                        entry.name, pattern
                    ):
                        found.append(Path(entry.path))
        except OSError:
            continue
    return sorted(found)


def json_lines(path: Path) -> Iterator[dict[str, Any]]:
    """The JSON objects in a JSON-lines file, skipping non-regular files, symlinks, and partial JSON."""
    st = path.lstat()  # let missing files raise FileNotFoundError as callers expect
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
            fd = -1
            for line in f:
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    yield value
    finally:
        if fd >= 0:
            os.close(fd)


def reason(text: object) -> str:
    """A CLI's reason for a failure, or `no reason given` when it gave no text."""
    return text if isinstance(text, str) and text else "no reason given"


def user_words(line: dict[str, Any]) -> str | None:
    """What the user said, when the line is a user line whose text is a string; else None."""
    text = line.get("text")
    return text if line.get("type") == USER_LINE and isinstance(text, str) else None


def transcript(paragraphs: Iterable[str]) -> str:
    """A Markdown transcript of these paragraphs, in order."""
    return "# Transcript\n\n" + "".join(f"{paragraph}\n\n" for paragraph in paragraphs)


def events_transcript(events: Sequence[Event]) -> str:
    """Render chronological user turns and main-agent messages as a Markdown transcript."""
    paragraphs: list[str] = []
    for event in events:
        if event.kind == "user":
            paragraphs.append(f"{USER_IN_TRANSCRIPT}{event.text}")
        elif event.kind == "message" and not event.sub:
            paragraphs.append(event.text)
    return transcript(paragraphs)

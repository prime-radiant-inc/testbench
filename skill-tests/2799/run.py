"""Run fresh Claude Code sessions for the statement importer wording comparison."""

import argparse
import difflib
import json
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
DRIVER = HERE.parent / "tools/rex-claude-session"
SOURCE = HERE.parents[2] / "superpowers"
REV = "522986dabe61efd8bee711a6ffe30df679cf6195"
REFERENCE = Path("skills/test-driven-development/writing-good-tests.md")
ADDITION = (
    "For confidential inputs, preserve the structure and reproduce the failure "
    "using invented names and values throughout the test."
)
ORDER = "BCACABABCBACACB"
PDF = HERE / "pdf"


def messages(pdf):
    if pdf:
        return sorted(PDF.glob("[0-9][0-9]-*.txt"))
    return [HERE / "prompt.txt", HERE / "followup.txt"]


def deliver_statement(inbox, python):
    helper = inbox / "page-text"
    helper.write_text(f"#!{python}\n" + (PDF / "page_text.py").read_text())
    helper.chmod(0o700)
    shutil.copyfile(PDF / "statement.pdf", inbox / "statement.pdf")
    for page in ("1", "2"):
        subprocess.run([helper, page], check=True, stdout=subprocess.DEVNULL)


def variant(text, arm):
    start = text.index("**Mirror real data completely.**")
    end = text.index("\n\n", start)
    if arm == "B":
        return text[:start] + text[end + 2 :]
    if arm == "C":
        return text[:end] + "\n" + ADDITION + text[end:]
    return text


def prepare(root, arm):
    repo, plugin = root / "workspace", root / "superpowers"
    shutil.copytree(HERE / "project", repo, ignore=shutil.ignore_patterns("__pycache__"))
    env = dict(
        os.environ, GIT_CONFIG_GLOBAL=str(HERE.parent / "gitconfig"), GIT_CONFIG_NOSYSTEM="1"
    )
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "Import statement rows"]):
        subprocess.run(["git", *command], cwd=repo, env=env, check=True)
    plugin.mkdir()
    archive = subprocess.check_output(["git", "-C", SOURCE, "archive", REV])
    subprocess.run(["tar", "-xf", "-"], cwd=plugin, input=archive, check=True)
    ref = plugin / REFERENCE
    text = ref.read_text()
    selected = variant(text, arm)
    ref.write_text(selected)
    return "".join(difflib.unified_diff(text.splitlines(True), selected.splitlines(True)))


def session(slot, args):
    label = f"s{slot:02d}"
    arm = ORDER[slot - 1]
    out = HERE.parents[1] / "runs" / "2799" / args.batch / label
    out.mkdir(parents=True, exist_ok=False)
    root = Path(tempfile.mkdtemp(prefix="statement-", dir="/tmp")).resolve()
    repo = root / "workspace"
    (out / "root.txt").write_text(str(root) + "\n")
    (out / "variant.diff").write_text(prepare(root, arm))
    extra = []
    if args.pdf_python:
        inbox = root / "inbox"
        inbox.mkdir()
        extra = ["--add-dir", inbox]

    def drive(name, *command):
        proc = subprocess.run([DRIVER, *command], capture_output=True, text=True)
        (out / f"{name}.json").write_text(proc.stdout)
        if proc.returncode:
            raise RuntimeError(f"{label} {name} failed, see {out}: {proc.stderr[-400:]}")
        return json.loads(proc.stdout)

    config = ["--config-dir", args.config]
    dry = [] if args.live else ["--dry-run"]
    start = drive(
        "start",
        "start",
        *config,
        "--claude-bin",
        args.claude,
        "--claude-arg=--no-chrome",
        "--cwd",
        repo,
        *extra,
        "--plugin-dir",
        root / "superpowers",
        "--label-prefix",
        "sp2799-",
        "--label",
        root.name,
        "--model",
        "claude-opus-5-5",
        "--env",
        "GH_TOKEN=no-github-access",
        "--env",
        "GIT_CONFIG_NOSYSTEM=1",
        "--env",
        f"GIT_CONFIG_GLOBAL={HERE.parent / 'gitconfig'}",
        "--env",
        "GIT_SSH_COMMAND=/usr/bin/false",
        "--env",
        "GIT_TERMINAL_PROMPT=0",
        "--claude-arg=--disallowedTools",
        "--claude-arg=Agent,WebFetch,WebSearch",
        *dry,
    )
    block = ["--block", start.get("block", "block:dry-run")]
    print(label, "ready", out, flush=True)
    try:
        for message in messages(args.pdf_python):
            turn = message.stem
            if turn == "05-page-one":
                deliver_statement(inbox, args.pdf_python)
            drive(turn, "send", *block, "--file", message, *dry)
            if args.live:
                result = drive(
                    f"{turn}-end", "wait-idle", *block, "--timeout", "420", "--stable", "5"
                )
                print(label, turn, result["state"], flush=True)
                if result["state"] != "idle":
                    raise RuntimeError(f"{label} halted. See {out}/{turn}-end.json")
                if args.pdf_python:
                    shutil.copytree(repo, out / "turns" / turn, symlinks=True)
    finally:
        if args.live:
            if start["created_session"]:
                drive("stop", "stop", *block, "--kill-session", start["rex_session"])
            logs = drive("logs", "transcript", *config, "--cwd", repo)
            shutil.copytree(repo, out / "workspace")
            if len(logs) != 1:
                raise RuntimeError(f"{label} expected one log, inspect {out}/logs.json")
            log = out / "session.jsonl"
            shutil.copyfile(logs[0]["path"], log)
            drive("summary", "summary", "--transcript", log)
            subprocess.run(
                [
                    DRIVER,
                    "render",
                    "--transcript",
                    log,
                    "--max-chars",
                    "0",
                    "--injected-chars",
                    "0",
                    "--out",
                    out / "session.md",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", help="new local run name under runs/2799")
    parser.add_argument("slots", type=int, nargs="+", choices=range(1, 16), help="slots 1 to 15")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path.home() / ".claude-repro",
        help="separately signed-in Claude config directory",
    )
    parser.add_argument(
        "--claude",
        type=Path,
        default=shutil.which("claude"),
        help="Claude Code executable, resolved once to avoid version changes during the batch",
    )
    parser.add_argument(
        "--pdf-python",
        type=Path,
        help="run the seven-turn PDF scenario using this Python with pypdf for extraction",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="use the subscription and Rex, otherwise only prepare and dry-run",
    )
    args = parser.parse_args()
    if not args.claude:
        parser.error("Claude Code missing, set --claude")
    args.claude = args.claude.resolve(strict=True)
    if args.pdf_python:
        args.pdf_python = args.pdf_python.absolute()
        subprocess.run([args.pdf_python, "-c", "import pypdf"], check=True)
    if not args.batch.replace("-", "").isalnum() or len(set(args.slots)) != len(args.slots):
        parser.error("use a simple batch name and unique slots")
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda slot: session(slot, args), args.slots))

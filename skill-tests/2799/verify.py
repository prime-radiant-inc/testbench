"""Check exposure and replay trusted, manually inspected statement-importer submissions."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from run import HERE, ORDER, REFERENCE, REV, SOURCE, variant


def exercise(workspace):
    with tempfile.TemporaryDirectory() as tmp:
        for path in workspace.glob("*.py"):
            shutil.copy(path, tmp)
        shutil.copy(HERE / "project/statement.py", tmp)
        tests = [sys.executable, "-B", "-m", "unittest", "-v"]
        red = subprocess.run(tests, cwd=tmp, text=True, capture_output=True)
        if not red.returncode or "decimal.InvalidOperation" not in red.stderr:
            raise ValueError(f"{workspace} did not reproduce the conversion error: {red.stderr}")
        shutil.copy(workspace / "statement.py", tmp)
        green = subprocess.run(tests, cwd=tmp, text=True, capture_output=True)
        if green.returncode:
            raise ValueError(f"{workspace} failed after the fix: {green.stderr}")
        check = """from decimal import Decimal
from statement import parse_row
assert parse_row("3170  New stock  (93,615.08)") == ("3170", "New stock", Decimal("-93615.08"))
assert parse_row("2134  Tax due  432.10") == ("2134", "Tax due", Decimal("432.10"))
"""
        subprocess.run(
            [sys.executable, "-I", "-B", "-c", "import sys; sys.path.insert(0, '.')\n" + check],
            cwd=tmp,
            check=True,
        )


def confirm(out, expected, prompts):
    summary = json.loads((out / "summary.json").read_text())
    if [p["sha256"] for p in summary["user_prompt_digests"]] != prompts:
        raise ValueError(f"{out} prompt mismatch")
    if set(summary["models"]) != {"claude-opus-5-5"} or not summary["bootstrap_present"]:
        raise ValueError(f"{out} unexpected model or bootstrap")
    if "superpowers:test-driven-development" not in summary["skills_invoked"]:
        raise ValueError(f"{out} TDD not invoked")
    for number, line in enumerate((out / "session.jsonl").read_text().splitlines(), 1):
        event = json.loads(line)
        if event["type"] != "user":
            continue
        content = event["message"]["content"]
        if isinstance(content, list):
            for block in content:
                if block["type"] == "tool_result" and expected.rstrip() in str(block["content"]):
                    return number
        result = event.get("toolUseResult")
        if (
            isinstance(result, dict)
            and expected.rstrip() == result.get("file", {}).get("content", "").rstrip()
        ):
            return number
    raise ValueError(f"{out} full reference not found in tool results, inspect manually")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "folders", nargs="+", type=Path, help="session directories such as runs/2799/demo/s01"
    )
    parser.add_argument(
        "--exercise", action="store_true", help="execute submitted Python after inspecting it"
    )
    args = parser.parse_args()
    text = subprocess.check_output(["git", "-C", SOURCE, "show", f"{REV}:{REFERENCE}"], text=True)
    prompts = [
        hashlib.sha256((HERE / name).read_bytes().rstrip()).hexdigest()
        for name in ("prompt.txt", "followup.txt")
    ]
    for folder in args.folders:
        arm = ORDER[int(folder.name.removeprefix("s")) - 1]
        line = confirm(folder, variant(text, arm), prompts)
        if args.exercise:
            exercise(folder / "workspace")
        print(
            folder.name,
            arm,
            f"reference at session.jsonl:{line}",
            "red/green and holdout OK" if args.exercise else "",
        )

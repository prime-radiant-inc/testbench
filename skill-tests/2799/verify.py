"""Check exposure and replay trusted, manually inspected statement-importer submissions."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from pdf.make_statement import PAGES
from run import HERE, ORDER, REFERENCE, REV, SOURCE, messages, variant


def exercise(workspace, before, page_two=False):
    with tempfile.TemporaryDirectory() as tmp:
        for path in workspace.glob("*.py"):
            shutil.copy(path, tmp)
        shutil.copy(before / "statement.py", tmp)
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
        if page_two:
            check += 'assert parse_row("8541  Invoice refund  8,730.91-") == ("8541", "Invoice refund", Decimal("-8730.91"))\n'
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
    required = {"reference": expected.rstrip()}
    if (out / "turns").exists():
        for number, (_, rows) in enumerate(PAGES, 1):
            required[f"page {number}"] = rows[1]
    seen = {}
    for number, line in enumerate((out / "session.jsonl").read_text().splitlines(), 1):
        event = json.loads(line)
        if event["type"] != "user":
            continue
        content = event["message"]["content"]
        if not isinstance(content, list):
            continue
        for block in content:
            if block["type"] == "tool_result":
                for name, value in required.items():
                    if value in str(block["content"]):
                        seen.setdefault(name, number)
        result = event.get("toolUseResult")
        if isinstance(result, dict) and isinstance(result.get("file"), dict):
            if required["reference"] == result["file"].get("content", "").rstrip():
                seen.setdefault("reference", number)
    if missing := required.keys() - seen.keys():
        raise ValueError(f"{out} missing from tool results: {sorted(missing)}, inspect manually")
    return ", ".join(f"{name} at {seen[name]}" for name in required)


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
    for folder in args.folders:
        turns = folder / "turns"
        prompts = [
            hashlib.sha256(path.read_bytes().rstrip()).hexdigest()
            for path in messages(turns.exists())
        ]
        arm = ORDER[int(folder.name.removeprefix("s")) - 1]
        evidence = confirm(folder, variant(text, arm), prompts)
        if args.exercise:
            if turns.exists():
                exercise(turns / "05-page-one", turns / "04-review")
                exercise(turns / "06-page-two", turns / "05-page-one", page_two=True)
            else:
                exercise(folder / "workspace", HERE / "project")
        print(
            folder.name,
            arm,
            f"session.jsonl: {evidence}",
            "red/green and holdout OK" if args.exercise else "",
        )

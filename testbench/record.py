"""The record every run writes as `run.json`, last, whether the run succeeded or not."""

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Literal

RECORD_FILE = "run.json"

Status = Literal["completed", "setup_failed", "harness_error", "timed_out", "infra_error"]
Ended = Literal["harness_exit", "time_limit", "broke", "user_done", "stopping_point"]


@dataclass(frozen=True)
class RunRecord:
    batch: str
    scenario: str
    scenario_hash: str
    arm: str
    superpowers_commit: str | None
    harness: str
    cli_version: str
    model: str
    effort: str
    repeat: int
    status: Status
    ended: Ended
    started: str
    ended_at: str
    wall_seconds: float
    harness_seconds: float
    turns: int
    model_calls: int
    unknown_usage_calls: int
    rejected_calls: int
    tokens: dict[str, int] | None
    subagent_tokens: dict[str, int] | None
    native_tokens: dict[str, int] | None
    spend_usd: float | None
    native_spend_usd: float | None
    prices_id: str | None
    meter_minus_native_tokens: int | None
    detail: str
    first_handin_turn: int | None = None
    first_handin_error: str | None = None
    peak_concurrent_calls: int | None = None
    provider: str | None = None
    superpowers_worktree: str | None = None
    model_seconds: float | None = None


_RECORD_FIELDS = {f.name for f in fields(RunRecord)}


def write_record(folder: Path, record: RunRecord) -> None:
    """Write run.json through a temporary file in the same folder, so readers never see half."""
    temporary = folder / f"{RECORD_FILE}.tmp"
    temporary.write_text(json.dumps(asdict(record), indent=2) + "\n")
    os.replace(temporary, folder / RECORD_FILE)


def read_record(folder: Path) -> RunRecord | None:
    path = folder / RECORD_FILE
    if not path.is_file():
        return None
    raw = json.loads(path.read_text())
    return RunRecord(**{k: v for k, v in raw.items() if k in _RECORD_FIELDS})

"""Totals of a meter proxy log by token class, and their spend.

A call is a POST to a Responses or Messages endpoint. A call the provider rejected (status
400 or more) is not billed and adds no tokens. Any other call whose usage is missing was
billed but not seen, so it is counted as unknown, never as zero tokens. A call the caller
closed before its reply ended counts by the same rules, by the usage the meter read after.
"""

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

from testbench.meter_proxy import CALLER_CLOSED_ERROR, normalize_wire_format
from testbench.usage import (
    ZERO,
    Price,
    TokenCounts,
    classify_anthropic,
    classify_gemini,
    classify_openai,
    classify_openai_chat,
    lookup_price,
    spend_usd,
)

METER_LOG = "meter.jsonl"
CALL_PATH_ENDINGS = (
    "/responses",
    "/messages",
    "/chat/completions",
    ":generateContent",
    ":streamGenerateContent",
)
FIRST_REJECTED_STATUS = 400
UNKNOWN_MODEL = "unknown"
UNKNOWN_SPEND = "spend is unknown: "
NON_TOKEN_BILLABLE_NOTE = (
    "non-token billable calls (such as web search) appeared and may not be in metered token spend"
)


@dataclass(frozen=True)
class MeterTotals:
    calls: int
    unknown_usage_calls: int
    rejected_calls: int
    tokens: TokenCounts
    subagent_tokens: TokenCounts
    by_model: dict[str, TokenCounts]
    caller_closed_calls: int
    peak_concurrent_calls: int = 0
    non_token_billable_calls: int = 0
    model_seconds: float = 0.0


def is_call(record: Mapping[str, Any]) -> bool:
    path = str(record["path"]).split("?", 1)[0]
    return record["method"] == "POST" and path.endswith(CALL_PATH_ENDINGS)


def _calls(path: Path) -> Iterator[dict[str, Any]]:
    """The log's calls, in the order they were logged."""
    with path.open() as log:
        for text in log:
            if not text.strip():
                continue
            record = json.loads(text)
            # A refused WebSocket upgrade is a GET, so it is not a call.
            if is_call(record):
                yield record


_CLASSIFIERS = {
    "openai-responses": classify_openai,
    "anthropic-messages": classify_anthropic,
    "openai-chat": classify_openai_chat,
    "google-gemini": classify_gemini,
}


def call_usage(record: Mapping[str, Any]) -> TokenCounts:
    """A call's usage, which must be known, by token class."""
    wire = normalize_wire_format(str(record["provider"]))
    return _CLASSIFIERS[wire](record["usage"])


_usage = call_usage


def _server_tool_calls(usage: object) -> int:
    if not isinstance(usage, Mapping):
        return 0
    tools = usage.get("server_tool_use")
    if not isinstance(tools, Mapping):
        return 0
    return sum(
        v
        for v in tools.values()
        if isinstance(v, int) and not isinstance(v, bool) and v > 0
    )


def _valid_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _peak_concurrency(intervals: Sequence[tuple[float, float]]) -> int:
    if not intervals:
        return 0
    events: list[tuple[float, int]] = []
    for start, end in intervals:
        if end > start:
            events.append((start, 1))
            events.append((end, -1))
    events.sort(key=lambda item: (item[0], item[1]))
    active = 0
    peak = 1
    for _, delta in events:
        active += delta
        if active > peak:
            peak = active
    return peak


def read_meter_log(path: Path) -> MeterTotals:
    calls = 0
    unknown_usage_calls = 0
    rejected_calls = 0
    caller_closed_calls = 0
    non_token_billable_calls = 0
    tokens = ZERO
    subagent_tokens = ZERO
    by_model: dict[str, TokenCounts] = {}
    ok_intervals: list[tuple[float, float]] = []
    for record in _calls(path):
        calls += 1
        status = record["status"]
        if status == 200:
            t_start = record.get("t_start")
            t_end = record.get("t_end")
            if _valid_number(t_start) and _valid_number(t_end):
                start, end = float(t_start), float(t_end)
                if end >= start:
                    ok_intervals.append((start, end))
        if status is not None and status >= FIRST_REJECTED_STATUS:
            rejected_calls += 1
            continue
        if record["usage"] is None:
            unknown_usage_calls += 1
            continue
        # Counted here, so it counts the calls whose usage was learned by reading on.
        if record["error"] == CALLER_CLOSED_ERROR:
            caller_closed_calls += 1
        non_token_billable_calls += _server_tool_calls(record["usage"])
        counts = _usage(record)
        tokens += counts
        if record["subagent"]:
            subagent_tokens += counts
        model = record["model"] or UNKNOWN_MODEL
        by_model[model] = by_model.get(model, ZERO) + counts
    return MeterTotals(
        calls=calls,
        unknown_usage_calls=unknown_usage_calls,
        rejected_calls=rejected_calls,
        tokens=tokens,
        subagent_tokens=subagent_tokens,
        by_model=by_model,
        caller_closed_calls=caller_closed_calls,
        peak_concurrent_calls=_peak_concurrency(ok_intervals),
        non_token_billable_calls=non_token_billable_calls,
        model_seconds=sum(end - start for start, end in ok_intervals),
    )


def first_call_cache_read(path: Path) -> int | None:
    """The cache-read tokens of the log's first call whose usage is known, or None when no
    call's usage is. Whether a run's first call already read from the provider's cache shows
    whether runs of a batch started from the same cache state."""
    return next((_usage(r).cache_read for r in _calls(path) if r["usage"] is not None), None)


def total_spend(totals: MeterTotals, prices: Mapping[str, Price]) -> tuple[float | None, list[str]]:
    """Return the spend in dollars and the models with no price, sorted by name.

    Spend is None when any model has no price, or when any call's usage is unknown,
    since a partial sum would understate it. The list names only the unpriced models, so
    it is empty when spend is None for unknown usage alone.
    """
    missing = sorted(model for model in totals.by_model if lookup_price(model, prices) is None)
    if missing or totals.unknown_usage_calls > 0:
        return None, missing
    resolved: dict[str, Price] = {}
    for model in totals.by_model:
        price = lookup_price(model, prices)
        assert price is not None
        resolved[model] = price
    spend = sum((spend_usd(counts, resolved[model]) for model, counts in totals.by_model.items()), 0.0)
    return spend, missing


def unknown_spend_detail(missing: Sequence[str], unknown_usage_calls: int, prices_id: str) -> str:
    """Why spend is unknown, in plain words, or "" when neither reason holds: the models with
    no price in the table `prices_id`, and how many calls had unknown usage."""
    reasons = []
    if missing:
        reasons.append(f"no price for {', '.join(missing)} in price table {prices_id}")
    if unknown_usage_calls:
        reasons.append(f"{unknown_usage_calls} call(s) had unknown usage")
    return UNKNOWN_SPEND + " and ".join(reasons) if reasons else ""

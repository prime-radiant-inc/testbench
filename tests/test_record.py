import pytest

from testbench.record import RunRecord, read_record, write_record


@pytest.fixture
def a_record():
    return RunRecord(
        batch="step1",
        scenario="execute-supplied-plan",
        scenario_hash="0123456789abcdef",
        arm="v7.0.2",
        superpowers_commit="22f0b463e7a5e579904dd6211a520321035526f7",
        harness="codex",
        cli_version="0.166.0",
        model="gpt-6.1-sol",
        effort="high",
        repeat=1,
        status="completed",
        ended="harness_exit",
        started="2026-11-09T12:00:00Z",
        ended_at="2026-11-09T12:10:00Z",
        wall_seconds=600.5,
        harness_seconds=590.25,
        turns=1,
        model_calls=42,
        unknown_usage_calls=1,
        rejected_calls=2,
        tokens={"uncached_input": 100, "cache_read": 200, "cache_write": 30, "output": 40},
        subagent_tokens={"uncached_input": 10, "cache_read": 20, "cache_write": 3, "output": 4},
        native_tokens=None,
        spend_usd=1.25,
        native_spend_usd=None,
        prices_id="2026-11-09",
        meter_minus_native_tokens=None,
        detail="",
    )


def test_record_round_trip(tmp_path, a_record):
    write_record(tmp_path, a_record)
    assert read_record(tmp_path) == a_record
    assert not list(tmp_path.glob("*.tmp"))


def test_read_record_absent_is_none(tmp_path):
    assert read_record(tmp_path) is None


def test_record_model_seconds_round_trip_and_backward_compatibility(tmp_path, a_record):
    import dataclasses
    import json

    write_record(tmp_path, a_record)
    raw = json.loads((tmp_path / "run.json").read_text())
    raw.pop("model_seconds", None)
    (tmp_path / "run.json").write_text(json.dumps(raw))
    assert read_record(tmp_path).model_seconds is None

    with_ms = dataclasses.replace(a_record, model_seconds=123.5)
    write_record(tmp_path, with_ms)
    assert read_record(tmp_path) == with_ms

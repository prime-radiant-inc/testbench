import json
from pathlib import Path

import pytest
from conftest import line, write_log

from testbench.meter import first_call_cache_read, read_meter_log, total_spend
from testbench.meter_proxy import CALLER_CLOSED_ERROR
from testbench.usage import ZERO, Price, TokenCounts

FIXTURE = Path(__file__).parent / "fixtures/meter/codex-subagent.jsonl"


def test_totals_match_the_meter_check():
    t = read_meter_log(FIXTURE)
    # five calls and two refused WebSocket upgrades, which are not calls
    assert t.calls == 5 and t.unknown_usage_calls == 0
    assert t.rejected_calls == 0
    assert t.tokens == TokenCounts(809, 56185, 15065, 149)
    assert t.subagent_tokens == TokenCounts(762, 28089, 924, 46)
    assert t.by_model == {"gpt-6.1-sol": TokenCounts(809, 56185, 15065, 149)}


def test_call_without_usage_counts_as_unknown(tmp_path):
    log = tmp_path / "m.jsonl"
    log.write_text(json.dumps(line(status=200, response_id="r1", usage=None)) + "\n")
    t = read_meter_log(log)
    assert (t.calls, t.unknown_usage_calls, t.tokens) == (1, 1, ZERO)


def test_caller_closed_call_with_usage_is_counted_as_known(tmp_path):
    usage = {"input_tokens": 10, "output_tokens": 1}
    log = write_log(tmp_path / "m.jsonl", line(usage=usage, error=CALLER_CLOSED_ERROR),
                    line(usage=usage))
    t = read_meter_log(log)
    assert (t.calls, t.caller_closed_calls, t.unknown_usage_calls) == (2, 1, 0)
    assert t.tokens == TokenCounts(20, 0, 0, 2)


def test_caller_closed_call_without_usage_is_unknown_and_not_counted_as_read_on(tmp_path):
    log = write_log(tmp_path / "m.jsonl", line(usage=None, error=CALLER_CLOSED_ERROR))
    t = read_meter_log(log)
    assert (t.calls, t.caller_closed_calls, t.unknown_usage_calls) == (1, 0, 1)


def test_rejected_call_is_not_unknown(tmp_path):
    log = write_log(tmp_path / "m.jsonl", line(status=429, response_id=None, usage=None))
    t = read_meter_log(log)
    assert (t.calls, t.rejected_calls, t.unknown_usage_calls) == (1, 1, 0)
    assert total_spend(t, {}) == (0.0, [])


def test_cut_connection_counts_as_unknown_not_rejected(tmp_path):
    log = write_log(tmp_path / "m.jsonl", line(status=None, response_id=None, usage=None))
    t = read_meter_log(log)
    assert (t.calls, t.rejected_calls, t.unknown_usage_calls) == (1, 0, 1)


def test_unknown_usage_makes_spend_unknown(tmp_path):
    log = tmp_path / "m.jsonl"
    unknown = json.dumps(line(status=200, response_id="r9", usage=None)) + "\n"
    log.write_text(FIXTURE.read_text() + unknown)
    t = read_meter_log(log)
    assert t.unknown_usage_calls == 1
    spend, missing = total_spend(t, {"gpt-6.1-sol": Price(2.0, 0.10, 2.50, 10.0)})
    assert spend is None and missing == []


def test_spend_sums_by_model():
    spend, missing = total_spend(
        read_meter_log(FIXTURE), {"gpt-6.1-sol": Price(2.0, 0.10, 2.50, 10.0)}
    )
    assert spend == pytest.approx(0.046389, abs=1e-6) and missing == []


def test_missing_price_gives_unknown_spend():
    spend, missing = total_spend(read_meter_log(FIXTURE), {})
    assert spend is None and missing == ["gpt-6.1-sol"]


def test_anthropic_line_uses_the_anthropic_classifier(tmp_path):
    usage = {
        "input_tokens": 5,
        "cache_read_input_tokens": 100,
        "cache_creation_input_tokens": 20,
        "output_tokens": 7,
    }
    log = write_log(
        tmp_path / "m.jsonl",
        line(path="/v1/messages", provider="anthropic", model="claude-x", usage=usage),
    )
    t = read_meter_log(log)
    assert t.tokens == TokenCounts(5, 100, 20, 7)
    assert t.by_model == {"claude-x": TokenCounts(5, 100, 20, 7)}


def test_lines_that_are_not_calls_add_nothing(tmp_path):
    usage = {"input_tokens": 10, "output_tokens": 1}
    log = write_log(
        tmp_path / "m.jsonl",
        line(method="GET", path="/v1/models", usage=usage),
        line(path="/v1/files", usage=usage),
        line(method="GET", status=404, response_id=None, error="websocket upgrade refused"),
    )
    t = read_meter_log(log)
    assert (t.calls, t.unknown_usage_calls, t.tokens) == (0, 0, ZERO)


def test_query_string_is_ignored_when_matching_the_call_path(tmp_path):
    usage = {"input_tokens": 10, "output_tokens": 1}
    log = write_log(tmp_path / "m.jsonl", line(path="/v1/messages?beta=true", usage=usage))
    assert read_meter_log(log).calls == 1


def test_usage_without_model_goes_under_unknown(tmp_path):
    usage = {"input_tokens": 10, "output_tokens": 1}
    log = write_log(tmp_path / "m.jsonl", line(model=None, usage=usage))
    assert read_meter_log(log).by_model == {"unknown": TokenCounts(10, 0, 0, 1)}


def test_spend_of_an_empty_log_is_a_float(tmp_path):
    spend, missing = total_spend(read_meter_log(write_log(tmp_path / "m.jsonl")), {})
    assert isinstance(spend, float) and spend == 0.0 and missing == []


def test_spend_lists_every_unpriced_model_in_order(tmp_path):
    usage = {"input_tokens": 10, "output_tokens": 1}
    log = write_log(
        tmp_path / "m.jsonl",
        line(model="b", usage=usage),
        line(model="a", usage=usage),
        line(model="c", usage=usage),
    )
    spend, missing = total_spend(read_meter_log(log), {"c": Price(1.0, 1.0, 1.0, 1.0)})
    assert spend is None and missing == ["a", "b"]


def test_first_call_cache_read(tmp_path):
    def cached(cache_read: int) -> dict[str, object]:
        usage = {"input_tokens": cache_read + 100, "output_tokens": 10,
                 "input_tokens_details": {"cached_tokens": cache_read}}
        return line(usage=usage)

    log = write_log(
        tmp_path / "m.jsonl",
        line(method="GET", status=404, response_id=None, error="websocket upgrade refused"),
        line(usage=None),
        cached(14802),
        cached(29000),
    )
    assert first_call_cache_read(log) == 14802
    no_usage = write_log(tmp_path / "none.jsonl", line(usage=None),
                         line(status=429, response_id=None, usage=None))
    assert first_call_cache_read(no_usage) is None


def test_first_call_cache_read_of_an_anthropic_call(tmp_path):
    usage = {"input_tokens": 5, "cache_read_input_tokens": 700, "cache_creation_input_tokens": 20,
             "output_tokens": 7}
    log = write_log(tmp_path / "m.jsonl",
                    line(path="/v1/messages", provider="anthropic", model="claude-x", usage=usage))
    assert first_call_cache_read(log) == 700


def test_meter_prices_known_spend_per_wire_model_and_counts_status_200_peak_concurrency(tmp_path):
    chat_call = {
        **line(
            path="/v1/chat/completions",
            provider="openai-chat",
            model="z-ai/glm-5.3",
            usage={"prompt_tokens": 1000, "completion_tokens": 100},
        ),
        "t_start": 10.0,
        "t_end": 20.0,
    }
    gemini_call = {
        **line(
            path="/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse",
            provider="google-gemini",
            model="gemini-4-neon",
            usage={
                "promptTokenCount": 500,
                "toolUsePromptTokenCount": 100,
                "cachedContentTokenCount": 100,
                "candidatesTokenCount": 40,
                "thoughtsTokenCount": 10,
            },
        ),
        "t_start": 12.0,
        "t_end": 18.0,
    }
    anthropic_call = {
        **line(
            path="/v1/messages",
            provider="anthropic-messages",
            model="claude-x",
            usage={"input_tokens": 50, "output_tokens": 10, "server_tool_use": {"web_search_requests": 2}},
        ),
        "t_start": 15.0,
        "t_end": 25.0,
    }
    rejected_overlap = {
        **line(status=429, response_id=None, usage=None),
        "t_start": 13.0,
        "t_end": 14.0,
    }
    later_touching = {
        **line(
            path="/v1/responses",
            provider="openai-responses",
            model="gpt-6.1-sol",
            usage={"input_tokens": 10, "output_tokens": 5},
        ),
        "t_start": 25.0,
        "t_end": 30.0,
    }
    log = write_log(
        tmp_path / "m.jsonl",
        chat_call,
        gemini_call,
        anthropic_call,
        rejected_overlap,
        later_touching,
    )
    t = read_meter_log(log)
    assert t.calls == 5
    assert t.rejected_calls == 1
    assert t.peak_concurrent_calls == 3
    assert t.non_token_billable_calls == 2
    assert t.model_seconds == pytest.approx(31.0)
    prices = {
        "z-ai/glm-5.3": Price(1.4, 0.26, 0.0, 4.4),
        "gemini-4-neon": Price(3.0, 0.15, 0.0, 15.0),
        "claude-x": Price(5.0, 0.5, 6.25, 25.0),
        "gpt-6.1-sol": Price(2.0, 0.1, 2.5, 10.0),
    }
    spend, missing = total_spend(t, prices)
    expected = (
        (1000 * 1.4 + 100 * 4.4)
        + (500 * 3.0 + 100 * 0.15 + 50 * 15.0)
        + (50 * 5.0 + 10 * 25.0)
        + (10 * 2.0 + 5 * 10.0)
    ) / 1_000_000
    assert spend == pytest.approx(expected) and missing == []


def test_non_stub_zero_model_calls_becomes_harness_error(tmp_path, monkeypatch):
    import testbench.run as run_mod
    from testbench.batch import Arm, Pair, PlannedRun
    from testbench.run import RunContext
    from testbench.scenario import Scenario

    scenario_dir = tmp_path / "s"
    scenario_dir.mkdir()
    (scenario_dir / "opening.md").write_text("hi\n")
    (scenario_dir / "scenario.toml").write_text("time_limit_seconds = 60\n")
    scenario = Scenario("s", scenario_dir, 60, "hi\n", None, (), False, None, None, "0" * 16)

    def fake_session(planned, ctx, harness, folder, outcome):
        outcome.status = "completed"
        outcome.ended = "harness_exit"

    monkeypatch.setattr(run_mod, "_run_session", fake_session)
    monkeypatch.setattr(run_mod, "_read_harness_files", lambda h, f: (None, ""))

    ctx = RunContext(
        runs_root=tmp_path / "runs",
        keys={},
        prices_id="p1",
        prices={"gpt-6.1-sol": Price(2.0, 0.1, 2.5, 10.0)},
        superpowers_repo=None,
        cache_root=tmp_path / "cache",
    )
    codex_run = PlannedRun("b", scenario, Arm("none", None), Pair("codex", "0.166.0", "gpt-6.1-sol", "high"), 1)
    rec = run_mod.run_one(codex_run, ctx)
    assert rec.status == "harness_error"
    assert "without making a model call" in rec.detail

    stub_run = PlannedRun("b", scenario, Arm("none", None), Pair("stub", "1", "gpt-6.1-sol", "none"), 1)
    stub_rec = run_mod.run_one(stub_run, ctx)
    assert stub_rec.status == "completed"

    pi_run = PlannedRun(
        "b",
        scenario,
        Arm("none", None),
        Pair("pi", "1.5.2", "z-ai/glm-5.3", "high", provider="openrouter"),
        1,
    )

    def rejected_session(planned, ctx, harness, folder, outcome):
        outcome.status = "completed"
        outcome.ended = "harness_exit"
        (folder / "meter.jsonl").write_text(
            json.dumps(line(status=404, provider="openai-chat", model=None, usage=None, error="404"))
            + "\n"
        )

    monkeypatch.setattr(run_mod, "_run_session", rejected_session)
    pi_rec = run_mod.run_one(pi_run, ctx)
    assert pi_rec.status == "harness_error"
    assert "every model call was rejected" in pi_rec.detail


def test_meter_model_seconds_ignores_bools_errors_and_negative_intervals(tmp_path):
    log = write_log(
        tmp_path / "m.jsonl",
        line(status=200, t_start=10.0, t_end=13.5, usage={"input_tokens": 1, "output_tokens": 1}),
        line(status=200, t_start=20.0, t_end=19.0, usage={"input_tokens": 1, "output_tokens": 1}),
        line(status=200, t_start=True, t_end=5.0, usage={"input_tokens": 1, "output_tokens": 1}),
        line(status=400, t_start=1.0, t_end=99.0, usage=None),
        line(status=200, t_start=30, t_end=34, usage={"input_tokens": 1, "output_tokens": 1}),
    )
    t = read_meter_log(log)
    assert t.model_seconds == pytest.approx(7.5)
    assert t.peak_concurrent_calls == 1

from pathlib import Path

import pytest

from testbench.usage import (
    Price,
    TokenCounts,
    classify_anthropic,
    classify_gemini,
    classify_openai,
    classify_openai_chat,
    load_prices,
    lookup_price,
    spend_usd,
)


def test_openai_cache_write_and_cached_are_taken_out_of_input():
    usage = {"input_tokens": 14099, "output_tokens": 21,
             "input_tokens_details": {"cached_tokens": 14000, "cache_write_tokens": 96},
             "output_tokens_details": {"reasoning_tokens": 0}}
    assert classify_openai(usage) == TokenCounts(3, 14000, 96, 21)


def test_openai_without_details_counts_all_input_as_uncached():
    assert classify_openai({"input_tokens": 50, "output_tokens": 7}) == TokenCounts(50, 0, 0, 7)


def test_anthropic_classes_map_directly():
    usage = {"input_tokens": 42, "cache_creation_input_tokens": 63691,
             "cache_read_input_tokens": 616512, "output_tokens": 11019}
    assert classify_anthropic(usage) == TokenCounts(42, 616512, 63691, 11019)


def test_counts_add_and_total():
    assert (TokenCounts(1, 2, 3, 4) + TokenCounts(10, 20, 30, 40)).total == 110


def test_spend_uses_dollars_per_million():
    counts = TokenCounts(809, 56185, 15065, 149)
    assert spend_usd(counts, Price(2.0, 0.10, 2.50, 10.0)) == pytest.approx(0.046389, abs=1e-6)


def test_load_prices_reads_id_and_models(tmp_path: Path):
    f = tmp_path / "prices.toml"
    f.write_text('id = "2026-11-09"\n[models."gpt-6.1-sol"]\n'
                 'uncached_input = 2.0\ncache_read = 0.10\ncache_write = 2.50\noutput = 10.0\n')
    table_id, prices = load_prices(f)
    assert table_id == "2026-11-09"
    assert prices["gpt-6.1-sol"] == Price(2.0, 0.10, 2.50, 10.0)


def test_classify_openai_chat_standard_and_deepseek_cache_fields():
    standard = {
        "prompt_tokens": 1000,
        "completion_tokens": 50,
        "prompt_tokens_details": {"cached_tokens": 600, "cache_write_tokens": 100},
    }
    assert classify_openai_chat(standard) == TokenCounts(300, 600, 100, 50)
    deepseek = {
        "prompt_tokens": 1000,
        "completion_tokens": 25,
        "prompt_cache_hit_tokens": 800,
        "prompt_cache_miss_tokens": 200,
        "cache_creation_input_tokens": 50,
    }
    assert classify_openai_chat(deepseek) == TokenCounts(150, 800, 50, 25)
    assert classify_openai_chat({"prompt_tokens": 42, "completion_tokens": 7}) == TokenCounts(
        42, 0, 0, 7
    )


def test_classify_gemini_counts_tool_use_prompt_as_input_and_thoughts_as_output():
    usage = {
        "promptTokenCount": 500,
        "toolUsePromptTokenCount": 120,
        "cachedContentTokenCount": 200,
        "candidatesTokenCount": 40,
        "thoughtsTokenCount": 80,
    }
    assert classify_gemini(usage) == TokenCounts(420, 200, 0, 120)
    assert classify_gemini({"promptTokenCount": 30, "candidatesTokenCount": 5}) == TokenCounts(
        30, 0, 0, 5
    )


def test_lookup_price_handles_exact_models_prefix_and_dated_suffixes():
    p = Price(3.0, 0.15, 0.0, 15.0)
    sonnet = Price(2.0, 0.10, 2.5, 10.0)
    terra = Price(1.0, 0.05, 1.25, 5.0)
    prices = {"gemini-4-neon": p, "claude-sonnet-5-5": sonnet, "gpt-6.1-terra": terra}
    assert lookup_price("gemini-4-neon", prices) == p
    assert lookup_price("models/gemini-4-neon", prices) == p
    assert lookup_price("models/gemini-4-neon-20261001", prices) == p
    assert lookup_price("claude-sonnet-5-5-20261001", prices) == sonnet
    assert lookup_price("gpt-6.1-terra-2026-10-01", prices) == terra
    assert lookup_price("models/unknown-20261001", prices) is None
    assert lookup_price("unknown-model", prices) is None


def test_prices_toml_prices_auxiliary_gemini_flash_models():
    repo_root = Path(__file__).resolve().parent.parent
    _, prices = load_prices(repo_root / "prices.toml")
    counts = TokenCounts(uncached_input=1_000_000, cache_read=1_000_000, cache_write=0, output=1_000_000)
    expected = {
        "gemini-3.1-flash-lite": 0.25 + 0.025 + 1.50,
        "gemini-3.1-flash-lite-preview": 0.25 + 0.025 + 1.50,
        "gemini-3-flash": 0.50 + 0.05 + 3.00,
        "gemini-3-flash-preview": 0.50 + 0.05 + 3.00,
        "gemini-2.5-flash": 0.30 + 0.03 + 2.50,
        "gemini-2.5-flash-lite": 0.10 + 0.01 + 0.40,
        "gemini-4-argon": 2.0 + 0.10 + 10.0,
    }
    for model_name, total in expected.items():
        price = lookup_price(model_name, prices)
        assert price is not None, model_name
        assert spend_usd(counts, price) == pytest.approx(total)


import pytest

from testbench.batch import Pair
from testbench.providers import (
    PROVIDERS_FILE,
    load_providers,
    pair_column_label,
    resolve_provider,
    upstream_url,
)


def test_providers_preserves_local_stub_route_and_rejects_incompatible_wire_formats():
    providers = load_providers(PROVIDERS_FILE)
    assert set(providers) == {
        "stub",
        "anthropic",
        "openai",
        "openai-chat",
        "gemini",
        "kimi",
        "kimi-anthropic",
        "moonshot",
        "zai",
        "deepseek",
        "openrouter",
    }
    assert providers["stub"].upstream == "http://127.0.0.1:9999"
    assert providers["stub"].wire_format == "openai-responses"

    # Default providers work without explicit `provider`.
    assert resolve_provider(Pair("codex", "0.166.0", "gpt-6.1-sol", "high"), providers).name == "openai"
    assert resolve_provider(Pair("claude-code", "2.1.321", "claude-opus-5-5", "high"), providers).name == "anthropic"
    assert resolve_provider(Pair("agy", "1.5.13", "gemini-4-neon-high", "high"), providers).name == "gemini"
    assert resolve_provider(Pair("kimi", "2.4.1", "kimi-for-coding", "high"), providers).name == "kimi"

    # Multi-provider `pi` requires explicit provider and preserves non-default slug/label.
    with pytest.raises(ValueError, match="provider"):
        resolve_provider(Pair("pi", "1.5.2", "z-ai/glm-5.3", "high"), providers)

    pi_pair = Pair("pi", "1.5.2", "z-ai/glm-5.3", "high", provider="openrouter")
    assert pi_pair.slug == "pi-1.5.2-openrouter-z-ai-glm-5.3-high"
    assert "[openrouter]" in pair_column_label(pi_pair)
    assert resolve_provider(pi_pair, providers).wire_format == "openai-chat"

    # Default provider slug stays unchanged.
    codex_pair = Pair("codex", "0.166.0", "gpt-6.1-sol", "high")
    assert codex_pair.slug == "codex-0.166.0-gpt-6.1-sol-high"
    assert "[" not in pair_column_label(codex_pair)

    # Incompatible (harness, wire_format) and stub misuse are rejected.
    with pytest.raises(ValueError):
        resolve_provider(Pair("claude-code", "2.1.321", "m", "h", provider="openrouter"), providers)
    with pytest.raises(ValueError):
        resolve_provider(Pair("pi", "1.5.2", "m", "h", provider="anthropic"), providers)
    with pytest.raises(ValueError):
        resolve_provider(Pair("codex", "0.166.0", "m", "h", provider="stub"), providers)
    with pytest.raises(ValueError):
        resolve_provider(Pair("stub", "1", "m", "h", provider="openai"), providers)

    # `upstream_url` replaces scheme + netloc while preserving path component.
    assert (
        upstream_url(providers["zai"], "http://172.17.0.2:9999")
        == "http://172.17.0.2:9999/api/paas/v4"
    )
    assert (
        upstream_url(providers["kimi"], "http://172.17.0.2:9999/")
        == "http://172.17.0.2:9999/coding/v1"
    )
    assert upstream_url(providers["zai"], None) == "https://api.z.ai/api/paas/v4"

"""Provider registry, default harness routes, wire-format validation, and URL overrides."""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

if TYPE_CHECKING:
    from testbench.batch import Pair

PROVIDERS_FILE = Path(__file__).resolve().parent.parent / "providers.toml"

DEFAULT_PROVIDER: dict[str, str] = {
    "stub": "stub",
    "claude-code": "anthropic",
    "codex": "openai",
    "agy": "gemini",
    "kimi": "kimi",
}

ALLOWED_WIRE_FORMATS: dict[str, frozenset[str]] = {
    "stub": frozenset({"openai-responses"}),
    "claude-code": frozenset({"anthropic-messages"}),
    "codex": frozenset({"openai-responses"}),
    "agy": frozenset({"google-gemini"}),
    "kimi": frozenset({"openai-chat", "anthropic-messages"}),
    "pi": frozenset({"openai-chat", "openai-responses"}),
}


@dataclass(frozen=True)
class Provider:
    """One model API route: upstream URL, API key env var, and meter wire format."""

    name: str
    upstream: str
    key_env: str
    wire_format: str


def load_providers(path: Path = PROVIDERS_FILE) -> dict[str, Provider]:
    """Load `providers.toml` into `Provider` records keyed by provider ID."""
    with path.open("rb") as f:
        table = tomllib.load(f)
    return {
        name: Provider(
            name=name,
            upstream=str(entry["upstream"]),
            key_env=str(entry["key_env"]),
            wire_format=str(entry["wire_format"]),
        )
        for name, entry in table.get("providers", {}).items()
    }


def effective_provider(harness: str, given: str | None) -> str:
    """Return configured provider or harness default; raise when `pi` omits it."""
    if given is not None:
        return given
    if harness in DEFAULT_PROVIDER:
        return DEFAULT_PROVIDER[harness]
    raise ValueError(f"harness {harness!r} requires an explicit provider")


def has_non_default_provider(pair: "Pair") -> bool:
    """Whether `pair` uses an explicit non-default provider (always True for `pi`)."""
    if pair.provider is None:
        return False
    return pair.provider != DEFAULT_PROVIDER.get(pair.harness)


def pair_column_label(pair: "Pair") -> str:
    """Column heading for a pair under `compare = 'pairs'`."""
    label = f"{pair.harness} {pair.cli_version} · {pair.model} ({pair.effort})"
    if has_non_default_provider(pair):
        label += f" [{effective_provider(pair.harness, pair.provider)}]"
    return label


def resolve_provider(pair: "Pair", providers: Mapping[str, Provider]) -> Provider:
    """Validate `(pair.harness, provider.wire_format)` and return the resolved `Provider`."""
    allowed = ALLOWED_WIRE_FORMATS.get(pair.harness)
    if allowed is None:
        raise ValueError(f"unknown harness {pair.harness!r}")
    name = effective_provider(pair.harness, pair.provider)
    if (pair.harness == "stub") != (name == "stub"):
        raise ValueError(
            f"harness {pair.harness!r} is incompatible with provider {name!r}"
        )
    provider = providers.get(name)
    if provider is None:
        raise ValueError(f"unknown provider {name!r}")
    if provider.wire_format not in allowed:
        raise ValueError(
            f"harness {pair.harness!r} does not support wire format {provider.wire_format!r} "
            f"(provider {name!r})"
        )
    return provider


def upstream_url(provider: Provider, upstream_base_override: str | None) -> str:
    """Replace scheme and netloc when `upstream_base_override` is set, keeping path component."""
    if upstream_base_override is None:
        return provider.upstream
    base = urlsplit(upstream_base_override)
    orig = urlsplit(provider.upstream)
    return urlunsplit((base.scheme, base.netloc, orig.path, orig.query, ""))

"""Token classes, provider usage classification and spend.

Every response's usage is split into four classes that do not overlap: uncached input,
cache read, cache write, and output (which includes reasoning).
"""

import re
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

TOKENS_PER_PRICE_UNIT = 1_000_000
_DATED_MODEL_SUFFIX = re.compile(r"-20(?:\d{6}|\d{2}-\d{2}-\d{2})$")


@dataclass(frozen=True)
class TokenCounts:
    uncached_input: int
    cache_read: int
    cache_write: int
    output: int

    def __add__(self, other: "TokenCounts") -> "TokenCounts":
        return TokenCounts(
            self.uncached_input + other.uncached_input,
            self.cache_read + other.cache_read,
            self.cache_write + other.cache_write,
            self.output + other.output,
        )

    @property
    def total(self) -> int:
        return self.uncached_input + self.cache_read + self.cache_write + self.output

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


ZERO = TokenCounts(0, 0, 0, 0)


@dataclass(frozen=True)
class Price:
    """Dollars per million tokens for each token class."""

    uncached_input: float
    cache_read: float
    cache_write: float
    output: float


def _count(usage: Mapping[str, object], key: str) -> int:
    """Read a token count; an absent field counts as zero."""
    value = usage.get(key, 0)
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"usage field {key!r} is not an integer: {value!r}")
    return value


def _details(usage: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = usage.get(key)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"usage field {key!r} is not an object: {value!r}")
    return value


def classify_openai(usage: Mapping[str, object]) -> TokenCounts:
    """Classify an OpenAI Responses API usage object.

    OpenAI's input_tokens includes cached and cache-write tokens, so both are taken out
    to leave uncached input. output_tokens already includes reasoning tokens.
    """
    input_details = _details(usage, "input_tokens_details")
    cache_read = _count(input_details, "cached_tokens")
    cache_write = _count(input_details, "cache_write_tokens")
    return TokenCounts(
        uncached_input=_count(usage, "input_tokens") - cache_read - cache_write,
        cache_read=cache_read,
        cache_write=cache_write,
        output=_count(usage, "output_tokens"),
    )


def classify_anthropic(usage: Mapping[str, object]) -> TokenCounts:
    """Classify an Anthropic Messages API usage object, whose fields map one to one."""
    return TokenCounts(
        uncached_input=_count(usage, "input_tokens"),
        cache_read=_count(usage, "cache_read_input_tokens"),
        cache_write=_count(usage, "cache_creation_input_tokens"),
        output=_count(usage, "output_tokens"),
    )


def classify_openai_chat(usage: Mapping[str, object]) -> TokenCounts:
    """Classify an OpenAI Chat Completions usage object (including DeepSeek/OpenRouter fields)."""
    details = _details(usage, "prompt_tokens_details")
    cache_read = _count(details, "cached_tokens") or _count(usage, "prompt_cache_hit_tokens")
    cache_write = _count(details, "cache_write_tokens") or _count(
        usage, "cache_creation_input_tokens"
    )
    uncached = max(0, _count(usage, "prompt_tokens") - cache_read - cache_write)
    return TokenCounts(
        uncached_input=uncached,
        cache_read=cache_read,
        cache_write=cache_write,
        output=_count(usage, "completion_tokens"),
    )


def classify_gemini(usage: Mapping[str, object]) -> TokenCounts:
    """Classify a Gemini usageMetadata object, counting tool-use prompts in input and thoughts in output."""
    cache_read = _count(usage, "cachedContentTokenCount")
    prompt = _count(usage, "promptTokenCount") + _count(usage, "toolUsePromptTokenCount")
    return TokenCounts(
        uncached_input=max(0, prompt - cache_read),
        cache_read=cache_read,
        cache_write=0,
        output=_count(usage, "candidatesTokenCount") + _count(usage, "thoughtsTokenCount"),
    )


def lookup_price(model: str, prices: Mapping[str, Price]) -> Price | None:
    """Look up a price by wire/requested model name, stripping `models/` and date suffixes."""
    candidate = model.removeprefix("models/")
    if candidate in prices:
        return prices[candidate]
    stripped = _DATED_MODEL_SUFFIX.sub("", candidate)
    return prices.get(stripped)


def load_prices(path: Path) -> tuple[str, dict[str, Price]]:
    """Read a price table; return its id and its prices keyed by model name."""
    with path.open("rb") as f:
        table = tomllib.load(f)
    prices = {
        model: Price(
            uncached_input=float(entry["uncached_input"]),
            cache_read=float(entry["cache_read"]),
            cache_write=float(entry["cache_write"]),
            output=float(entry["output"]),
        )
        for model, entry in table.get("models", {}).items()
    }
    return str(table["id"]), prices


def spend_usd(counts: TokenCounts, price: Price) -> float:
    return (
        counts.uncached_input * price.uncached_input
        + counts.cache_read * price.cache_read
        + counts.cache_write * price.cache_write
        + counts.output * price.output
    ) / TOKENS_PER_PRICE_UNIT

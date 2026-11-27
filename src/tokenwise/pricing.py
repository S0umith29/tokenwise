"""
Anthropic model pricing — last verified 2026-11-27.
Prices are per 1 million tokens (USD), first-party API rates.
Cache writes: 5-minute TTL at 1.25x input (the `cw` column), 1-hour TTL at 2x input.
Source: https://www.anthropic.com/pricing
Run `tokenwise update-prices` stub when Anthropic updates their page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPrice:
    input: float  # $/MTok
    output: float  # $/MTok
    cache_write: float  # $/MTok  (prompt cache write, 5-minute TTL)
    cache_read: float  # $/MTok  (prompt cache read)
    # Some models charge a higher rate once a request's prompt exceeds a size.
    long_context_threshold: int | None = None
    long_context: ModelPrice | None = None

    @property
    def cache_write_1h(self) -> float:
        """$/MTok for a prompt cache write with the 1-hour TTL (2x base input)."""
        return self.input * 2


def _p(i: float, o: float, cw: float, cr: float) -> ModelPrice:
    return ModelPrice(input=i, output=o, cache_write=cw, cache_read=cr)


# fmt: off
PRICES: dict[str, ModelPrice] = {
    # Claude 5.x  ────────────────────────────── input   output  cw      cr
    "claude-fable-5-2":           _p( 8.00, 40.00, 10.00, 0.20),
    "claude-mythos-5-2":          _p( 8.00, 40.00, 10.00, 0.20),
    "claude-fable-5-1":           _p(10.00, 50.00, 12.50, 0.25),
    "claude-mythos-5-1":          _p(10.00, 50.00, 12.50, 0.25),
    "claude-fable-5":             _p(10.00, 50.00, 12.50, 1.00),
    "claude-mythos-5":            _p(10.00, 50.00, 12.50, 1.00),
    "claude-opus-5-5":            _p( 4.00, 20.00,  5.00, 0.20),
    "claude-opus-5":              _p( 5.00, 25.00,  6.25, 0.50),
    "claude-sonnet-5-5":          _p( 2.00, 10.00,  2.50, 0.10),
    "claude-sonnet-5":            _p( 2.00, 10.00,  2.50, 0.20),
    "claude-haiku-5-5": ModelPrice(
        input=0.10, output=0.50, cache_write=0.125, cache_read=0.01,
        long_context_threshold=100_000,
        long_context=_p(0.50, 2.50, 0.625, 0.05),
    ),

    # Claude 4.x  ────────────────────────────── input   output  cw      cr
    "claude-opus-4-8":            _p( 5.00, 25.00,  6.25, 0.50),
    "claude-opus-4-7":            _p( 5.00, 25.00,  6.25, 0.50),
    "claude-opus-4-6":            _p( 5.00, 25.00,  6.25, 0.50),
    "claude-opus-4-5":            _p( 5.00, 25.00,  6.25, 0.50),
    "claude-opus-4-1":            _p(15.00, 75.00, 18.75, 1.50),
    "claude-opus-4":              _p(15.00, 75.00, 18.75, 1.50),
    "claude-sonnet-4-6":          _p( 3.00, 15.00,  3.75, 0.30),
    "claude-sonnet-4-5":          _p( 3.00, 15.00,  3.75, 0.30),
    "claude-sonnet-4":            _p( 3.00, 15.00,  3.75, 0.30),
    "claude-haiku-4-5":           _p( 1.00,  5.00,  1.25, 0.10),

    # Claude 3.x  ────────────────────────────── input   output  cw      cr
    "claude-3-7-sonnet":          _p( 3.00, 15.00,  3.75, 0.30),
    "claude-3-5-sonnet":          _p( 3.00, 15.00,  3.75, 0.30),
    "claude-3-5-haiku":           _p( 0.80,  4.00,  1.00, 0.08),
    "claude-3-opus":              _p(15.00, 75.00, 18.75, 1.50),
    "claude-3-sonnet":            _p( 3.00, 15.00,  3.75, 0.30),
    "claude-3-haiku":             _p( 0.25,  1.25,  0.30, 0.03),
}

# Fallback for unknown / future model names — matched by prefix, assuming the
# newest model of the same family.
_PREFIX_FALLBACKS: list[tuple[str, ModelPrice]] = [
    ("claude-fable",  PRICES["claude-fable-5-2"]),
    ("claude-mythos", PRICES["claude-mythos-5-2"]),
    ("claude-opus",   PRICES["claude-opus-5-5"]),
    ("claude-sonnet", PRICES["claude-sonnet-5-5"]),
    ("claude-haiku",  PRICES["claude-haiku-5-5"]),
]
# fmt: on

# Snapshot ids carry a date suffix, e.g. claude-haiku-4-5-20251001, or a
# Vertex-style @20251001; Bedrock ids are prefixed with "anthropic.".
_DATE_SUFFIX = re.compile(r"[-@]\d{8}$")

_MTok = 1_000_000


def get_price(model: str) -> ModelPrice:
    if model in PRICES:
        return PRICES[model]
    base = _DATE_SUFFIX.sub("", model.removeprefix("anthropic."))
    if base in PRICES:
        return PRICES[base]
    for prefix, price in _PREFIX_FALLBACKS:
        if base.startswith(prefix):
            return price
    # Unknown model — use the current Sonnet as an estimate
    return PRICES["claude-sonnet-5-5"]


def compute_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_write_tokens: int,
    cache_read_tokens: int,
    cache_write_1h_tokens: int = 0,
) -> float:
    """Cost in USD.

    ``cache_write_tokens`` is the total of all cache writes; ``cache_write_1h_tokens``
    is the part of it written with the 1-hour TTL (billed at 2x input instead of 1.25x).
    """
    p = get_price(model)
    write_1h = min(max(0, cache_write_1h_tokens), cache_write_tokens)
    prompt_tokens = input_tokens + cache_write_tokens + cache_read_tokens
    if p.long_context and p.long_context_threshold and prompt_tokens > p.long_context_threshold:
        p = p.long_context
    return (
        input_tokens * p.input / _MTok
        + output_tokens * p.output / _MTok
        + (cache_write_tokens - write_1h) * p.cache_write / _MTok
        + write_1h * p.cache_write_1h / _MTok
        + cache_read_tokens * p.cache_read / _MTok
    )

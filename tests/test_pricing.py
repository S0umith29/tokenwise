"""Tests for the pricing module."""

import pytest

from tokenwise.pricing import PRICES, compute_cost, get_price

_MTok = 1_000_000


# ---------------------------------------------------------------------------
# get_price — exact model lookup
# ---------------------------------------------------------------------------


def test_get_price_known_model_sonnet():
    price = get_price("claude-sonnet-4-6")
    assert price is PRICES["claude-sonnet-4-6"]
    assert price.input == 3.00
    assert price.output == 15.00
    assert price.cache_write == 3.75
    assert price.cache_read == 0.30


def test_get_price_known_model_opus():
    price = get_price("claude-opus-4-7")
    assert price.input == 5.00
    assert price.output == 25.00


def test_get_price_known_model_haiku():
    price = get_price("claude-haiku-4-5")
    assert price.input == 1.00


def test_get_price_known_model_haiku_dated():
    price = get_price("claude-haiku-4-5-20251001")
    assert price == PRICES["claude-haiku-4-5"]


# ---------------------------------------------------------------------------
# get_price — prefix fallback
# ---------------------------------------------------------------------------


def test_get_price_prefix_fallback_sonnet():
    price = get_price("claude-sonnet-99-future")
    assert price == PRICES["claude-sonnet-5-5"]


def test_get_price_prefix_fallback_opus():
    price = get_price("claude-opus-99-future")
    assert price == PRICES["claude-opus-5-5"]


def test_get_price_prefix_fallback_haiku():
    price = get_price("claude-haiku-99-future")
    assert price == PRICES["claude-haiku-5-5"]


# ---------------------------------------------------------------------------
# get_price — unknown model fallback
# ---------------------------------------------------------------------------


def test_get_price_unknown_model_falls_back_to_sonnet():
    price = get_price("some-completely-unknown-model")
    assert price == PRICES["claude-sonnet-5-5"]


def test_get_price_empty_string_falls_back_to_sonnet():
    price = get_price("")
    assert price == PRICES["claude-sonnet-5-5"]


# ---------------------------------------------------------------------------
# ModelPrice is a frozen dataclass
# ---------------------------------------------------------------------------


def test_model_price_is_frozen():
    price = get_price("claude-sonnet-4-6")
    with pytest.raises((AttributeError, TypeError)):
        price.input = 999.0  # type: ignore[misc]


# ---------------------------------------------------------------------------
# All prices have positive values
# ---------------------------------------------------------------------------


def test_all_prices_have_positive_values():
    for model, price in PRICES.items():
        assert price.input > 0, f"{model}: input price must be > 0"
        assert price.output > 0, f"{model}: output price must be > 0"
        assert price.cache_write > 0, f"{model}: cache_write price must be > 0"
        assert price.cache_read > 0, f"{model}: cache_read price must be > 0"


# ---------------------------------------------------------------------------
# compute_cost
# ---------------------------------------------------------------------------


def test_compute_cost_zero_tokens():
    assert compute_cost("claude-sonnet-4-6", 0, 0, 0, 0) == 0.0


def test_compute_cost_input_only():
    cost = compute_cost("claude-sonnet-4-6", _MTok, 0, 0, 0)
    assert abs(cost - 3.00) < 1e-9


def test_compute_cost_output_only():
    cost = compute_cost("claude-sonnet-4-6", 0, _MTok, 0, 0)
    assert abs(cost - 15.00) < 1e-9


def test_compute_cost_cache_write_only():
    cost = compute_cost("claude-sonnet-4-6", 0, 0, _MTok, 0)
    assert abs(cost - 3.75) < 1e-9


def test_compute_cost_cache_read_only():
    cost = compute_cost("claude-sonnet-4-6", 0, 0, 0, _MTok)
    assert abs(cost - 0.30) < 1e-9


def test_compute_cost_all_token_types():
    cost = compute_cost("claude-sonnet-4-6", _MTok, _MTok, _MTok, _MTok)
    expected = 3.00 + 15.00 + 3.75 + 0.30
    assert abs(cost - expected) < 1e-9


def test_compute_cost_opus_model():
    cost = compute_cost("claude-opus-4-7", _MTok, 0, 0, 0)
    assert abs(cost - 5.00) < 1e-9


def test_compute_cost_unknown_model_uses_sonnet_pricing():
    cost_unknown = compute_cost("mystery-model", _MTok, 0, 0, 0)
    cost_sonnet = compute_cost("claude-sonnet-5-5", _MTok, 0, 0, 0)
    assert abs(cost_unknown - cost_sonnet) < 1e-9


def test_compute_cost_small_token_count():
    cost = compute_cost("claude-sonnet-4-6", 100, 50, 0, 0)
    expected = 100 * 3.00 / _MTok + 50 * 15.00 / _MTok
    assert abs(cost - expected) < 1e-12


# ---------------------------------------------------------------------------
# Current models, id variants, long-context tier
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "inp", "out", "cr"),
    [
        ("claude-opus-5-5", 4.00, 20.00, 0.20),
        ("claude-opus-5", 5.00, 25.00, 0.50),
        ("claude-sonnet-5-5", 2.00, 10.00, 0.10),
        ("claude-sonnet-5", 2.00, 10.00, 0.20),
        ("claude-fable-5-2", 8.00, 40.00, 0.20),
        ("claude-haiku-5-5", 0.10, 0.50, 0.01),
    ],
)
def test_get_price_current_models(model, inp, out, cr):
    price = get_price(model)
    assert (price.input, price.output, price.cache_read) == (inp, out, cr)


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude-3-5-sonnet-20241022", "claude-3-5-sonnet"),
        ("claude-opus-4-1-20250805", "claude-opus-4-1"),
        ("anthropic.claude-opus-5-5", "claude-opus-5-5"),
        ("claude-sonnet-4-5@20250929", "claude-sonnet-4-5"),
    ],
)
def test_get_price_strips_date_and_platform_prefix(model, expected):
    assert get_price(model) == PRICES[expected]


def test_compute_cost_haiku_5_5_long_context_rate():
    short = compute_cost("claude-haiku-5-5", 100_000, 0, 0, 0)
    long = compute_cost("claude-haiku-5-5", 100_001, 0, 0, 0)
    assert abs(short - 100_000 * 0.10 / _MTok) < 1e-12
    assert abs(long - 100_001 * 0.50 / _MTok) < 1e-12


def test_compute_cost_long_context_counts_cached_prompt():
    # 10k fresh + 200k cache read = 210k prompt -> long-context rate
    cost = compute_cost("claude-haiku-5-5", 10_000, 0, 0, 200_000)
    assert abs(cost - (10_000 * 0.50 + 200_000 * 0.05) / _MTok) < 1e-12


# ---------------------------------------------------------------------------
# Cache write TTLs
# ---------------------------------------------------------------------------


def test_compute_cost_1h_cache_write_billed_at_2x_input():
    cost = compute_cost("claude-opus-5-5", 0, 0, _MTok, 0, cache_write_1h_tokens=_MTok)
    assert abs(cost - 8.00) < 1e-9  # 2 x $4 input


def test_compute_cost_mixed_cache_write_ttls():
    # 3M written: 1M at 5-minute TTL ($5), 2M at 1-hour TTL (2 x $8)
    cost = compute_cost("claude-opus-5-5", 0, 0, 3 * _MTok, 0, cache_write_1h_tokens=2 * _MTok)
    assert abs(cost - 21.00) < 1e-9


def test_compute_cost_1h_tokens_clamped_to_total_writes():
    cost = compute_cost("claude-opus-5-5", 0, 0, _MTok, 0, cache_write_1h_tokens=5 * _MTok)
    assert abs(cost - 8.00) < 1e-9


@pytest.mark.parametrize(
    ("model", "expected"),
    [("claude-opus-5-5", 8.00), ("claude-sonnet-5-5", 4.00), ("claude-fable-5-2", 16.00)],
)
def test_cache_write_1h_matches_published_rates(model, expected):
    assert get_price(model).cache_write_1h == expected

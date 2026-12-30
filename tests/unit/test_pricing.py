"""Pricing table validation and tiered cost calculation (S1.2, S3.1)."""

import math
from pathlib import Path

import pytest
import yaml

from rag_system.domain.errors import PricingError
from rag_system.domain.models import TokenUsage
from rag_system.resilience.pricing import PricingTable, load_pricing

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = "sentinel-price-9f2a"


def test_versioned_pricing_file_loads_and_matches_worked_examples() -> None:
    table = load_pricing(ROOT / "configs/pricing.yaml")

    assert isinstance(table, PricingTable)
    assert table.has_model("claude-haiku-5-5")
    assert table.has_model("claude-sonnet-5-6")
    assert not table.has_model("unknown-model")

    # S3.1 worked examples within 1e-12.
    standard = table.calculate_cost(
        "claude-haiku-5-5", TokenUsage(input_tokens=100_000, output_tokens=1_000)
    )
    assert math.isclose(standard, 0.0105, rel_tol=0.0, abs_tol=1e-12)

    long_ctx = table.calculate_cost(
        "claude-haiku-5-5", TokenUsage(input_tokens=100_001, output_tokens=1_000)
    )
    assert math.isclose(long_ctx, 0.0525005, rel_tol=0.0, abs_tol=1e-12)

    long_ctx_cache = table.calculate_cost(
        "claude-haiku-5-5",
        TokenUsage(
            input_tokens=80_000,
            output_tokens=0,
            cache_creation_input_tokens=20_001,
            cache_read_input_tokens=0,
        ),
    )
    assert math.isclose(long_ctx_cache, 0.052500625, rel_tol=0.0, abs_tol=1e-12)

    sonnet = table.calculate_cost(
        "claude-sonnet-5-6",
        TokenUsage(
            input_tokens=1_000_000,
            output_tokens=1_000_000,
            cache_creation_input_tokens=1_000_000,
            cache_read_input_tokens=1_000_000,
        ),
    )
    assert math.isclose(sonnet, 2.00 + 10.00 + 2.50 + 0.10, rel_tol=0.0, abs_tol=1e-12)


def test_every_versioned_price_matches_the_official_list() -> None:
    content = yaml.safe_load((ROOT / "configs/pricing.yaml").read_text(encoding="utf-8"))

    assert content == {
        "models": {
            "claude-haiku-5-5": {
                "input_per_mtok": 0.10,
                "output_per_mtok": 0.50,
                "cache_write_per_mtok": 0.125,
                "cache_read_per_mtok": 0.01,
                "long_context_threshold_tokens": 100_000,
                "long_context_input_per_mtok": 0.50,
                "long_context_output_per_mtok": 2.50,
            },
            "claude-sonnet-5-6": {
                "input_per_mtok": 2.00,
                "output_per_mtok": 10.00,
                "cache_write_per_mtok": 2.50,
                "cache_read_per_mtok": 0.10,
            },
        }
    }


def test_unknown_model_raises_pricing_error() -> None:
    table = load_pricing(ROOT / "configs/pricing.yaml")

    with pytest.raises(PricingError, match="claude-unknown"):
        table.calculate_cost("claude-unknown", TokenUsage(input_tokens=10, output_tokens=10))


def test_missing_or_unreadable_pricing_file_raises(tmp_path: Path) -> None:
    missing = tmp_path / "missing.yaml"
    with pytest.raises(PricingError, match="missing.yaml"):
        load_pricing(missing)

    bad_bytes = tmp_path / "bad.yaml"
    bad_bytes.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(PricingError, match="bad.yaml"):
        load_pricing(bad_bytes)


_BASE_MODEL = (
    "models:\n"
    "  m:\n"
    "    input_per_mtok: 0.1\n"
    "    output_per_mtok: 1.0\n"
    "    cache_write_per_mtok: 0.1\n"
    "    cache_read_per_mtok: 0.01\n"
)


@pytest.mark.parametrize(
    "content",
    [
        f"- {SENTINEL}\n",
        f"models: [{SENTINEL}\n",
        "models: {}\n",
        _BASE_MODEL.replace("0.1\n", "-0.1\n", 1),
        _BASE_MODEL.replace("0.1\n", ".nan\n", 1),
        f"{_BASE_MODEL}    extra: {SENTINEL}\n",
        f"{_BASE_MODEL}    long_context_threshold_tokens: 100000\n",
        (
            f"{_BASE_MODEL}"
            "    long_context_threshold_tokens: true\n"
            "    long_context_input_per_mtok: 0.5\n"
            "    long_context_output_per_mtok: 2.5\n"
        ),
        (
            f"{_BASE_MODEL.replace('input_per_mtok: 0.1', 'input_per_mtok: 0.0')}"
            "    long_context_threshold_tokens: 100000\n"
            "    long_context_input_per_mtok: 0.5\n"
            "    long_context_output_per_mtok: 2.5\n"
        ),
    ],
)
def test_invalid_pricing_yaml_raises_without_leaking_values(tmp_path: Path, content: str) -> None:
    path = tmp_path / "pricing.yaml"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(PricingError) as caught:
        load_pricing(path)

    message = str(caught.value)
    assert "pricing.yaml" in message
    assert SENTINEL not in message
    assert caught.value.__cause__ is None

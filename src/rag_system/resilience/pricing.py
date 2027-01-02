"""Validated model pricing table and deterministic cost calculation (S1.2, S3.1)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Self

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator
from pydantic_core import PydanticCustomError

from rag_system.domain.errors import PricingError
from rag_system.domain.models import TokenUsage

_TOKENS_PER_MILLION = 1_000_000.0


def _reject_boolean(value: object) -> object:
    if isinstance(value, bool):
        raise PydanticCustomError("boolean", "Input should not be a boolean")
    return value


type _PositiveInt = Annotated[int, BeforeValidator(_reject_boolean)]
type _NonNegativeFloat = Annotated[float, BeforeValidator(_reject_boolean)]


class _ModelPricingSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    input_per_mtok: _NonNegativeFloat = Field(ge=0.0, allow_inf_nan=False)
    output_per_mtok: _NonNegativeFloat = Field(ge=0.0, allow_inf_nan=False)
    cache_write_per_mtok: _NonNegativeFloat = Field(ge=0.0, allow_inf_nan=False)
    cache_read_per_mtok: _NonNegativeFloat = Field(ge=0.0, allow_inf_nan=False)
    long_context_threshold_tokens: _PositiveInt | None = Field(default=None, ge=1)
    long_context_input_per_mtok: _NonNegativeFloat | None = Field(
        default=None, ge=0.0, allow_inf_nan=False
    )
    long_context_output_per_mtok: _NonNegativeFloat | None = Field(
        default=None, ge=0.0, allow_inf_nan=False
    )

    @model_validator(mode="after")
    def _check_long_context(self) -> Self:
        fields = (
            self.long_context_threshold_tokens,
            self.long_context_input_per_mtok,
            self.long_context_output_per_mtok,
        )
        present = sum(item is not None for item in fields)
        if present not in (0, 3):
            raise PydanticCustomError(
                "long_context_partial",
                "All three long_context_* fields must be set together",
            )
        if present == 3 and self.input_per_mtok <= 0.0:
            raise PydanticCustomError(
                "long_context_zero_base",
                "input_per_mtok must be > 0 when long-context pricing is configured",
            )
        return self


class _PricingFileSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    models: dict[str, _ModelPricingSchema] = Field(min_length=1)


@dataclass(frozen=True)
class ModelPricing:
    """Immutable per-MTok pricing for one model."""

    input_per_mtok: float
    output_per_mtok: float
    cache_write_per_mtok: float
    cache_read_per_mtok: float
    long_context_threshold_tokens: int | None = None
    long_context_input_per_mtok: float | None = None
    long_context_output_per_mtok: float | None = None


@dataclass(frozen=True)
class PricingTable:
    """Immutable model pricing table supporting tiered long-context and cache rates."""

    models: Mapping[str, ModelPricing]

    def has_model(self, model: str) -> bool:
        return model in self.models

    def calculate_cost(self, model: str, usage: TokenUsage) -> float:
        pricing = self.models.get(model)
        if pricing is None:
            raise PricingError(f"unknown model in pricing table: {model}")

        total_input = (
            usage.input_tokens + usage.cache_creation_input_tokens + usage.cache_read_input_tokens
        )
        if (
            pricing.long_context_threshold_tokens is not None
            and pricing.long_context_input_per_mtok is not None
            and pricing.long_context_output_per_mtok is not None
            and total_input > pricing.long_context_threshold_tokens
        ):
            in_rate = pricing.long_context_input_per_mtok
            out_rate = pricing.long_context_output_per_mtok
            ratio = pricing.long_context_input_per_mtok / pricing.input_per_mtok
            cw_rate = pricing.cache_write_per_mtok * ratio
            cr_rate = pricing.cache_read_per_mtok * ratio
        else:
            in_rate = pricing.input_per_mtok
            out_rate = pricing.output_per_mtok
            cw_rate = pricing.cache_write_per_mtok
            cr_rate = pricing.cache_read_per_mtok

        return (
            usage.input_tokens * in_rate
            + usage.output_tokens * out_rate
            + usage.cache_creation_input_tokens * cw_rate
            + usage.cache_read_input_tokens * cr_rate
        ) / _TOKENS_PER_MILLION


def load_pricing(path: Path | str) -> PricingTable:
    """Load and validate a YAML pricing table without leaking rejected values."""
    file_path = Path(path)
    problem: str | None = None
    content: object = None
    try:
        raw_text = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        problem = f"cannot be read ({type(error).__name__})"
    else:
        try:
            content = yaml.load(raw_text, Loader=yaml.CSafeLoader)
        except yaml.MarkedYAMLError as error:
            mark = error.problem_mark
            problem = "malformed YAML" + (f" at line {mark.line + 1}" if mark else "")
        except (yaml.YAMLError, ValueError):
            problem = "malformed YAML"
        else:
            if not isinstance(content, dict):
                problem = "the top level must be a mapping"

    if problem is not None:
        raise PricingError(f"{file_path}: {problem}")

    errors: list[str] = []
    try:
        parsed = _PricingFileSchema.model_validate(content)
    except ValidationError as error:
        for item in error.errors(include_url=False, include_context=False, include_input=False):
            loc = ".".join(str(part) for part in item["loc"])
            errors.append(f"{loc}: {item['msg']}" if loc else item["msg"])
    else:
        models = {
            name: ModelPricing(
                input_per_mtok=entry.input_per_mtok,
                output_per_mtok=entry.output_per_mtok,
                cache_write_per_mtok=entry.cache_write_per_mtok,
                cache_read_per_mtok=entry.cache_read_per_mtok,
                long_context_threshold_tokens=entry.long_context_threshold_tokens,
                long_context_input_per_mtok=entry.long_context_input_per_mtok,
                long_context_output_per_mtok=entry.long_context_output_per_mtok,
            )
            for name, entry in parsed.models.items()
        }
        return PricingTable(models=MappingProxyType(models))

    raise PricingError(f"{file_path}: {'; '.join(errors)}")

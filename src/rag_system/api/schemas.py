"""Request and response bodies of the service. Every request body forbids unknown fields."""

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, WithJsonSchema
from pydantic_core import PydanticCustomError

from rag_system.application.ingestion import IngestionError, IngestionState
from rag_system.domain.models import Role

_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _parse_iso_date(value: object) -> date:
    """Accept only `YYYY-MM-DD`. By default, a number or a date with a time is also a date."""
    if isinstance(value, str) and _ISO_DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise PydanticCustomError("date_format", "expected YYYY-MM-DD")


# `None` is only the value of an absent field: an explicit `null` is invalid.
type OptionalIsoDate = Annotated[
    date | None,
    BeforeValidator(_parse_iso_date),
    WithJsonSchema({"type": "string", "format": "date"}),
]


def _drop_default(schema: dict[str, Any]) -> None:
    schema.pop("default", None)


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(repr=False)
    as_of_date: OptionalIsoDate = Field(default=None, json_schema_extra=_drop_default)


class CitationResponse(BaseModel):
    chunk_id: UUID
    doc_id: str
    section: str
    cited_text: str = Field(repr=False)


class QueryResponse(BaseModel):
    """An answer or an abstention. A value that does not exist is `null`, and never zero."""

    answer: str = Field(repr=False)
    abstained: bool
    citations: list[CitationResponse]
    role: Role
    model: str
    prompt_version: str
    language: Literal["es", "en"]
    cost_usd: float
    input_tokens: int | None
    output_tokens: int | None
    retrieval_ms: float
    generation_ms: float | None
    degraded: bool
    cached: bool
    request_id: str


class ContractCoverageResponse(BaseModel):
    """How many contracts have each field that is extracted from their text."""

    model_config = ConfigDict(from_attributes=True)

    total: int
    entity: int
    product: int
    contract_date: int


class IngestionReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    added: int
    updated: int
    removed: int
    unchanged: int
    chunks: int
    embedded: int
    contracts: ContractCoverageResponse
    index_version: str


class IngestionResponse(BaseModel):
    """`report` is only set after a success, and `error` only after a failure."""

    model_config = ConfigDict(from_attributes=True)

    state: IngestionState
    started_at: datetime | None
    finished_at: datetime | None
    report: IngestionReportResponse | None
    error: IngestionError | None


class BudgetResponse(BaseModel):
    """`remaining_usd` and `warning` include the reservations, and `spent_usd` does not."""

    spent_usd: float
    remaining_usd: float
    max_budget_usd: float
    max_cost_per_query_usd: float
    warn_threshold_ratio: float
    warning: bool
    call_count: int
    estimated_call_count: int
    reserved_usd: float
    reserved_call_count: int


class MetricsResponse(BaseModel):
    """The values of `rag stats --json`. A value without data is `null`."""

    requests: int
    retrieval_p50_ms: float | None
    retrieval_p95_ms: float | None
    generation_p50_ms: float | None
    generation_p95_ms: float | None
    mean_cost_usd: float | None
    total_cost_usd: float | None
    error_rate: float | None
    abstention_rate: float | None
    degraded_rate: float | None
    cache_hit_rate: float | None
    budget: BudgetResponse

"""Request and response bodies of the service. Every request body forbids unknown fields."""

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, WithJsonSchema
from pydantic_core import PydanticCustomError

from rag_system.application.ingestion import IngestionError, IngestionState
from rag_system.domain.models import AccessLevel, Role
from rag_system.observability.store import RunStatus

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


def _parse_flag(value: object) -> bool:
    """Accept only `true` and `false`. By default, `1`, `yes`, and `True` are also booleans."""
    if value not in ("true", "false"):
        raise PydanticCustomError("bool_format", "expected true or false")
    return value == "true"


# A query parameter that is `None` only if it is absent.
type Flag = Annotated[
    bool | None, BeforeValidator(_parse_flag), WithJsonSchema({"type": "boolean"})
]


def _drop_default(schema: dict[str, Any]) -> None:
    schema.pop("default", None)


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(repr=False)
    as_of_date: OptionalIsoDate = Field(default=None, json_schema_extra=_drop_default)


class IdentityResponse(BaseModel):
    """What a key may know about itself."""

    key_id: str
    client: str
    role: Role


class CitationResponse(BaseModel):
    chunk_id: UUID
    doc_id: str
    section: str
    cited_text: str = Field(repr=False)
    access_level: AccessLevel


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


class RunResponse(BaseModel):
    """An evaluation run. A judge model is `null` if that judge did not score the run."""

    run_id: str
    started_at: datetime
    status: RunStatus
    system: str
    split: str
    case_selection: str
    generation_model: str
    routine_judge_model: str | None
    final_judge_model: str | None


class RunPageResponse(BaseModel):
    items: list[RunResponse]
    next_cursor: str | None


class RatioResponse(BaseModel):
    count: int
    total: int
    value: float | None


class JudgeMeanResponse(BaseModel):
    """`complete` is `false` if the judge failed to score too many of the eligible cases."""

    mean: float | None
    scored: int
    eligible: int
    complete: bool


class RetrievalMeansResponse(BaseModel):
    case_count: int
    recall: float | None
    precision: float | None
    hit_rate: float | None
    mrr: float | None
    ndcg: float | None
    recall_gap: float | None


class LatencyResponse(BaseModel):
    p50_ms: float | None
    p95_ms: float | None


class RoleTokensResponse(BaseModel):
    calls: int
    estimated_calls: int
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int


class RunMetricsResponse(BaseModel):
    """The aggregates of a run, as in the report files.

    `judges` maps a model, a metric, and a language or `all`.
    """

    case_count: int
    retrieval: RetrievalMeansResponse | None
    judges: dict[str, dict[str, dict[str, JudgeMeanResponse]]]
    correctness_when_answered: dict[str, JudgeMeanResponse]
    correct_abstentions: RatioResponse
    false_abstentions: RatioResponse
    unauthorized_count: int
    valid_citations: RatioResponse
    rejected_citations: int
    errors: RatioResponse
    retrieval_latency: LatencyResponse
    generation_latency: LatencyResponse
    total_latency: LatencyResponse
    mean_generation_cost_usd: float | None
    mean_generation_cost_without_first_usd: float | None
    generation_cost_usd: float
    estimated_generation_cost_usd: float
    judge_cost_usd: float
    estimated_judge_cost_usd: float
    tokens_by_role: dict[str, RoleTokensResponse]


class RunDetailResponse(RunResponse):
    """`metrics` is `null` for a run that did not finish."""

    metrics: RunMetricsResponse | None


class TraceResponse(BaseModel):
    """A stored request, without its text. A value that does not exist is `null`."""

    trace_id: int
    created_at: datetime
    role: Role
    language: Literal["es", "en"]
    model: str
    prompt_version: str
    error_type: str | None
    abstained: bool | None
    degraded: bool | None
    cached: bool | None
    retrieved_count: int | None
    citation_count: int | None
    input_tokens: int | None
    output_tokens: int | None
    cache_write_tokens: int | None
    cache_read_tokens: int | None
    cost_usd: float | None
    retrieval_ms: float | None
    generation_ms: float | None


class TracePageResponse(BaseModel):
    items: list[TraceResponse]
    next_cursor: str | None

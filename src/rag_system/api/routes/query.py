"""`POST /v1/query`: answers of the shared pipeline, with a limited number at the same time."""

import asyncio
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from contextvars import copy_context
from datetime import date
from typing import cast

from fastapi import APIRouter, Request

from rag_system.api.errors import ApiError
from rag_system.api.middleware import ServiceRoute, request_context
from rag_system.api.openapi import ANY_ROLE_PROBLEMS, problem_responses
from rag_system.api.schemas import CitationResponse, QueryRequest, QueryResponse
from rag_system.application.query import (
    QUERY_ERRORS,
    QueryOutcome,
    QueryPipeline,
    failure_trace,
)
from rag_system.config import Settings
from rag_system.domain.errors import GuardrailError
from rag_system.domain.models import Role
from rag_system.generation.prompts import Language
from rag_system.ingestion.metadata import access_level_of
from rag_system.security.guardrails import sanitize_query

OVERLOADED_RETRY_SECONDS = 1.0

router = APIRouter(prefix="/v1", route_class=ServiceRoute)


class QueryService:
    """Runs each query in its own thread, and rejects the ones above the limit at once."""

    def __init__(self, settings: Settings, pipeline: QueryPipeline) -> None:
        self._settings = settings
        self._pipeline = pipeline
        self._slot_count = settings.api.max_concurrent_queries
        self._slots = threading.Semaphore(self._slot_count)

    async def answer(self, question: str, role: Role, as_of_date: date | None) -> QueryOutcome:
        return await self._run(lambda: self._answer(question, role, as_of_date))

    def wait(self, timeout_seconds: float) -> None:
        """Wait until no query runs, or until the timeout. New queries can be rejected."""
        deadline = time.monotonic() + timeout_seconds
        taken = 0
        while taken < self._slot_count and self._slots.acquire(
            timeout=max(0.0, deadline - time.monotonic())
        ):
            taken += 1
        if taken:
            self._slots.release(taken)

    async def _run[T](self, work: Callable[[], T]) -> T:
        """Run `work` in a thread that owns its slot, also if nobody waits for the result.

        A shared pool could drop work that did not start, and its slot with it.
        """
        if not self._slots.acquire(blocking=False):
            raise ApiError("overloaded", retry_after=OVERLOADED_RETRY_SECONDS)
        future: Future[T] = Future()
        # From here, the cancellation of the request cannot cancel the future.
        future.set_running_or_notify_cancel()

        def run() -> None:
            try:
                result = work()
            except BaseException as error:  # noqa: BLE001
                self._slots.release()
                future.set_exception(error)
            else:
                self._slots.release()
                future.set_result(result)

        # The context holds the request ID of the log lines.
        thread = threading.Thread(target=copy_context().run, args=(run,), name="rag-query")
        thread.daemon = True
        try:
            thread.start()
        except BaseException:
            self._slots.release()
            raise
        return await asyncio.wrap_future(future)

    def _answer(self, question: str, role: Role, as_of_date: date | None) -> QueryOutcome:
        """Answer and store the trace here, so that it does not depend on the client."""
        try:
            outcome = self._pipeline.answer(question, role, as_of_date=as_of_date)
        except (GuardrailError, *QUERY_ERRORS):
            raise  # An invalid question has no trace, and the pipeline stored the others.
        except Exception as error:
            max_chars = self._settings.security.max_query_chars
            cleaned = sanitize_query(question, max_chars=max_chars)
            self._pipeline.save_trace(failure_trace(self._settings, role, cleaned, error))
            raise
        self._pipeline.save_trace(outcome.trace)
        return outcome


@router.post(
    "/query",
    responses=problem_responses(
        *ANY_ROLE_PROBLEMS,
        "query_blocked",
        "unsupported_media_type",
        "generation_failed",
        "overloaded",
        "circuit_open",
        "budget_exhausted",
        "ledger_unavailable",
        "index_unavailable",
        "model_unavailable",
    ),
)
async def query(body: QueryRequest, request: Request) -> QueryResponse:
    """Answer a question with the documents that the role of the key can read."""
    context = request_context(request)
    assert context.role is not None  # The guard authenticated the request.
    service: QueryService = request.app.state.queries
    outcome = await service.answer(body.question, context.role, body.as_of_date)
    result = outcome.result
    usage = result.usage
    return QueryResponse(
        answer=result.answer,
        abstained=result.abstained,
        citations=[
            CitationResponse(
                chunk_id=citation.chunk_id,
                doc_id=citation.doc_id,
                section=citation.section,
                cited_text=citation.cited_text,
                # Cached answers do not have it, and it depends only on the path.
                access_level=access_level_of(citation.doc_id),
            )
            for citation in result.citations
        ],
        role=result.role,
        model=result.model,
        prompt_version=result.prompt_version,
        # A cached answer has no language, and its trace has the detected one.
        language=cast(Language, outcome.trace.language),
        cost_usd=result.cost_usd,
        input_tokens=usage.input_tokens if usage is not None else None,
        output_tokens=usage.output_tokens if usage is not None else None,
        retrieval_ms=result.retrieval_ms,
        generation_ms=result.generation_ms,
        degraded=result.degraded,
        cached=result.cached,
        request_id=context.request_id,
    )

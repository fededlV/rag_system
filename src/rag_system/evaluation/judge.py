"""LLM judge over the shared transport, and the only place that imports DeepEval (`ADR-0006`)."""

from __future__ import annotations

import contextlib
import importlib.metadata
import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, ValidationError

from rag_system.evaluation.judge_schema import to_output_schema
from rag_system.generation.anthropic_transport import AnthropicTransport

_ENVIRONMENT = {
    "DEEPEVAL_TELEMETRY_OPT_OUT": "1",
    "DEEPEVAL_DISABLE_DOTENV": "1",
    "DEEPEVAL_DISABLE_LEGACY_KEYFILE": "1",
    "DEEPEVAL_FILE_SYSTEM": "READ_ONLY",
}
_KNOWN_STOPS = frozenset({"refusal", "max_tokens", "schema_enforcement_failed"})


class JudgeError(Exception):
    """The judge gave no usable result. `error_type` is a static code that is safe to store."""

    def __init__(self, error_type: str) -> None:
        super().__init__(f"judge failure: {error_type}")
        self.error_type = error_type


class JudgeUnavailableError(Exception):
    """DeepEval is not installed, because it is only in the `eval` dependency group."""


@dataclass(frozen=True)
class DeepEval:
    """The DeepEval classes that the project uses."""

    base_model: Any
    faithfulness: Any
    answer_relevancy: Any
    g_eval: Any
    test_case: Any
    params: Any


@lru_cache(maxsize=1)
def load_deepeval() -> DeepEval:
    """Import DeepEval without telemetry, `.env` files, or credentials of its platform."""
    os.environ.update(_ENVIRONMENT)
    os.environ.pop("CONFIDENT_API_KEY", None)
    try:
        # It prints notices, and the standard output belongs to `rag eval --json`.
        with contextlib.redirect_stdout(sys.stderr):
            from deepeval.metrics import AnswerRelevancyMetric, FaithfulnessMetric, GEval
            from deepeval.models import DeepEvalBaseLLM
            from deepeval.test_case import LLMTestCase, SingleTurnParams
    except ImportError:
        raise JudgeUnavailableError(
            "the judge needs DeepEval; install it with `uv sync --group eval`"
        ) from None
    return DeepEval(
        base_model=DeepEvalBaseLLM,
        faithfulness=FaithfulnessMetric,
        answer_relevancy=AnswerRelevancyMetric,
        g_eval=GEval,
        test_case=LLMTestCase,
        params=SingleTurnParams,
    )


def deepeval_version() -> str:
    """Return the installed version without an import of the package."""
    try:
        return importlib.metadata.version("deepeval")
    except importlib.metadata.PackageNotFoundError:
        raise JudgeUnavailableError(
            "the judge needs DeepEval; install it with `uv sync --group eval`"
        ) from None


class AnthropicJudge:
    """Asks one model for a structured verdict."""

    def __init__(
        self,
        *,
        transport: AnthropicTransport,
        model: str,
        max_output_tokens: int,
        effort: str,
        max_cost_per_call_usd: float,
    ) -> None:
        self._transport = transport
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._effort = effort
        self._max_cost_per_call_usd = max_cost_per_call_usd

    @property
    def model(self) -> str:
        return self._model

    def complete(self, prompt: str, schema: type[BaseModel] | None) -> BaseModel:
        """Return the verdict, or raise `JudgeError`, `GenerationError`, or a budget error."""
        if schema is None:
            raise JudgeError("schema_required")
        try:
            output_schema = to_output_schema(schema)
        except ValueError:
            raise JudgeError("unsupported_schema") from None
        response = self._transport.send(
            {
                "model": self._model,
                "max_tokens": self._max_output_tokens,
                "output_config": {
                    "effort": self._effort,
                    "format": {"type": "json_schema", "schema": output_schema},
                },
                "messages": [{"role": "user", "content": prompt}],
            },
            max_cost_per_call_usd=self._max_cost_per_call_usd,
        )
        try:
            return schema.model_validate_json(_read_text(response.payload))
        except ValidationError:
            raise JudgeError("invalid_response") from None

    def as_deepeval_model(self) -> Any:
        """Return a `DeepEvalBaseLLM` that delegates to this judge."""
        judge = self
        base: Any = load_deepeval().base_model

        class _Model(base):  # type: ignore[misc]
            def load_model(self) -> AnthropicJudge:
                return judge

            def get_model_name(self) -> str:
                return judge.model

            def supports_log_probs(self) -> bool:
                return False

            def generate(self, prompt: str, schema: type[BaseModel] | None = None) -> BaseModel:
                try:
                    return judge.complete(prompt, schema)
                except TypeError:
                    # DeepEval would repeat the paid call without the schema.
                    raise JudgeError("adapter_error") from None

            async def a_generate(
                self, prompt: str, schema: type[BaseModel] | None = None
            ) -> BaseModel:
                return self.generate(prompt, schema)

        return _Model(judge.model)


def _read_text(payload: dict[str, Any]) -> str:
    stop_reason = payload.get("stop_reason")
    if stop_reason != "end_turn":
        raise JudgeError(stop_reason if stop_reason in _KNOWN_STOPS else "unexpected_stop")
    content = payload.get("content")
    blocks = content if isinstance(content, list) else []
    texts = [
        block.get("text")
        for block in blocks
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    if not texts or not all(isinstance(text, str) for text in texts):
        raise JudgeError("invalid_response")
    return "".join(str(text) for text in texts)

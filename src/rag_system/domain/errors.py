"""Errors that every layer can raise. Their messages are safe to print.

A message can name a document, a limit, or a key, and never quotes the corpus.
"""


class CorpusError(Exception):
    """The corpus breaks a rule that ingestion depends on."""


class VectorStoreError(Exception):
    """The vector store failed, or its content is not the expected one."""


class PricingError(Exception):
    """The pricing table is invalid or does not define the requested model."""


class BudgetExceededError(Exception):
    """A paid API call would exceed the configured per-query or total budget."""


class CostLedgerError(Exception):
    """The cost ledger cannot be read, parsed, or written safely."""


class GenerationError(Exception):
    """The language model call failed or returned an unusable response."""

    def __init__(self, message: str = "", *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RerankerError(Exception):
    """The reranker failed, timed out, or could not score the candidates."""


class CircuitOpenError(GenerationError):
    """The circuit breaker is open and rejected the external call fast."""

    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class GuardrailError(Exception):
    """A user query violated input sanitization, length, or prompt-injection guardrails."""


class InvalidQuestionError(GuardrailError):
    """The question is blank, too long, or not valid text. It is not a blocked injection."""


class RateLimitError(Exception):
    """The rate limiter rejected a request; wait before retrying."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class EvaluationStoreError(Exception):
    """The evaluation store cannot be opened, read, or written safely."""


class ApiKeyStoreError(Exception):
    """The API key file cannot be trusted, read, or written safely."""

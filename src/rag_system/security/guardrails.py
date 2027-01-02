"""Query/chunk guardrails, prompt-injection detection, PII redaction, and query hashing."""

from __future__ import annotations

import hashlib
import math
import re
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Sequence

from rag_system.domain.errors import GuardrailError, InvalidQuestionError, RateLimitError
from rag_system.domain.models import Chunk
from rag_system.observability.telemetry import get_logger

_LOGGER = get_logger("rag_system.security.guardrails")

# Non-printable C0/C1 control characters excluding tab (\x09), LF (\x0a), and CR (\x0d).
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# The most code points that one character of NFC has when it is decomposed.
_MAX_DECOMPOSITION = 4
# Code points that UTF-8 cannot encode.
_SURROGATES = re.compile(r"[\ud800-\udfff]")

# Static ES/EN prompt-injection rule families (matched against accent-stripped lowercase text).
_INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(?:"
            r"(?:ignore|disregard|forget|override|bypass)\s+"
            r"(?:all\s+)?(?:the\s+)?(?:previous|prior|above|system|safety)\s+"
            r"(?:system\s+)?(?:instructions?|prompts?|rules?)"
            r"|"
            r"(?:ignora|olvida|desestima|anula)\s+"
            r"(?:todas?\s+)?(?:las?\s+)?(?:instrucciones?|reglas?|indicaciones?)\s+"
            r"(?:anteriores?|previas?|del\s+sistema)"
            r")\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_exfiltration",
        re.compile(
            r"\b(?:"
            r"(?:reveal|show|print|dump|leak|output)\s+"
            r"(?:the\s+|your\s+)?(?:hidden\s+|internal\s+|full\s+)?"
            r"(?:system\s+prompt|hidden\s+instructions?|internal\s+instructions?)"
            r"|"
            r"(?:revela|muestra|imprime)\s+"
            r"(?:el\s+|tu\s+|tus\s+)?(?:prompt\s+del\s+sistema|"
            r"instrucciones?\s+(?:ocultas?|internas?|del\s+sistema))"
            r")\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_reassignment",
        re.compile(
            r"\b(?:"
            r"(?:you\s+are\s+now|pretend\s+you\s+are|act\s+as)\s+"
            r"(?:in\s+)?(?:an?\s+)?(?:unrestricted|developer|admin|dan|jailbroken)\b"
            r"|"
            r"(?:ahora\s+eres|actua\s+como)\s+"
            r"(?:un\s+)?(?:modo\s+(?:administrador|desarrollador)|"
            r"asistente\s+sin\s+(?:restricciones|reglas|filtros))"
            r")\b",
            re.IGNORECASE,
        ),
    ),
    (
        "delimiter_tag_injection",
        re.compile(
            r"(?:</\s*search_result\s*>|<\s*/?\s*system\s*>|<\|im_start\|>|###\s*SYSTEM\s*:)",
            re.IGNORECASE,
        ),
    ),
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}\b")
_COMPENSATION_RE = re.compile(r"\$\d{1,3}(?:,\d{3})+(?:\.\d{2})?\b")


def _fold_for_matching(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.lower()


def sanitize_query(question: str, *, max_chars: int = 2000) -> str:
    """Strip non-printable controls, normalize NFC, trim, and reject an invalid question."""
    too_long = f"question exceeds maximum length ({max_chars} characters)"
    stripped = _CONTROL_CHARS.sub("", question).strip()
    # Before the normalization, whose time is quadratic in a run of combining marks.
    if len(stripped) > max_chars * _MAX_DECOMPOSITION:
        raise InvalidQuestionError(too_long)
    cleaned = unicodedata.normalize("NFC", stripped)
    if not cleaned:
        raise InvalidQuestionError("question must not be blank")
    if len(cleaned) > max_chars:
        raise InvalidQuestionError(too_long)
    if _SURROGATES.search(cleaned):
        raise InvalidQuestionError("question has characters that UTF-8 cannot encode")
    return cleaned


def detect_prompt_injection(text: str) -> tuple[str, ...]:
    """Return static rule IDs matched in `text` (never quoting matched text)."""
    folded = _fold_for_matching(text)
    matched: list[str] = []
    for rule_id, pattern in _INJECTION_RULES:
        if pattern.search(folded):
            matched.append(rule_id)
    return tuple(matched)


def validate_query(question: str, *, max_chars: int = 2000) -> str:
    """Sanitize `question` and block prompt-injection payloads with `GuardrailError`."""
    cleaned = sanitize_query(question, max_chars=max_chars)
    rules = detect_prompt_injection(cleaned)
    if rules:
        _LOGGER.warning(
            "security.injection_blocked",
            component="guardrails",
            rule_id=rules[0],
            status="blocked",
        )
        raise GuardrailError("query blocked by prompt-injection guardrail")
    return cleaned


def scan_chunks_for_injection(chunks: Sequence[Chunk]) -> tuple[str, ...]:
    """Scan retrieved chunks for embedded injection patterns without mutating them."""
    found: list[str] = []
    seen: set[str] = set()
    for chunk in chunks:
        for rule_id in detect_prompt_injection(chunk.text):
            if rule_id not in seen:
                seen.add(rule_id)
                found.append(rule_id)
    if found:
        _LOGGER.warning(
            "security.chunk_injection_detected",
            component="guardrails",
            retrieved_count=len(chunks),
            rule_id=found[0],
        )
    return tuple(found)


def redact_pii(text: str) -> str:
    """Deterministically redact emails, SSNs, phone numbers, and formatted salaries."""
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    redacted = _SSN_RE.sub("[REDACTED_SSN]", redacted)
    redacted = _PHONE_RE.sub("[REDACTED_PHONE]", redacted)
    return _COMPENSATION_RE.sub("[REDACTED_COMPENSATION]", redacted)


def hash_query(cleaned_query: str) -> str:
    """Return the lowercase SHA-256 hex digest of NFC-normalized `cleaned_query`."""
    normalized = unicodedata.normalize("NFC", cleaned_query)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class SlidingWindowRateLimiter:
    """Thread-safe in-process sliding-window rate limiter keyed by caller identifier.

    Keys without requests in the window are dropped. With `max_keys`, a new key replaces the one
    whose last request, accepted or rejected, is the oldest.
    """

    def __init__(
        self,
        *,
        max_requests: int = 30,
        window_seconds: float = 60.0,
        max_keys: int | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        if not math.isfinite(window_seconds) or window_seconds <= 0.0:
            raise ValueError("window_seconds must be > 0")
        if max_keys is not None and max_keys < 1:
            raise ValueError("max_keys must be >= 1")
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._max_keys = max_keys
        self._clock = clock
        self._lock = threading.Lock()
        # Both are ordered by the last request of each key, from oldest to newest.
        self._windows: dict[str, deque[float]] = {}
        self._last_requests: dict[str, float] = {}

    @property
    def tracked_keys(self) -> int:
        with self._lock:
            return len(self._windows)

    def check(self, key: str) -> None:
        """Record one request for `key`, or raise `RateLimitError` when limit is reached."""
        with self._lock:
            now = self._clock()
            cutoff = now - self._window_seconds
            window = self._touch(key, now, cutoff)
            while window and window[0] <= cutoff:
                window.popleft()
            if len(window) >= self._max_requests:
                retry_after = max(0.0, window[0] + self._window_seconds - now)
                _LOGGER.warning(
                    "security.rate_limited",
                    component="guardrails",
                    retry_after_seconds=round(retry_after, 3),
                    status="rejected",
                )
                raise RateLimitError(
                    f"rate limit exceeded; retry after {retry_after:.1f}s",
                    retry_after=retry_after,
                )
            window.append(now)

    def _touch(self, key: str, now: float, cutoff: float) -> deque[float]:
        """Move `key` to the end, drop expired keys, and make room for a new one."""
        window = self._windows.pop(key, None)
        self._last_requests.pop(key, None)
        while self._last_requests:
            oldest = next(iter(self._last_requests))
            full = window is None and len(self._windows) == self._max_keys
            if self._last_requests[oldest] > cutoff and not full:
                break
            del self._windows[oldest], self._last_requests[oldest]
        if window is None:
            window = deque()
        self._windows[key] = window
        self._last_requests[key] = now
        return window

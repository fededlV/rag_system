"""Role-partitioned SQLite response cache with TTL, LRU eviction, and `0o600` permissions."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import time
from collections.abc import Callable, Collection, Mapping
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

from rag_system.domain.models import CachedAnswer, Citation, RetrievalMode, Role
from rag_system.observability.telemetry import get_logger

_LOGGER = get_logger("rag_system.resilience.cache")

CACHE_SCHEMA_VERSION = "1"

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS response_cache (
    cache_key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    last_accessed_at REAL NOT NULL
)
"""
_CREATE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_response_cache_lru ON response_cache (last_accessed_at)
"""


def compute_index_state_hash(point_ids: Mapping[str, Collection[UUID]]) -> str:
    """Compute a deterministic SHA-256 hash over Qdrant `(doc_id, point_ids)` state."""
    canonical = sorted(
        (doc_id, sorted(str(uid) for uid in ids)) for doc_id, ids in point_ids.items()
    )
    raw = json.dumps(canonical, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_cache_key(
    *,
    query_hash: str,
    role: Role,
    model_id: str,
    prompt_version: str,
    prompt_sha256: str,
    index_state_hash: str,
    retrieval_mode: RetrievalMode,
    embedder_model: str,
    top_k: int,
    min_score: float,
    rrf_k: int,
    prefetch_limit: int,
    reranker_enabled: bool,
    reranker_model: str,
    reranker_candidates: int,
    reranker_min_score: float,
    as_of_date: date | None,
) -> str:
    """Compute a role-partitioned SHA-256 cache key across all answer-affecting parameters."""
    payload = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "query_hash": query_hash,
        "role": role.value,
        "model_id": model_id,
        "prompt_version": prompt_version,
        "prompt_sha256": prompt_sha256,
        "index_state_hash": index_state_hash,
        "retrieval_mode": retrieval_mode,
        "embedder_model": embedder_model,
        "top_k": top_k,
        "min_score": min_score,
        "rrf_k": rrf_k,
        "prefetch_limit": prefetch_limit,
        "reranker_enabled": reranker_enabled,
        "reranker_model": reranker_model,
        "reranker_candidates": reranker_candidates,
        "reranker_min_score": reranker_min_score,
        "as_of_date": as_of_date.isoformat() if as_of_date is not None else None,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()


class SqliteResponseCache:
    """Lazy-initialized local SQLite `ResponseCache` with `0o600` file permissions."""

    def __init__(
        self,
        path: Path | str,
        *,
        max_entries: int = 1000,
        clock: Callable[[], float] = time.time,
        busy_timeout_seconds: float = 5.0,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        self._path = Path(path)
        self._max_entries = max_entries
        self._clock = clock
        self._busy_timeout_seconds = busy_timeout_seconds

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        self._create_file()
        mode = stat.S_IMODE(self._path.stat().st_mode)
        if mode != 0o600:
            os.chmod(self._path, 0o600)
        conn = sqlite3.connect(self._path, timeout=self._busy_timeout_seconds)
        try:
            conn.execute(_CREATE_TABLE_SQL)
            conn.execute(_CREATE_INDEX_SQL)
        except BaseException:
            conn.close()
            raise
        return conn

    def _create_file(self) -> None:
        """Create a missing file with its final mode, without opening it at its path.

        Closing any descriptor of a SQLite file drops the locks that this process holds on it,
        so only SQLite may open the file once another thread can see it.
        """
        if self._path.exists():
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        target = os.path.realpath(self._path)
        descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(target))
        os.close(descriptor)
        try:
            os.link(temporary, target)
        except FileExistsError:
            pass  # Another thread or process created it first.
        finally:
            os.unlink(temporary)

    def get(self, key: str) -> CachedAnswer | None:
        """Return a non-expired `CachedAnswer` for `key`, or `None` on miss/expiry/corruption."""
        now = self._clock()
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT payload_json, expires_at FROM response_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            payload_json, expires_at = row
            if not isinstance(expires_at, int | float) or now >= float(expires_at):
                conn.execute("DELETE FROM response_cache WHERE cache_key = ?", (key,))
                conn.commit()
                return None
            try:
                answer = _deserialize(payload_json)
            except (ValueError, KeyError, TypeError, RecursionError) as error:
                _LOGGER.warning("cache.corrupt_entry", error_type=type(error).__name__)
                conn.execute("DELETE FROM response_cache WHERE cache_key = ?", (key,))
                conn.commit()
                return None
            conn.execute(
                "UPDATE response_cache SET last_accessed_at = ? WHERE cache_key = ?",
                (now, key),
            )
            conn.commit()
            return answer

    def set(self, key: str, value: CachedAnswer, *, ttl_seconds: int) -> None:
        """Purge expired entries, upsert `value`, and enforce `max_entries` LRU bound."""
        now = self._clock()
        expires_at = now + max(1, ttl_seconds)
        serialized = _serialize(value)
        with closing(self._connect()) as conn:
            conn.execute("DELETE FROM response_cache WHERE expires_at <= ?", (now,))
            conn.execute(
                """
                INSERT INTO response_cache (
                    cache_key, payload_json, created_at, expires_at, last_accessed_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at,
                    last_accessed_at = excluded.last_accessed_at
                """,
                (key, serialized, now, expires_at, now),
            )
            count_row = conn.execute("SELECT COUNT(*) FROM response_cache").fetchone()
            total = int(count_row[0]) if count_row is not None else 0
            overflow = total - self._max_entries
            if overflow > 0:
                conn.execute(
                    """
                    DELETE FROM response_cache
                    WHERE cache_key IN (
                        SELECT cache_key FROM response_cache
                        ORDER BY last_accessed_at ASC
                        LIMIT ?
                    )
                    """,
                    (overflow,),
                )
            conn.commit()

    def clear(self) -> int:
        """Delete all cached entries and return the number of rows removed."""
        with closing(self._connect()) as conn:
            cursor = conn.execute("DELETE FROM response_cache")
            conn.commit()
            return cursor.rowcount if cursor.rowcount >= 0 else 0


def _serialize(value: CachedAnswer) -> str:
    data = {
        "answer": value.answer,
        "abstained": value.abstained,
        "citations": [
            {
                "chunk_id": str(c.chunk_id),
                "doc_id": c.doc_id,
                "section": c.section,
                "cited_text": c.cited_text,
            }
            for c in value.citations
        ],
        "model": value.model,
        "prompt_version": value.prompt_version,
        "degraded": value.degraded,
    }
    return json.dumps(data, ensure_ascii=False, allow_nan=False)


def _deserialize(raw: Any) -> CachedAnswer:
    if not isinstance(raw, str):
        raise TypeError("payload_json must be str")
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise TypeError("cached payload must be a JSON object")
    answer = obj["answer"]
    abstained = obj["abstained"]
    model = obj["model"]
    prompt_version = obj["prompt_version"]
    degraded = obj["degraded"]
    raw_citations = obj["citations"]
    if (
        not isinstance(answer, str)
        or not isinstance(abstained, bool)
        or not isinstance(model, str)
        or not isinstance(prompt_version, str)
        or not isinstance(degraded, bool)
        or not isinstance(raw_citations, list)
    ):
        raise TypeError("invalid field type in cached payload")
    citations: list[Citation] = []
    for item in raw_citations:
        if not isinstance(item, dict):
            raise TypeError("citation entry must be a JSON object")
        citations.append(
            Citation(
                chunk_id=UUID(_require_str(item["chunk_id"])),
                doc_id=_require_str(item["doc_id"]),
                section=_require_str(item["section"]),
                cited_text=_require_str(item["cited_text"]),
            )
        )
    return CachedAnswer(
        answer=answer,
        abstained=abstained,
        citations=tuple(citations),
        model=model,
        prompt_version=prompt_version,
        degraded=degraded,
    )


def _require_str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("expected string")
    return value

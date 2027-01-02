"""Unit tests for role-partitioned SQLite response cache (S6.1, S6.2)."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import stat
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import StringIO
from pathlib import Path
from uuid import UUID

import pytest

from rag_system.domain.models import CachedAnswer, Citation, Role
from rag_system.observability.telemetry import configure_logging
from rag_system.resilience.cache import (
    SqliteResponseCache,
    build_cache_key,
    compute_index_state_hash,
)
from rag_system.security.guardrails import hash_query

QUERY_SENTINEL = "sentinel-raw-question-999"


def _base_key_kwargs() -> dict[str, object]:
    return {
        "query_hash": hash_query(QUERY_SENTINEL),
        "role": Role.VIEWER,
        "model_id": "claude-haiku-5-5",
        "prompt_version": "v1",
        "prompt_sha256": "a" * 64,
        "index_state_hash": "b" * 64,
        "retrieval_mode": "hybrid",
        "embedder_model": "Xenova/bge-m3@rev",
        "top_k": 5,
        "min_score": 0.66,
        "rrf_k": 60,
        "prefetch_limit": 20,
        "reranker_enabled": False,
        "reranker_model": "mmarco-minilm",
        "reranker_candidates": 15,
        "reranker_min_score": 0.50,
        "as_of_date": date(2026, 12, 29),
    }


def _sample_answer(text: str = "Grounded answer.") -> CachedAnswer:
    return CachedAnswer(
        answer=text,
        abstained=False,
        citations=(
            Citation(
                chunk_id=UUID(int=42),
                doc_id="products/Carllm.md",
                section="Pricing",
                cited_text="Basic tier is $1,000/mo.",
            ),
        ),
        model="claude-haiku-5-5",
        prompt_version="v1",
        degraded=False,
    )


def test_compute_index_state_hash_changes_on_any_point_change() -> None:
    p1 = {"a.md": frozenset({UUID(int=1), UUID(int=2)})}
    p2 = {"a.md": frozenset({UUID(int=2), UUID(int=1)})}
    p3 = {"a.md": frozenset({UUID(int=1), UUID(int=3)})}
    assert compute_index_state_hash(p1) == compute_index_state_hash(p2)
    assert len(compute_index_state_hash(p1)) == 64
    assert compute_index_state_hash(p1) != compute_index_state_hash(p3)


@pytest.mark.parametrize(
    ("field", "alt_value"),
    [
        ("query_hash", hash_query("other")),
        ("role", Role.SALES),
        ("model_id", "claude-sonnet-5-6"),
        ("prompt_version", "v2"),
        ("prompt_sha256", "c" * 64),
        ("index_state_hash", "d" * 64),
        ("retrieval_mode", "dense"),
        ("embedder_model", "intfloat/multilingual-e5-small@rev"),
        ("top_k", 10),
        ("min_score", 0.70),
        ("rrf_k", 30),
        ("prefetch_limit", 40),
        ("reranker_enabled", True),
        ("reranker_model", "other-reranker"),
        ("reranker_candidates", 25),
        ("reranker_min_score", 0.60),
        ("as_of_date", None),
    ],
)
def test_build_cache_key_sensitive_to_every_dimension(field: str, alt_value: object) -> None:
    base_kw = _base_key_kwargs()
    base = build_cache_key(**base_kw)  # type: ignore[arg-type]
    alt_kw = dict(base_kw)
    alt_kw[field] = alt_value
    alt = build_cache_key(**alt_kw)  # type: ignore[arg-type]
    assert len(base) == 64
    assert base != alt


def test_sqlite_cache_lazy_init_0600_perms_persistence_and_no_raw_query(tmp_path: Path) -> None:
    db_path = tmp_path / ".rag/response_cache.sqlite3"
    now = [1000.0]
    cache = SqliteResponseCache(db_path, max_entries=10, clock=lambda: now[0])
    # Lazy init: constructor must not touch filesystem.
    assert not db_path.exists()

    key = build_cache_key(**_base_key_kwargs())  # type: ignore[arg-type]
    ans = _sample_answer()
    cache.set(key, ans, ttl_seconds=60)

    assert db_path.exists()
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    assert QUERY_SENTINEL.encode("utf-8") not in db_path.read_bytes()

    # Cross-process / separate instance persistence + permission tightening.
    db_path.chmod(0o644)
    cache2 = SqliteResponseCache(db_path, max_entries=10, clock=lambda: now[0])
    assert cache2.get(key) == ans
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    # Clear removes all entries.
    assert cache2.clear() == 1
    assert cache2.get(key) is None


def test_sqlite_cache_ttl_purge_and_lru_eviction(tmp_path: Path) -> None:
    db_path = tmp_path / "cache.sqlite3"
    now = [100.0]
    cache = SqliteResponseCache(db_path, max_entries=2, clock=lambda: now[0])

    cache.set("k1", _sample_answer("a1"), ttl_seconds=10)
    now[0] += 1.0
    cache.set("k2", _sample_answer("a2"), ttl_seconds=100)
    # Access k1 so k2 is least recently accessed, then expire k1 and set k3 -> k1 purged globally.
    now[0] += 15.0  # t=116 -> k1 expired (expires_at=110), k2 still valid (expires_at=201)
    cache.set("k3", _sample_answer("a3"), ttl_seconds=100)
    assert cache.get("k1") is None
    assert cache.get("k2") is not None
    assert cache.get("k3") is not None

    # Touch k2 so k3 is oldest; adding k4 evicts k3 (max_entries=2).
    now[0] += 1.0
    assert cache.get("k2") is not None
    now[0] += 1.0
    cache.set("k4", _sample_answer("a4"), ttl_seconds=100)
    assert cache.get("k3") is None
    assert cache.get("k2") is not None
    assert cache.get("k4") is not None


def test_sqlite_cache_self_heals_corrupt_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buf = StringIO()
    configure_logging("DEBUG")
    handler = logging.getLogger().handlers[0]
    monkeypatch.setattr(handler, "stream", buf)

    db_path = tmp_path / "cache.sqlite3"
    cache = SqliteResponseCache(db_path, clock=lambda: 100.0)
    cache.set("good", _sample_answer(), ttl_seconds=60)

    # Inject a malformed JSON row directly into SQLite.
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO response_cache (cache_key, payload_json, created_at, expires_at, "
            "last_accessed_at) VALUES (?, ?, ?, ?, ?)",
            ("bad_json", "{not-json", 100.0, 200.0, 100.0),
        )
        conn.execute(
            "INSERT INTO response_cache (cache_key, payload_json, created_at, expires_at, "
            "last_accessed_at) VALUES (?, ?, ?, ?, ?)",
            (
                "bad_uuid",
                '{"answer":"x","abstained":false,"citations":[{"chunk_id":"nope",'
                '"doc_id":"a","section":"s","cited_text":"t"}],"model":"m","prompt_version":"v1",'
                '"degraded":false}',
                100.0,
                200.0,
                100.0,
            ),
        )
        conn.execute(
            "INSERT INTO response_cache (cache_key, payload_json, created_at, expires_at, "
            "last_accessed_at) VALUES (?, ?, ?, ?, ?)",
            (
                "non_str_chunk_id",
                '{"answer":"x","abstained":false,"citations":[{"chunk_id":123,'
                '"doc_id":"a","section":"s","cited_text":"t"}],"model":"m","prompt_version":"v1",'
                '"degraded":false}',
                100.0,
                200.0,
                100.0,
            ),
        )
        conn.execute(
            "INSERT INTO response_cache (cache_key, payload_json, created_at, expires_at, "
            "last_accessed_at) VALUES (?, ?, ?, ?, ?)",
            ("missing_field", '{"answer":"x"}', 100.0, 200.0, 100.0),
        )
        conn.execute(
            "INSERT INTO response_cache (cache_key, payload_json, created_at, expires_at, "
            "last_accessed_at) VALUES (?, ?, ?, ?, ?)",
            (
                "wrong_type",
                '{"answer":99,"abstained":false,"citations":[],"model":"m",'
                '"prompt_version":"v1","degraded":false}',
                100.0,
                200.0,
                100.0,
            ),
        )

    assert cache.get("bad_json") is None
    assert cache.get("bad_uuid") is None
    assert cache.get("non_str_chunk_id") is None
    assert cache.get("missing_field") is None
    assert cache.get("wrong_type") is None
    assert "cache.corrupt_entry" in buf.getvalue()
    assert cache.get("good") is not None


def test_sqlite_cache_get_deletes_expired_row_without_intervening_set(tmp_path: Path) -> None:
    db_path = tmp_path / "expiry.sqlite3"
    now = [100.0]
    cache = SqliteResponseCache(db_path, clock=lambda: now[0])
    cache.set("k_exp", _sample_answer("a1"), ttl_seconds=10)

    # Just before expiry -> hit.
    now[0] = 109.9
    assert cache.get("k_exp") is not None

    # Exactly at expires_at (110.0) with no intervening set() -> miss and row deleted.
    now[0] = 110.0
    assert cache.get("k_exp") is None
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM response_cache WHERE cache_key = 'k_exp'"
        ).fetchone()
    assert row == (0,)


_TAKE_LOCK = """
import sqlite3, sys
connection = sqlite3.connect(sys.argv[1], timeout=0.05, isolation_level=None)
try:
    connection.execute("BEGIN IMMEDIATE")
except sqlite3.OperationalError:
    sys.exit(0)
sys.exit("the lock was free")
"""


def test_using_the_cache_keeps_the_locks_of_another_thread(tmp_path: Path) -> None:
    path = tmp_path / "cache.sqlite3"
    SqliteResponseCache(path).set("key", _sample_answer(), ttl_seconds=60)

    def use_cache() -> None:
        with contextlib.suppress(sqlite3.OperationalError):  # The other thread has the lock.
            SqliteResponseCache(path, busy_timeout_seconds=0.05).get("key")

    with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("UPDATE response_cache SET created_at = 1")
        thread = threading.Thread(target=use_cache)
        thread.start()
        thread.join()

        second = subprocess.run(  # noqa: S603 - a fixed command
            [sys.executable, "-c", _TAKE_LOCK, str(path)], check=False
        )
        assert second.returncode == 0
        connection.execute("ROLLBACK")


def test_parallel_first_uses_create_one_private_cache(tmp_path: Path) -> None:
    path = tmp_path / "new" / "cache.sqlite3"
    start = threading.Barrier(8)

    def store(number: int) -> None:
        start.wait()
        SqliteResponseCache(path).set(str(number), _sample_answer(), ttl_seconds=60)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(store, range(8)))

    cache = SqliteResponseCache(path)
    assert all(cache.get(str(number)) is not None for number in range(8))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [item.name for item in path.parent.iterdir()] == [path.name]

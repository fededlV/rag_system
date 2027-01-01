"""Unit tests for the API key store (S2.1, S2.2, S2.4)."""

import hashlib
import json
import multiprocessing
import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from rag_system.domain.models import Role
from rag_system.security.api_keys import ApiKeyStore

KEY_FORMAT = re.compile(r"rag_([0-9a-f]{8})_[A-Za-z0-9_-]{43}")
FIELDS = {"key_id", "client", "role", "sha256", "created_at", "revoked_at"}


@pytest.fixture
def keys(tmp_path: Path) -> ApiKeyStore:
    return ApiKeyStore(tmp_path / "state/api_keys.json")


def test_create_returns_the_key_and_stores_only_its_digest(keys: ApiKeyStore) -> None:
    key = keys.create("web-app", Role.SALES)

    match = KEY_FORMAT.fullmatch(key)
    assert match is not None
    text = keys.path.read_text(encoding="utf-8")
    [stored] = json.loads(text)
    assert set(stored) == FIELDS
    assert stored["key_id"] == match[1]
    assert (stored["client"], stored["role"]) == ("web-app", "sales")
    assert stored["sha256"] == hashlib.sha256(key.encode()).hexdigest()
    assert stored["revoked_at"] is None
    assert key.removeprefix(f"rag_{match[1]}_") not in text
    [loaded] = keys.load()
    assert loaded.role is Role.SALES
    assert loaded.active
    assert loaded.created_at.tzinfo is not None
    assert loaded.sha256 not in repr(loaded)


def test_the_file_is_private_and_leaves_no_temporary_file(keys: ApiKeyStore) -> None:
    previous = os.umask(0)
    try:
        keys.create("first", Role.VIEWER)
        keys.create("second", Role.VIEWER)
    finally:
        os.umask(previous)

    files = {path.name: stat.S_IMODE(path.stat().st_mode) for path in keys.path.parent.iterdir()}
    assert files == {"api_keys.json": 0o600, "api_keys.json.lock": 0o600}


@pytest.mark.parametrize("client", ["a", "0", "a-", "a" * 40])
def test_valid_client_names(keys: ApiKeyStore, client: str) -> None:
    keys.create(client, Role.VIEWER)
    assert [key.client for key in keys.load()] == [client]


@pytest.mark.parametrize("client", ["", "-a", "A", "a b", "a_b", "á", "a\n", "a" * 41])
def test_an_invalid_client_name_creates_nothing(keys: ApiKeyStore, client: str) -> None:
    with pytest.raises(ValueError, match="client name"):
        keys.create(client, Role.VIEWER)
    assert not keys.path.parent.exists()


def test_a_repeated_id_is_generated_again(
    keys: ApiKeyStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = iter(["0000000a", "0000000a", "0000000a", "0000000b"])
    monkeypatch.setattr("rag_system.security.api_keys.secrets.token_hex", lambda size: next(ids))

    keys.create("first", Role.VIEWER)
    keys.revoke("0000000a")
    keys.create("second", Role.VIEWER)

    assert [key.key_id for key in keys.load()] == ["0000000a", "0000000b"]


def test_revocation_is_permanent_and_idempotent(keys: ApiKeyStore) -> None:
    keys.create("first", Role.VIEWER)
    keys.create("second", Role.ADMIN)
    first, second = keys.load()

    assert keys.revoke(first.key_id)
    after = keys.path.read_bytes()
    revoked, untouched = keys.load()
    assert revoked.revoked_at is not None
    assert not revoked.active
    assert untouched == second

    assert keys.revoke(first.key_id)
    assert keys.path.read_bytes() == after


def test_an_unknown_id_is_not_revoked(keys: ApiKeyStore) -> None:
    assert not keys.revoke("0123abcd")
    assert not keys.path.exists()
    keys.create("web", Role.VIEWER)
    before = keys.path.read_bytes()
    assert not keys.revoke("unknown")
    assert keys.path.read_bytes() == before


def test_a_missing_file_has_no_keys_and_is_not_created(keys: ApiKeyStore) -> None:
    assert keys.load() == ()
    assert not keys.path.parent.exists()


def _create_many(path: Path, prefix: str, count: int) -> None:
    store = ApiKeyStore(path)
    for number in range(count):
        store.create(f"{prefix}-{number}", Role.VIEWER)


def test_concurrent_threads_lose_no_entry(keys: ApiKeyStore) -> None:
    keys.create("old", Role.ADMIN)
    [old] = keys.load()
    with ThreadPoolExecutor(8) as pool:
        created = [pool.submit(_create_many, keys.path, f"t{n}", 5) for n in range(8)]
        revoked = pool.submit(ApiKeyStore(keys.path).revoke, old.key_id)
        for future in created:
            future.result()
        assert revoked.result()

    loaded = keys.load()
    assert len(loaded) == 41
    assert [key.client for key in loaded if not key.active] == ["old"]


def test_concurrent_processes_lose_no_entry(keys: ApiKeyStore) -> None:
    context = multiprocessing.get_context("spawn")
    workers = [
        context.Process(target=_create_many, args=(keys.path, f"p{n}", 10)) for n in range(3)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert [worker.exitcode for worker in workers] == [0, 0, 0]
    assert len({key.client for key in keys.load()}) == 30

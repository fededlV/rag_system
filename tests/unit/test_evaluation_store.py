"""Creation, ownership, and run identity of the evaluation store (S5.1 to S5.3)."""

import dataclasses
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from rag_system.domain.errors import EvaluationStoreError
from rag_system.observability.store import EvaluationStore, RunIdentity

IDENTITY = RunIdentity(
    system="rag",
    split="report",
    case_selection="all",
    case_ids_sha256="c" * 64,
    judge="routine",
    generation_model="claude-haiku-5-5",
    generation_max_output_tokens=1024,
    routine_judge_model="claude-haiku-5-5",
    final_judge_model=None,
    judge_max_output_tokens=4096,
    judge_effort="low",
    judge_steps_sha256="d" * 64,
    prompt_version="v1",
    prompt_sha256="e" * 64,
    dataset_sha256="f" * 64,
    corpus_sha256="0" * 64,
    index_state_hash="1" * 64,
    retrieval_settings='{"top_k": 5}',
    role_prefix_tokens=None,
    pricing_sha256="2" * 64,
    deepeval_version="4.3.7",
)


def make_store(tmp_path: Path) -> EvaluationStore:
    return EvaluationStore(tmp_path / "data" / "eval.sqlite3")


def test_first_write_creates_a_private_versioned_database(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    assert not store.exists()

    store.prepare()
    store.prepare()

    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    with closing(sqlite3.connect(store.path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (1,)
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        assert {name for (name,) in tables} == {
            "runs",
            "paid_calls",
            "case_results",
            "judge_scores",
            "traces",
        }


def test_wide_permissions_of_an_existing_store_are_corrected(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.prepare()
    store.path.chmod(0o644)

    store.prepare()

    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def test_store_from_before_the_application_id_is_accepted(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_run("run-1", IDENTITY, git_commit=None, git_dirty=False)
    with closing(sqlite3.connect(store.path)) as connection:
        connection.execute("PRAGMA application_id = 0")

    run = store.get_run("run-1")
    store.prepare()

    assert run is not None
    assert run.identity == IDENTITY
    with closing(sqlite3.connect(store.path)) as connection:
        assert connection.execute("PRAGMA application_id").fetchone() == (0x52414745,)


def write_foreign(path: Path, kind: str) -> None:
    path.parent.mkdir()
    if kind == "not a database":
        path.write_bytes(b"plain text, long enough to be read as a header" * 40)
        return
    with closing(sqlite3.connect(path)) as connection:
        if kind == "tables of another application":
            connection.execute("CREATE TABLE response_cache (cache_key TEXT)")
        elif kind == "another application with the same version":
            connection.execute("CREATE TABLE runs (run_id TEXT)")
            connection.execute("PRAGMA user_version = 1")
        elif kind == "empty file of another application":
            connection.execute("PRAGMA application_id = 7")
        else:
            connection.execute("PRAGMA user_version = 2")
        connection.commit()


@pytest.mark.parametrize(
    "kind",
    [
        "not a database",
        "tables of another application",
        "another application with the same version",
        "empty file of another application",
        "another version",
    ],
)
def test_foreign_file_is_rejected_and_not_modified(tmp_path: Path, kind: str) -> None:
    store = make_store(tmp_path)
    write_foreign(store.path, kind)
    store.path.chmod(0o640)
    before = store.path.read_bytes()

    with pytest.raises(EvaluationStoreError, match=r"eval\.sqlite3"):
        store.prepare()
    with pytest.raises(EvaluationStoreError):
        store.get_run("any")

    assert store.path.read_bytes() == before
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o640


def test_unusable_path_is_a_store_error(tmp_path: Path) -> None:
    (tmp_path / "data").write_text("a file, not a directory", encoding="utf-8")

    with pytest.raises(EvaluationStoreError, match="cannot use the evaluation store"):
        make_store(tmp_path).prepare()


def test_reading_never_creates_the_file(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    with pytest.raises(EvaluationStoreError):
        store.get_run("any")

    assert not store.exists()


def test_run_keeps_its_identity_and_status(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_run("run-1", IDENTITY, git_commit="abc", git_dirty=True)

    run = store.get_run("run-1")

    assert run is not None
    assert run.identity == IDENTITY
    assert (run.status, run.git_commit, run.git_dirty) == ("running", "abc", True)
    assert run.started_at.endswith("+00:00")
    assert store.get_run("run-2") is None

    store.set_status("run-1", "completed_with_errors")
    changed = store.get_run("run-1")
    assert changed is not None
    assert changed.status == "completed_with_errors"


def test_repeated_run_and_unknown_status_are_rejected(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_run("run-1", IDENTITY, git_commit=None, git_dirty=False)

    with pytest.raises(EvaluationStoreError):
        store.create_run("run-1", IDENTITY, git_commit=None, git_dirty=False)
    with pytest.raises(EvaluationStoreError):
        store.set_status("run-1", "other")  # type: ignore[arg-type]


def test_unreadable_identity_is_a_store_error(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_run("run-1", IDENTITY, git_commit=None, git_dirty=False)
    with closing(sqlite3.connect(store.path)) as connection:
        connection.execute("UPDATE runs SET identity = '{}'")
        connection.commit()

    with pytest.raises(EvaluationStoreError, match="stored run"):
        store.get_run("run-1")


@pytest.mark.parametrize("field", [item.name for item in dataclasses.fields(RunIdentity)])
def test_every_identity_field_is_compared(field: str) -> None:
    value: Any = 7 if isinstance(getattr(IDENTITY, field), int) else "changed"

    assert IDENTITY.differences(IDENTITY) == ()
    assert IDENTITY.differences(dataclasses.replace(IDENTITY, **{field: value})) == (field,)


def test_folder_that_cannot_be_searched_is_a_store_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: Path, **_: object) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "stat", fail)

    with pytest.raises(EvaluationStoreError, match="PermissionError"):
        make_store(tmp_path).exists()

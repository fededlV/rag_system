"""Loading the corpus from disk (S1)."""

import hashlib
import os
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from rag_system.domain.errors import CorpusError
from rag_system.evaluation.dataset import _index_corpus
from rag_system.ingestion.loader import load_corpus, parse_heading

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "knowledge-base"
SENTINEL = "sentinel-3f9a1c"
VALID = f"# Title\n\nBody {SENTINEL}\n"


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    folder = tmp_path / "corpus"
    (folder / "company").mkdir(parents=True)
    (folder / "company/valid.md").write_text(VALID, encoding="utf-8")
    return folder


def rejection(corpus: Path) -> str:
    with pytest.raises(CorpusError) as caught:
        load_corpus(corpus)
    assert SENTINEL not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    return str(caught.value)


def test_real_corpus_is_loaded_in_order() -> None:
    documents = load_corpus(CORPUS)

    assert len(documents) == 76
    doc_ids = [document.doc_id for document in documents]
    assert doc_ids == sorted(doc_ids)
    assert set(doc_ids) == set(_index_corpus(CORPUS))
    for document in documents:
        content = (CORPUS / document.doc_id).read_bytes()
        assert document.text.encode("utf-8") == content
        assert document.content_hash == hashlib.sha256(content).hexdigest()
    with pytest.raises(FrozenInstanceError):
        documents[0].doc_id = "other"  # type: ignore[misc]


def test_text_is_not_normalized_and_other_files_are_ignored(corpus: Path) -> None:
    (corpus / "company/windows.md").write_bytes(b"# Title\r\nBody\r\n")
    (corpus / "company/notes.txt").write_bytes(b"\xff")

    documents = load_corpus(corpus)

    assert [document.doc_id for document in documents] == ["company/valid.md", "company/windows.md"]
    assert documents[1].text == "# Title\r\nBody\r\n"


@pytest.mark.parametrize(
    ("content", "cause"),
    [
        (b"# Title\n\xff" + SENTINEL.encode(), "UTF-8"),
        (f"{SENTINEL}\n# Title\nBody\n".encode(), "start"),
        (f"\n# Title\n{SENTINEL}\n".encode(), "start"),
        (f"## Title\n{SENTINEL}\n".encode(), "start"),
        (f"\ufeff# Title\n{SENTINEL}\n".encode(), "start"),
        (b"", "start"),
        (f"# \n{SENTINEL}\n".encode(), "heading without text"),
        (f"# Title\n##\n{SENTINEL}\n".encode(), "heading without text"),
        (f"# Title\n###  \t\n{SENTINEL}\n".encode(), "heading without text"),
        (f"# {SENTINEL}\n\n## Other\n \n".encode(), "only headings"),
    ],
)
def test_invalid_document_is_named_with_its_cause(corpus: Path, content: bytes, cause: str) -> None:
    (corpus / "company/invalid.md").write_bytes(content)

    message = rejection(corpus)

    assert "company/invalid.md" in message
    assert cause in message
    assert "valid.md:" not in message.replace("invalid.md:", "")


def link_to_file(corpus: Path, outside: Path) -> str:
    (corpus / "company/link.md").symlink_to(outside / "secret.md")
    return "company/link.md"


def link_to_folder(corpus: Path, outside: Path) -> str:
    (corpus / "linked").symlink_to(outside, target_is_directory=True)
    return "linked"


def link_cycle(corpus: Path, outside: Path) -> str:
    (corpus / "company/cycle").symlink_to(corpus, target_is_directory=True)
    return "company/cycle"


def broken_link(corpus: Path, outside: Path) -> str:
    (corpus / "company/broken.txt").symlink_to(outside / "missing")
    return "company/broken.txt"


@pytest.mark.parametrize("create", [link_to_file, link_to_folder, link_cycle, broken_link])
def test_links_are_rejected_and_not_followed(
    corpus: Path, tmp_path: Path, create: Callable[[Path, Path], str]
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text(SENTINEL, encoding="utf-8")
    name = create(corpus, outside)

    message = rejection(corpus)

    assert f"{name}: symbolic link" in message
    assert "secret" not in message


def test_corpus_directory_must_exist_and_not_be_a_link_or_a_file(
    corpus: Path, tmp_path: Path
) -> None:
    link = tmp_path / "link"
    link.symlink_to(corpus, target_is_directory=True)

    assert "symbolic link" in rejection(link)
    assert "missing" in rejection(tmp_path / "missing")
    assert "valid.md" in rejection(corpus / "company/valid.md")


def test_corpus_without_documents_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("text", encoding="utf-8")

    assert "no `.md` file" in rejection(tmp_path)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_unreadable_entries_are_named(corpus: Path) -> None:
    file, folder = corpus / "company/closed.md", corpus / "closed"
    file.write_text(VALID, encoding="utf-8")
    folder.mkdir()
    file.chmod(0)
    folder.chmod(0)
    try:
        message = rejection(corpus)
    finally:
        folder.chmod(0o700)

    assert "company/closed.md: cannot be read" in message
    assert "closed: cannot be read" in message.replace("company/closed.md", "")


def test_entry_that_is_not_a_regular_file_is_rejected(corpus: Path) -> None:
    os.mkfifo(corpus / "company/pipe.md")

    assert "company/pipe.md: not a regular file" in rejection(corpus)


def test_name_that_is_not_utf8_is_rejected_with_a_printable_message(corpus: Path) -> None:
    name = os.fsencode(corpus / "company") + b"/caf\xe9.md"
    with open(name, "wb") as file:
        file.write(VALID.encode())

    message = rejection(corpus)

    assert "company/caf" in message
    message.encode("utf-8")


def test_every_problem_is_reported_at_once(corpus: Path) -> None:
    for name in ("b.md", "a.md"):
        (corpus / name).write_text("no title\n", encoding="utf-8")

    lines = rejection(corpus).splitlines()

    assert [line.partition(":")[0] for line in lines] == ["a.md", "b.md"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("# Title", (1, "Title")),
        ("## A # B  ", (2, "A # B")),
        ("###\tDeep\r", (3, "Deep")),
        ("##", (2, "")),
        ("#### Too deep", None),
        ("#Title", None),
        (" # Indented", None),
        ("Text # Title", None),
    ],
)
def test_headings(line: str, expected: tuple[int, str] | None) -> None:
    assert parse_heading(line) == expected

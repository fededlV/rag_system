"""Splits a document into chunks that follow its sections.

Every chunk is a literal part of the document, so that a citation can quote it. Errors name the
document and the limit, and never the content.
"""

import hashlib
import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from uuid import NAMESPACE_URL, UUID, uuid5

from rag_system.domain.errors import CorpusError
from rag_system.domain.models import Chunk, Document, DocumentMetadata
from rag_system.domain.ports import Tokenizer
from rag_system.ingestion.loader import parse_heading

_WORD = re.compile(r"\s*\S+")
# These derive from the fingerprint, so they cannot be part of it.
_DERIVED_FIELDS = ("chunk_id", "fingerprint")


@dataclass(frozen=True)
class _Section:
    path: str
    text: str


@dataclass(frozen=True)
class _Unit:
    """A line, or a part of a line that is too long, with the whitespace before it."""

    separator: str
    text: str
    is_whole_line: bool


def chunk_document(
    document: Document,
    metadata: DocumentMetadata,
    tokenizer: Tokenizer,
    *,
    max_tokens: int,
    overlap_tokens: int,
    embedding_model: str,
    sparse_model: str,
) -> tuple[Chunk, ...]:
    """Return the chunks of the document with their identifiers."""
    texts = [
        (section.path, text)
        for section in _split_sections(document.text)
        for text in _split_by_size(
            section.text, document.doc_id, tokenizer, max_tokens, overlap_tokens
        )
    ]
    chunks = [
        Chunk(
            chunk_id=UUID(int=0),
            doc_id=document.doc_id,
            metadata=metadata,
            section=path,
            chunk_index=index,
            text=text,
            token_count=tokenizer.count(text),
            content_hash=document.content_hash,
            embedding_model=embedding_model,
            fingerprint="",
        )
        for index, (path, text) in enumerate(texts)
    ]
    fingerprint = _fingerprint(chunks, embedding_model, sparse_model)
    return tuple(
        replace(
            chunk,
            fingerprint=fingerprint,
            chunk_id=uuid5(
                NAMESPACE_URL, f"rag-system:{chunk.doc_id}:{fingerprint}:{chunk.chunk_index}"
            ),
        )
        for chunk in chunks
    )


def _fingerprint(chunks: Sequence[Chunk], embedding_model: str, sparse_model: str) -> str:
    """Hash everything that determines the points of a document."""
    content = {
        "dense": embedding_model,
        "sparse": sparse_model,
        "chunks": [
            {
                "indexed_text": chunk.indexed_text,
                "payload": {
                    key: value
                    for key, value in chunk.to_payload().items()
                    if key not in _DERIVED_FIELDS
                },
            }
            for chunk in chunks
        ],
    }
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode("utf-8")).hexdigest()


def _split_sections(text: str) -> list[_Section]:
    """Return the sections with a body. A heading without one joins the next, or the last."""
    sections: list[_Section] = []
    path: dict[int, str] = {}
    pending: list[str] = []
    has_body = False

    def close() -> None:
        nonlocal pending, has_body
        if has_body:
            names = [path[level] for level in sorted(path) if level > 1]
            sections.append(_Section(" > ".join(names) or path[1], "\n".join(pending)))
            pending, has_body = [], False

    for line in text.split("\n"):
        heading = parse_heading(line)
        if heading is not None:
            close()
            level, name = heading
            path = {other: title for other, title in path.items() if other < level}
            path[level] = name
        elif line.strip():
            has_body = True
        pending.append(line)
    close()
    if pending and sections:
        last = sections[-1]
        sections[-1] = replace(last, text="\n".join((last.text, *pending)))
    return sections


def _split_by_size(
    text: str, doc_id: str, tokenizer: Tokenizer, max_tokens: int, overlap_tokens: int
) -> Iterator[str]:
    current: list[_Unit] = []
    for unit in _split_units(text, doc_id, tokenizer, max_tokens):
        if current and tokenizer.count(_join([*current, unit])) > max_tokens:
            yield _join(current)
            current = _overlap(current, unit, tokenizer, max_tokens, overlap_tokens)
        current.append(unit)
    if current:
        yield _join(current)


def _split_units(text: str, doc_id: str, tokenizer: Tokenizer, max_tokens: int) -> Iterator[_Unit]:
    """Yield the lines that are not blank. A line over the limit is divided between words."""
    separator = ""
    for line in text.split("\n"):
        if not line.strip():
            separator += f"{line}\n"
            continue
        if tokenizer.count(line) <= max_tokens:
            yield _Unit(separator, line, is_whole_line=True)
            separator = "\n"
        else:
            for part in _split_line(line, doc_id, tokenizer, max_tokens):
                yield replace(part, separator=separator + part.separator)
                separator = ""
            # The words do not include the spaces at the end of the line.
            separator = line[len(line.rstrip()) :] + "\n"


def _split_line(line: str, doc_id: str, tokenizer: Tokenizer, max_tokens: int) -> Iterator[_Unit]:
    current = ""
    for word in _WORD.findall(line):
        if tokenizer.count(word) > max_tokens:
            raise CorpusError(f"{doc_id}: a word exceeds the limit of {max_tokens} tokens")
        if current and tokenizer.count(current + word) > max_tokens:
            yield _part(current)
            current = ""
        current += word
    yield _part(current)


def _part(text: str) -> _Unit:
    words = text.lstrip()
    return _Unit(text[: len(text) - len(words)], words, is_whole_line=False)


def _overlap(
    previous: Sequence[_Unit],
    following: _Unit,
    tokenizer: Tokenizer,
    max_tokens: int,
    overlap_tokens: int,
) -> list[_Unit]:
    """Return the longest run of final whole lines that fits, also together with the next one."""
    run: list[_Unit] = []
    for unit in reversed(previous):
        longer = [unit, *run]
        if (
            not unit.is_whole_line
            or tokenizer.count(_join(longer)) > overlap_tokens
            or tokenizer.count(_join([*longer, following])) > max_tokens
        ):
            break
        run = longer
    return run


def _join(units: Sequence[_Unit]) -> str:
    first, *others = units
    return first.text + "".join(unit.separator + unit.text for unit in others)

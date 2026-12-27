"""Splitting documents into chunks (S3.1, S3.2, S3.4, S3.6)."""

from dataclasses import replace
from datetime import date
from uuid import NAMESPACE_URL, uuid5

import pytest

from rag_system.domain.errors import CorpusError
from rag_system.domain.models import AccessLevel, Chunk, DocType, Document, DocumentMetadata
from rag_system.ingestion.chunker import chunk_document
from tests.fakes import FakeTokenizer

SENTINEL = "sentinel3f9a1c"
METADATA = DocumentMetadata(
    doc_type=DocType.CONTRACT,
    access_level=AccessLevel.SALES,
    entity="Acme",
    product="Carllm",
    contract_date=date(2025, 1, 2),
)


def split(
    text: str,
    max_tokens: int = 400,
    overlap_tokens: int = 0,
    metadata: DocumentMetadata = METADATA,
    embedding_model: str = "dense@1",
    sparse_model: str = "sparse",
    content_hash: str = "hash",
) -> tuple[Chunk, ...]:
    chunks = chunk_document(
        Document(doc_id="contracts/a.md", text=text, content_hash=content_hash),
        metadata,
        FakeTokenizer(),
        max_tokens=max_tokens,
        overlap_tokens=overlap_tokens,
        embedding_model=embedding_model,
        sparse_model=sparse_model,
    )
    for index, chunk in enumerate(chunks):
        assert chunk.text in text
        assert chunk.chunk_index == index
        assert chunk.token_count == FakeTokenizer().count(chunk.text) <= max_tokens
    return chunks


def sections(text: str) -> list[tuple[str, str]]:
    return [(chunk.section, chunk.text) for chunk in split(text)]


def test_each_section_is_a_chunk_with_its_path() -> None:
    text = (
        "# Doc\n\nIntro\n\n## Terms\nOne\n\n### Duration\nTwo\n### Payment\nThree\n"
        "## Renewal\nFour\n### Duration\nFive\n# Other\nSix\n### Deep\nSeven\n#### Body\n"
    )

    assert sections(text) == [
        ("Doc", "# Doc\n\nIntro"),
        ("Terms", "## Terms\nOne"),
        ("Terms > Duration", "### Duration\nTwo"),
        ("Terms > Payment", "### Payment\nThree"),
        ("Renewal", "## Renewal\nFour"),
        ("Renewal > Duration", "### Duration\nFive"),
        ("Other", "# Other\nSix"),
        ("Deep", "### Deep\nSeven\n#### Body"),
    ]


def test_heading_without_a_body_joins_the_next_section() -> None:
    text = "# HR Record\n\n# Ana\n\n## Summary\nOne\n## Pay\n\n### Base\nTwo\n"

    assert sections(text) == [
        ("Summary", "# HR Record\n\n# Ana\n\n## Summary\nOne"),
        ("Pay > Base", "## Pay\n\n### Base\nTwo"),
    ]


def test_final_headings_without_a_body_join_the_last_section() -> None:
    assert sections("# Doc\nOne\n\n## Notes\n\n### Empty\n") == [
        ("Doc", "# Doc\nOne\n\n## Notes\n\n### Empty")
    ]


def test_joined_heading_counts_for_the_size() -> None:
    chunks = split("# Doc\na b c\nd e f\n## Notes\n", max_tokens=8)

    assert [chunk.text for chunk in chunks] == ["# Doc\na b c\nd e f", "## Notes"]
    assert {chunk.section for chunk in chunks} == {"Doc"}


def test_long_section_is_divided_between_lines_with_overlap() -> None:
    text = "# Doc\na1 a2 a3\n\nb1 b2\nc1 c2\n  d1 d2 d3\ne1\n"

    assert [chunk.text for chunk in split(text, max_tokens=7, overlap_tokens=4)] == [
        "# Doc\na1 a2 a3\n\nb1 b2",
        "b1 b2\nc1 c2\n  d1 d2 d3",
        "  d1 d2 d3\ne1",
    ]


def test_overlap_leaves_room_for_a_new_line() -> None:
    # `b1 b2 b3` fits in the overlap, but not together with the next line.
    text = "# Doc\nb1 b2 b3\nc1 c2 c3 c4\n"

    assert [chunk.text for chunk in split(text, max_tokens=6, overlap_tokens=5)] == [
        "# Doc\nb1 b2 b3",
        "c1 c2 c3 c4",
    ]


def test_overlap_does_not_cross_sections() -> None:
    texts = [chunk.text for chunk in split("# Doc\none\n## Next\ntwo\n", overlap_tokens=300)]

    assert texts == ["# Doc\none", "## Next\ntwo"]


def test_long_line_is_divided_between_words() -> None:
    text = "# Doc\nw1 w2  w3 w4 w5 w6 w7  \nend\n"

    # The last part of the line is not a whole line, so it is not repeated as overlap.
    assert [chunk.text for chunk in split(text, max_tokens=3, overlap_tokens=2)] == [
        "# Doc",
        "w1 w2  w3",
        "w4 w5 w6",
        "w7  \nend",
    ]


def test_long_word_is_rejected_without_quoting_it() -> None:
    with pytest.raises(CorpusError) as caught:
        split(f"# Doc\nshort {SENTINEL}-{SENTINEL}-{SENTINEL}\n", max_tokens=4)

    message = str(caught.value)
    assert "contracts/a.md" in message
    assert "4" in message
    assert SENTINEL not in message


def test_same_input_gives_equal_chunks_with_unique_identifiers() -> None:
    text = "# Doc\none\n## Same\ntwo\n## Same\ntwo\n"

    first, second = split(text), split(text)

    assert first == second
    assert len({chunk.chunk_id for chunk in first}) == len(first) == 3
    for chunk in first:
        name = f"rag-system:contracts/a.md:{chunk.fingerprint}:{chunk.chunk_index}"
        assert chunk.chunk_id == uuid5(NAMESPACE_URL, name)


def test_fingerprint_covers_everything_that_determines_the_points() -> None:
    text = "# Doc\none two\nthree four\n"
    variants = [
        split(text),
        split(text.replace("one", "six")),
        split(text, max_tokens=4),
        split(text, content_hash="other"),
        split(text, embedding_model="dense@2"),
        split(text, sparse_model="sparse?k=2"),
        split(text, metadata=replace(METADATA, access_level=AccessLevel.PUBLIC)),
        split(text, metadata=replace(METADATA, contract_date=None)),
        split(text, metadata=replace(METADATA, entity=None)),
    ]

    for chunks in variants:
        assert len({chunk.fingerprint for chunk in chunks}) == 1
    assert len({chunks[0].fingerprint for chunks in variants}) == len(variants)

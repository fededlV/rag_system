"""Every search returns exactly what the role can read, on a real Qdrant (S5.3, S5.4, S5.5)."""

from collections import Counter
from pathlib import Path

import pytest
from qdrant_client import QdrantClient, models

from rag_system.domain.errors import VectorStoreError
from rag_system.domain.models import Chunk, Role
from rag_system.domain.ports import Vector
from rag_system.ingestion.chunker import chunk_document
from rag_system.ingestion.loader import load_corpus
from rag_system.ingestion.metadata import extract_metadata
from rag_system.retrieval.qdrant_store import QdrantStore
from tests.fakes import FakeEmbedder, FakeTokenizer, make_chunk, unit_vector

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]

# The literal matrix of the spec (A5), by folder. It is never imported from application code.
MATRIX = {
    "viewer": ({"company", "products"}, 12),
    "sales": ({"company", "products", "contracts"}, 44),
    "hr": ({"company", "products", "employees"}, 44),
    "admin": ({"company", "products", "contracts", "employees"}, 76),
}
# Both words are in the line of context of every chunk.
COMMON_TERMS = "type section"


@pytest.fixture
def corpus(client: QdrantClient, store: QdrantStore) -> list[Chunk]:
    """Index the corpus, and one point without an access level."""
    embedder = FakeEmbedder()
    chunks = [
        chunk
        for document in load_corpus(ROOT / "knowledge-base")
        for chunk in chunk_document(
            document,
            extract_metadata(document),
            FakeTokenizer(),
            max_tokens=400,
            overlap_tokens=40,
            embedding_model=embedder.model,
            sparse_model=store.sparse_model,
        )
    ]
    store.prepare()
    store.add(chunks, embedder.embed_passages([chunk.indexed_text for chunk in chunks]))

    unlabeled = make_chunk("company/unlabeled.md", text=COMMON_TERMS)
    store.add([unlabeled], [embedder.embed_query("any")])
    client.delete_payload(store.collection, ["access_level"], [str(unlabeled.chunk_id)])
    return chunks


def test_each_role_finds_exactly_its_documents(store: QdrantStore, corpus: list[Chunk]) -> None:
    doc_ids = {chunk.doc_id for chunk in corpus}
    queries: dict[str, Vector | str] = {
        "dense": FakeEmbedder().embed_query("any"),
        "bm25": COMMON_TERMS,
    }

    for role in Role:
        folders, count = MATRIX[role.value]
        allowed = {doc_id for doc_id in doc_ids if doc_id.split("/")[0] in folders}
        assert len(allowed) == count
        for name, query in queries.items():
            results = store.search(query, role, limit=len(corpus) + 10)
            assert {result.chunk.doc_id for result in results} == allowed, (role, name)
            # A document is found through every one of its chunks.
            assert Counter(result.chunk.doc_id for result in results) == Counter(
                chunk.doc_id for chunk in corpus if chunk.doc_id in allowed
            ), (role, name)


def test_filter_acts_before_the_limit(store: QdrantStore) -> None:
    secret = [
        make_chunk("employees/a.md", index, "salary " * 20, "hr_confidential")
        for index in range(20)
    ]
    public = [make_chunk("company/a.md", index, "salary and more words") for index in range(6)]
    near, far = (
        unit_vector(0),
        tuple(a + b for a, b in zip(unit_vector(0), unit_vector(1), strict=True)),
    )
    store.prepare()
    store.add([*secret, *public], [near] * len(secret) + [far] * len(public))

    for query in (near, "salary"):
        best = store.search(query, Role.HR, limit=20)
        assert {result.chunk.doc_id for result in best} == {"employees/a.md"}

        allowed = store.search(query, Role.VIEWER, limit=5)
        assert [result.chunk.doc_id for result in allowed] == ["company/a.md"] * 5


def test_result_is_the_stored_chunk(store: QdrantStore) -> None:
    chunk = make_chunk("contracts/a.md", text="Renewal terms", access_level="sales")
    store.prepare()
    store.add([chunk], [unit_vector(0)])

    # English stemming relates both words.
    [by_text] = store.search("renewing", Role.SALES, limit=3)
    [by_vector] = store.search(unit_vector(0), Role.SALES, limit=3)

    assert by_text.chunk == by_vector.chunk == chunk
    assert by_vector.score == pytest.approx(1)
    assert store.search("unrelated", Role.SALES, limit=3) == []


def test_search_without_a_collection_is_an_error(store: QdrantStore) -> None:
    for query in (unit_vector(0), "text"):
        with pytest.raises(VectorStoreError, match="rag ingest"):
            store.search(query, Role.ADMIN, limit=1)


def test_unlabeled_point_exists_and_no_role_reads_it(
    client: QdrantClient, store: QdrantStore, corpus: list[Chunk]
) -> None:
    condition = models.FieldCondition(
        key="doc_id", match=models.MatchValue(value="company/unlabeled.md")
    )
    unlabeled = models.Filter(must=[condition])
    assert client.count(store.collection, count_filter=unlabeled).count == 1

    for role in Role:
        found = store.search(COMMON_TERMS, role, limit=len(corpus) + 10)
        assert "company/unlabeled.md" not in {result.chunk.doc_id for result in found}


def test_hybrid_search_enforces_rbac_and_returns_dense_cosine(
    store: QdrantStore, corpus: list[Chunk]
) -> None:
    doc_ids = {chunk.doc_id for chunk in corpus}
    query_vec = FakeEmbedder().embed_query("salary renewal pricing")

    for role in Role:
        folders, _ = MATRIX[role.value]
        allowed = {doc_id for doc_id in doc_ids if doc_id.split("/")[0] in folders}
        results = store.search_hybrid(
            query_vec, COMMON_TERMS, role, limit=25, rrf_k=60, prefetch_limit=50
        )
        assert len(results) > 0
        returned_docs = {result.chunk.doc_id for result in results}
        assert returned_docs <= allowed, (role, returned_docs - allowed)
        assert "company/unlabeled.md" not in returned_docs
        for item in results:
            assert item.dense_score is not None
            assert -1.0 <= item.dense_score <= 1.0

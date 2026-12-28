"""The collection, the stored points, and the state, on a real Qdrant (S6, S5.2)."""

import json

import pytest
from qdrant_client import QdrantClient, models

from rag_system.config import QdrantSettings
from rag_system.domain.errors import VectorStoreError
from rag_system.retrieval.qdrant_store import QdrantStore
from tests.fakes import make_chunk, unit_vector

pytestmark = pytest.mark.e2e

DENSE = models.VectorParams(size=384, distance=models.Distance.COSINE)
IDF = models.SparseVectorParams(modifier=models.Modifier.IDF)


def test_collection_has_the_exact_schema(client: QdrantClient, store: QdrantStore) -> None:
    assert store.collection.endswith("_multilingual_e5_small_384")
    assert store.point_ids() == {}

    store.prepare()
    store.prepare()

    info = client.get_collection(store.collection)
    assert isinstance(info.config.params.vectors, dict)
    assert {
        name: (vector.size, vector.distance) for name, vector in info.config.params.vectors.items()
    } == {"dense": (384, models.Distance.COSINE)}
    sparse = info.config.params.sparse_vectors
    assert sparse is not None
    assert {name: vector.modifier for name, vector in sparse.items()} == {
        "sparse": models.Modifier.IDF
    }
    assert {name: index.data_type for name, index in info.payload_schema.items()} == {
        "access_level": models.PayloadSchemaType.KEYWORD,
        "doc_id": models.PayloadSchemaType.KEYWORD,
    }


def test_missing_index_is_created(client: QdrantClient, store: QdrantStore) -> None:
    store.prepare()
    client.delete_payload_index(store.collection, "access_level")

    store.prepare()

    assert set(client.get_collection(store.collection).payload_schema) == {"access_level", "doc_id"}


@pytest.mark.parametrize(
    ("vectors", "sparse", "difference"),
    [
        ({"dense": DENSE.model_copy(update={"size": 3})}, {"sparse": IDF}, "dense"),
        (
            {"dense": DENSE.model_copy(update={"distance": models.Distance.DOT})},
            {"sparse": IDF},
            "dense",
        ),
        ({"other": DENSE}, {"sparse": IDF}, "dense"),
        ({"dense": DENSE, "other": DENSE}, {"sparse": IDF}, "dense"),
        (DENSE, {"sparse": IDF}, "dense"),
        ({"dense": DENSE}, {"sparse": models.SparseVectorParams()}, "sparse"),
        ({"dense": DENSE}, {"other": IDF}, "sparse"),
        ({"dense": DENSE}, None, "sparse"),
    ],
)
def test_incompatible_collection_is_rejected_and_not_changed(
    client: QdrantClient,
    store: QdrantStore,
    vectors: dict[str, models.VectorParams] | models.VectorParams,
    sparse: dict[str, models.SparseVectorParams] | None,
    difference: str,
) -> None:
    client.create_collection(store.collection, vectors_config=vectors, sparse_vectors_config=sparse)
    before = client.get_collection(store.collection)

    with pytest.raises(VectorStoreError) as caught:
        store.prepare()

    assert store.collection in str(caught.value)
    assert f"{difference} vectors" in str(caught.value)
    after = client.get_collection(store.collection)
    assert after.config == before.config
    assert after.payload_schema == {}


def test_stored_point_has_the_exact_payload_and_both_vectors(
    client: QdrantClient, store: QdrantStore
) -> None:
    chunk = make_chunk("contracts/a.md", text="Renewal terms")
    store.prepare()

    store.add([chunk], [unit_vector(3)])

    [point] = client.retrieve(
        store.collection, [str(chunk.chunk_id)], with_payload=True, with_vectors=True
    )
    assert point.payload == chunk.to_payload()
    assert set(point.payload) == {
        "chunk_id",
        "doc_id",
        "doc_type",
        "entity",
        "product",
        "contract_date",
        "section",
        "language",
        "access_level",
        "content_hash",
        "fingerprint",
        "chunk_index",
        "token_count",
        "embedding_model",
        "text",
    }
    assert point.payload["product"] is None
    assert isinstance(point.vector, dict)
    assert point.vector["dense"] == list(unit_vector(3))
    sparse = point.vector["sparse"]
    assert isinstance(sparse, models.SparseVector)
    # The indexed text has more terms than the chunk: it includes the line of context.
    assert len(sparse.indices) > 2


def test_state_follows_the_writes(client: QdrantClient, store: QdrantStore) -> None:
    chunks = [make_chunk("a.md", index) for index in range(300)] + [make_chunk("b.md")]
    store.prepare()

    store.add(chunks, [unit_vector(0)] * len(chunks))
    assert store.point_ids() == {
        "a.md": frozenset(chunk.chunk_id for chunk in chunks[:300]),
        "b.md": frozenset({chunks[300].chunk_id}),
    }

    store.delete([])
    store.delete(["a.md", "missing.md"])
    assert set(store.point_ids()) == {"b.md"}


def test_rejection_by_the_server_does_not_repeat_the_content(
    client: QdrantClient, store: QdrantStore
) -> None:
    store.prepare()

    with pytest.raises(VectorStoreError) as caught:
        store.add([make_chunk("a.md", text="sentinel-3f9a1c")], [(1.0, 2.0)])

    assert "HTTP 400" in str(caught.value)
    assert "sentinel" not in str(caught.value)


def test_point_of_another_program_is_an_error(client: QdrantClient, store: QdrantStore) -> None:
    store.prepare()
    client.upsert(store.collection, [models.PointStruct(id=1, vector={}, payload={"a": "b"})])

    with pytest.raises(VectorStoreError, match="doc_id"):
        store.point_ids()


def test_tests_never_use_the_development_collection(
    store: QdrantStore, qdrant_settings: QdrantSettings
) -> None:
    assert store.collection.startswith("test_")
    assert "insurellm" not in json.dumps(qdrant_settings.model_dump(mode="json"))

"""The collection, the stored points, and the state, on a real Qdrant (S6, S5.2)."""

import json

import pytest
from qdrant_client import QdrantClient, models

from rag_system.config import QdrantSettings
from rag_system.domain.errors import VectorStoreError
from rag_system.retrieval.qdrant_store import QdrantStore

pytestmark = pytest.mark.e2e

DENSE = models.VectorParams(size=384, distance=models.Distance.COSINE)
IDF = models.SparseVectorParams(modifier=models.Modifier.IDF)


def test_collection_has_the_exact_schema(client: QdrantClient, store: QdrantStore) -> None:
    assert store.collection.endswith("_multilingual_e5_small_384")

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


def test_tests_never_use_the_development_collection(
    store: QdrantStore, qdrant_settings: QdrantSettings
) -> None:
    assert store.collection.startswith("test_")
    assert "insurellm" not in json.dumps(qdrant_settings.model_dump(mode="json"))

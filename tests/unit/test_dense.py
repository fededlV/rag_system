"""The dense encoder with a small tokenizer and a fake session (S3.5, S4.1, S4.4)."""

import hashlib
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from rag_system.retrieval import dense, model_files
from rag_system.retrieval.dense import E5Embedder, E5Tokenizer
from rag_system.retrieval.model_files import ModelFilesError

VOCABULARY = ["<s>", "<pad>", "</s>", "<unk>", "passage", "query", ":", "one", "two", "three"]
SPECIAL = ["<s>", "<pad>", "</s>", "<unk>"]


@pytest.mark.parametrize("module", ["rag_system.cli.main", "rag_system.retrieval.reranker"])
@pytest.mark.parametrize("value", [None, "0"])
def test_native_telemetry_is_off(tmp_path: Path, module: str, value: str | None) -> None:
    # ONNX Runtime sends events from native code, which a patch of Python sockets cannot see. The
    # folder with its device identifier appears only if its telemetry starts.
    environment = {
        "HOME": str(tmp_path),
        "XDG_CACHE_HOME": str(tmp_path),
        # A closed port, so that a failure of this test sends nothing either.
        "https_proxy": "http://127.0.0.1:9",
    }
    if value is not None:
        environment["ORT_DISABLE_TELEMETRY"] = value

    subprocess.run(  # noqa: S603 - a fixed command
        [sys.executable, "-B", "-c", f"import {module}"], env=environment, check=True
    )

    assert list(tmp_path.rglob("*")) == []


def digest(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"


def write_tokenizer(path: Path) -> None:
    """Write a tokenizer that is configured to truncate and pad, which the adapter must ignore."""
    identifiers = {token: index for index, token in enumerate(VOCABULARY)}
    content = {
        "version": "1.0",
        "truncation": {
            "direction": "Right",
            "max_length": 4,
            "strategy": "LongestFirst",
            "stride": 0,
        },
        "padding": {
            "strategy": {"Fixed": 20},
            "direction": "Right",
            "pad_to_multiple_of": None,
            "pad_id": 1,
            "pad_type_id": 0,
            "pad_token": "<pad>",
        },
        "added_tokens": [
            {
                "id": identifiers[token],
                "content": token,
                "single_word": False,
                "lstrip": False,
                "rstrip": False,
                "normalized": False,
                "special": True,
            }
            for token in SPECIAL
        ],
        "normalizer": None,
        "pre_tokenizer": {"type": "Whitespace"},
        "post_processor": {
            "type": "TemplateProcessing",
            "single": [
                {"SpecialToken": {"id": "<s>", "type_id": 0}},
                {"Sequence": {"id": "A", "type_id": 0}},
                {"SpecialToken": {"id": "</s>", "type_id": 0}},
            ],
            "pair": [
                {"Sequence": {"id": "A", "type_id": 0}},
                {"Sequence": {"id": "B", "type_id": 0}},
            ],
            "special_tokens": {
                token: {"id": token, "ids": [identifiers[token]], "tokens": [token]}
                for token in ("<s>", "</s>")
            },
        },
        "decoder": None,
        "model": {"type": "WordLevel", "vocab": identifiers, "unk_token": "<unk>"},
    }
    path.write_text(json.dumps(content), encoding="utf-8")


class FakeSession:
    """Gives each token a vector that depends only on its ID, and a large one to padding."""

    def __init__(self) -> None:
        self.inputs: list[Mapping[str, Any]] = []

    def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
        assert list(names) == ["last_hidden_state"]
        self.inputs.append(inputs)
        ids = inputs["input_ids"]
        hidden = np.zeros((*ids.shape, 384), dtype=np.float32)
        hidden[..., 0] = 1
        hidden[..., 1] = ids
        hidden[ids == 1] = 1000
        return [hidden]


@pytest.fixture
def cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / model_files.REVISION
    folder.mkdir()
    write_tokenizer(folder / "tokenizer.json")
    (folder / "model.onnx").write_bytes(b"model")
    hashes = {path.name: digest(path.read_bytes()) for path in folder.iterdir()}
    monkeypatch.setattr(model_files, "FILES", hashes)
    return tmp_path


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> FakeSession:
    fake = FakeSession()
    monkeypatch.setattr(dense, "create_session", lambda path: fake)
    return fake


def expected_vector(ids: list[int]) -> list[float]:
    mean = sum(ids) / len(ids)
    norm = (1 + mean**2) ** 0.5
    return [1 / norm, mean / norm]


def test_counts_ignore_the_truncation_and_padding_of_the_file(cache_dir: Path) -> None:
    tokenizer = E5Tokenizer(cache_dir)

    assert tokenizer.count("one two three one two three") == 6
    assert tokenizer.count("") == 0
    # `<s> passage : one two </s>`
    assert tokenizer.count_passage_input("one two") == 6
    assert tokenizer.max_input_tokens == 512


def test_special_tokens_in_a_text_are_plain_text(cache_dir: Path) -> None:
    assert E5Tokenizer(cache_dir).encode("</s>")[1:-1] != [2]


def test_vectors_are_normalized_means_without_padding(
    cache_dir: Path, session: FakeSession
) -> None:
    embedder = E5Embedder(cache_dir, E5Tokenizer(cache_dir))

    long, short = embedder.embed_passages(["one two three", "one"])
    query = embedder.embed_query("one")

    assert len(long) == len(short) == len(query) == 384
    assert long[:2] == pytest.approx(expected_vector([0, 4, 6, 7, 8, 9, 2]), abs=1e-6)
    assert short[:2] == pytest.approx(expected_vector([0, 4, 6, 7, 2]), abs=1e-6)
    assert query[:2] == pytest.approx(expected_vector([0, 5, 6, 7, 2]), abs=1e-6)
    assert all(type(value) is float for value in short)

    batch = session.inputs[0]
    assert set(batch) == {"input_ids", "attention_mask", "token_type_ids"}
    assert all(array.dtype == np.int64 for array in batch.values())
    # The model derives the positions from the ID of the padding.
    assert sorted(map(tuple, batch["input_ids"].tolist())) == [
        (0, 4, 6, 7, 2, 1, 1),
        (0, 4, 6, 7, 8, 9, 2),
    ]
    assert batch["token_type_ids"].sum() == 0


def test_batches_keep_the_order_of_the_texts(cache_dir: Path, session: FakeSession) -> None:
    embedder = E5Embedder(cache_dir, E5Tokenizer(cache_dir))
    texts = [" ".join(["one"] * (index % 7 + 1)) for index in range(40)]

    vectors = embedder.embed_passages(texts)

    assert len(session.inputs) > 1
    assert list(vectors) == [embedder.embed_passages([text])[0] for text in texts]
    assert embedder.embed_passages([]) == []


def test_text_over_the_limit_is_rejected_instead_of_truncated(
    cache_dir: Path, session: FakeSession
) -> None:
    embedder = E5Embedder(cache_dir, E5Tokenizer(cache_dir))
    # Four tokens are the prefix and the special ones.
    embedder.embed_passages(["one " * 508])

    with pytest.raises(ValueError, match="512"):
        embedder.embed_passages(["one " * 509])
    with pytest.raises(ValueError, match="512"):
        embedder.embed_query("one " * 509)


def test_session_is_created_once_and_only_when_needed(
    cache_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths: list[Path] = []

    def create(path: Path) -> FakeSession:
        paths.append(path)
        return FakeSession()

    monkeypatch.setattr(dense, "create_session", create)
    embedder = E5Embedder(cache_dir, E5Tokenizer(cache_dir))
    assert embedder.model == model_files.MODEL
    assert paths == []

    embedder.load()
    embedder.embed_query("one")

    assert paths == [cache_dir / model_files.REVISION / "model.onnx"]


@pytest.mark.parametrize("content", [None, b"damaged"])
def test_missing_or_changed_files_name_the_command(
    cache_dir: Path, session: FakeSession, content: bytes | None
) -> None:
    embedder = E5Embedder(cache_dir, E5Tokenizer(cache_dir))
    for name in ("model.onnx", "tokenizer.json"):
        path = cache_dir / model_files.REVISION / name
        if content is None:
            path.unlink()
        else:
            path.write_bytes(content)

    with pytest.raises(
        ModelFilesError, match=r"model\.onnx.*`rag download-models --model e5-small`"
    ):
        embedder.load()
    with pytest.raises(
        ModelFilesError, match=r"tokenizer\.json.*`rag download-models --model e5-small`"
    ):
        E5Tokenizer(cache_dir)


def test_file_that_the_libraries_reject_names_the_command(
    cache_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokenizer = E5Tokenizer(cache_dir)
    # The hash is the expected one, so the file reaches the real library.
    with pytest.raises(ModelFilesError, match="`rag download-models --model e5-small`"):
        E5Embedder(cache_dir, tokenizer).load()

    path = cache_dir / model_files.REVISION / "tokenizer.json"
    path.write_bytes(b"{}")
    monkeypatch.setattr(model_files, "FILES", {"tokenizer.json": digest(b"{}")})
    with pytest.raises(ModelFilesError, match="`rag download-models --model e5-small`"):
        E5Tokenizer(cache_dir)


def test_count_query_input_includes_query_prefix_and_special_tokens(cache_dir: Path) -> None:
    tokenizer = E5Tokenizer(cache_dir)

    assert tokenizer.count_query_input("one two") == len(tokenizer.encode("query: one two"))


def test_bge_m3_uses_cls_pooling_no_prefixes_and_no_token_type_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bge = model_files.get_spec("bge-m3")
    folder = tmp_path / bge.revision
    folder.mkdir()
    write_tokenizer(folder / "tokenizer.json")
    (folder / "model.onnx").write_bytes(b"bge-model")
    hashes = {path.name: digest(path.read_bytes()) for path in folder.iterdir()}
    patched = model_files.ModelSpec(
        key=bge.key,
        repo=bge.repo,
        revision=bge.revision,
        files=hashes,
        remote_paths=bge.remote_paths,
    )
    monkeypatch.setitem(model_files._MUTABLE_SPECS, "bge-m3", patched)

    seen_inputs: list[Mapping[str, Any]] = []

    class BgeFakeSession:
        def get_inputs(self) -> list[Any]:
            return [
                type("In", (), {"name": "input_ids"})(),
                type("In", (), {"name": "attention_mask"})(),
            ]

        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            seen_inputs.append(inputs)
            ids = inputs["input_ids"]
            hidden = np.zeros((*ids.shape, 1024), dtype=np.float32)
            # CLS token (position 0) has [3, 4, 0, ...]; other tokens have large values.
            hidden[:, 0, 0] = 3.0
            hidden[:, 0, 1] = 4.0
            hidden[:, 1:, 0] = 999.0
            return [hidden]

    monkeypatch.setattr(dense, "create_session", lambda path: BgeFakeSession())
    tokenizer, embedder = dense.create_encoder(tmp_path, "bge-m3")

    assert embedder.dimension == 1024
    assert embedder.collection_slug == "bge_m3_1024"
    assert tokenizer.max_input_tokens == 8192
    # No prefix added for bge-m3.
    assert tokenizer.count_passage_input("one two") == tokenizer.count_query_input("one two")
    assert embedder.embed_passages([]) == []
    assert seen_inputs == []

    vec = embedder.embed_query("one two")
    assert len(vec) == 1024
    assert vec[:2] == pytest.approx([0.6, 0.8], abs=1e-6)
    assert set(seen_inputs[0]) == {"input_ids", "attention_mask"}


def test_create_encoder_rejects_unknown_model_and_bad_output_shape(
    cache_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="unknown"):
        dense.create_encoder(cache_dir, "unknown-model")

    class BadShapeSession:
        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            return [np.zeros((1, 2, 16), dtype=np.float32)]

    monkeypatch.setattr(dense, "create_session", lambda path: BadShapeSession())
    _, embedder = dense.create_encoder(cache_dir, "e5-small")
    with pytest.raises(ModelFilesError, match="unexpected output shape"):
        embedder.embed_query("one")

    # Wrong seq_len is also rejected for both mean (e5-small) and CLS (bge-m3) pooling.
    class BadSeqLenE5Session:
        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            return [np.zeros((1, 1, 384), dtype=np.float32)]

    monkeypatch.setattr(dense, "create_session", lambda path: BadSeqLenE5Session())
    _, e5 = dense.create_encoder(cache_dir, "e5-small")
    with pytest.raises(ModelFilesError, match="unexpected output shape"):
        e5.embed_query("one two")

    bge = model_files.get_spec("bge-m3")
    bge_folder = cache_dir / bge.revision
    bge_folder.mkdir()
    write_tokenizer(bge_folder / "tokenizer.json")
    (bge_folder / "model.onnx").write_bytes(b"bge-model")
    bge_hashes = {path.name: digest(path.read_bytes()) for path in bge_folder.iterdir()}
    monkeypatch.setitem(
        model_files._MUTABLE_SPECS,
        "bge-m3",
        model_files.ModelSpec(
            key=bge.key,
            repo=bge.repo,
            revision=bge.revision,
            files=bge_hashes,
            remote_paths=bge.remote_paths,
        ),
    )

    class BadSeqLenBgeSession:
        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            return [np.zeros((1, 1, 1024), dtype=np.float32)]

    monkeypatch.setattr(dense, "create_session", lambda path: BadSeqLenBgeSession())
    _, bge_emb = dense.create_encoder(cache_dir, "bge-m3")
    with pytest.raises(ModelFilesError, match="unexpected output shape"):
        bge_emb.embed_query("one two")

# ADR-0002: Ingestion State in Qdrant & Embedding Runtime

- **Status:** Accepted
- **Date:** 2026-12-26
- **Related Spec:** `specs/02-ingestion-pipeline/spec.md`

## Context

Ingestion must skip unchanged documents, and the first blueprint planned a local manifest for that. However, every worktree and clone shares one Qdrant, and its volume can be deleted by hand, so a local file can claim that a document is indexed when it is not. A document can also need new points without a change in its file: other chunk settings, another model, or, most importantly, another access level.

The embedding model must run on 4 CPU cores without a GPU, and CI installs the same dependencies as a local machine.

## Decision

- **State:** Qdrant is the only record of what is indexed. Each point stores a fingerprint of everything that determines the points of its document: chunk texts, metadata with the access level, and the identity of both vector models. Ingestion recalculates the fingerprints and compares them.
- **Dense vectors:** `onnxruntime` and `tokenizers` run the ONNX file that `intfloat/multilingual-e5-small` publishes, behind the `Embedder` port. It is pinned by revision and hash and downloaded only by an explicit command.
- **Sparse vectors:** Qdrant calculates BM25 itself with its built-in `qdrant/bm25` model, for documents and queries.

## Alternatives Considered

1. **State in Qdrant (chosen):** it cannot disagree with the index. Every run splits the whole corpus and reads the identifiers of all points, which is cheap for 76 documents.
2. **Local manifest of file hashes:** faster for a very large corpus, but it can become stale, and it misses changes in settings or access levels unless a person increases a version number.
3. **ONNX without a wrapper (chosen):** the adapter must do its own pooling and normalization, a few lines that tests cover. The packages take about 200 MB.
4. **FastEmbed:** one library for both vectors, but this model needs a custom registration, and it requires `pillow`, which has an advisory without a fix (`GHSA-rr9w-vmjp-9cg9`). An exception in `make scan` for an unused image library is not justified.
5. **`sentence-transformers`:** the reference implementation, but it requires PyTorch, which is much larger and offers nothing extra on a CPU here.
6. **BM25 in the client:** it would add a dependency or our own implementation, and documents and queries could diverge.

## Consequences

- **Positive:** a change in access rules always reaches the index, an interrupted run is repaired by the next one, CI needs no model file, and BM25 is tested with the real implementation.
- **Negative / Risks:** the cost of a run without changes grows with the corpus. Other embedding models need an ONNX file. A new Qdrant version can change BM25 terms, so a change of image must rebuild the collection. Tests with the real model run outside CI and need an explicit command. The official `onnxruntime` packages send usage events to Microsoft by default, so the adapter disables them before it imports the library, and a test checks it after each update.

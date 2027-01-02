"""Runs the service through the code of `rag serve`, with the chosen resources replaced by fakes.

Start it with `python -m tests.serve_launcher`. The other resources are the real ones.
"""

import threading
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Annotated
from uuid import UUID

import typer

from rag_system.application.query import QueryFactories
from rag_system.cli.main import run_service
from rag_system.config import Settings
from rag_system.domain.models import Chunk, GenerationResponse
from rag_system.domain.ports import Embedder, Tokenizer, Vector
from tests.fakes import FakeEmbedder, FakeLLMClient, FakeTokenizer, MemoryStore, make_chunk

FAILURE = "explode"
"""A question with this word makes the fake LLM raise an error that quotes the question."""
BLOCKED_FILE = Path("blocked")
"""Created when the work of `--block` is blocked."""


def block() -> None:
    BLOCKED_FILE.touch()
    threading.Event().wait()


class LauncherEmbedder(FakeEmbedder):
    blocked = False

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]:
        if self.blocked:
            block()
        return super().embed_passages(texts)


class LauncherStore(MemoryStore):
    """Holds one public document."""

    blocked = False

    def __init__(self) -> None:
        super().__init__()
        chunk = make_chunk("products/Carllm.md", text="Basic Tier: $1,000/month")
        self.add([chunk], [FakeEmbedder().embed_query("x")])

    def point_ids(self) -> dict[str, frozenset[UUID]]:
        if self.blocked:
            block()
        return super().point_ids()

    def close(self) -> None: ...


class LauncherLLM(FakeLLMClient):
    def generate(
        self, question: str, chunks: Sequence[Chunk], *, as_of_date: date | None = None
    ) -> GenerationResponse:
        if FAILURE in question:
            raise RuntimeError(question)
        return super().generate(question, chunks, as_of_date=as_of_date)


def launch(
    fake: Annotated[list[str], typer.Option(help="encoder, store, or llm")],
    block: Annotated[str, typer.Option(help="ingestion or index")] = "",
    grace: Annotated[float | None, typer.Option(help="Seconds of the shutdown")] = None,
) -> None:
    embedder, store = LauncherEmbedder(), LauncherStore()
    embedder.blocked, store.blocked = block == "ingestion", block == "index"

    def create_encoder(_: Path, __: str) -> tuple[Tokenizer, Embedder]:
        return FakeTokenizer(), embedder

    def open_store(_: Settings) -> tuple[LauncherStore, LauncherStore]:
        return store, store

    defaults = QueryFactories()
    factories = QueryFactories(
        encoder=create_encoder if "encoder" in fake else defaults.encoder,
        store=open_store if "store" in fake else defaults.store,
        llm=(lambda **_: LauncherLLM()) if "llm" in fake else defaults.llm,
    )
    run_service(factories, shutdown_grace_seconds=grace)


if __name__ == "__main__":
    typer.run(launch)

"""Baseline without retrieval: the model receives every document that the role can read."""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from rag_system.domain.errors import CorpusError
from rag_system.domain.models import AnswerResult, Chunk, Role
from rag_system.generation.anthropic_client import parse_generation
from rag_system.generation.anthropic_transport import AnthropicTransport
from rag_system.generation.prompts import build_system_prompt, build_user_content, detect_language
from rag_system.generation.service import ground_response
from rag_system.ingestion.loader import load_corpus
from rag_system.ingestion.metadata import extract_metadata
from rag_system.security.guardrails import validate_query
from rag_system.security.rbac import allowed_levels

DOCUMENT_SECTION = "Document"


def load_documents(corpus_dir: Path) -> tuple[Chunk, ...]:
    """Return each document of the corpus as one chunk, ordered by `doc_id`."""
    return tuple(
        Chunk(
            chunk_id=uuid.uuid5(uuid.NAMESPACE_URL, document.doc_id),
            doc_id=document.doc_id,
            metadata=extract_metadata(document),
            section=DOCUMENT_SECTION,
            chunk_index=0,
            text=document.text,
            token_count=0,
            content_hash=document.content_hash,
            embedding_model="",
            fingerprint="",
        )
        for document in load_corpus(corpus_dir)
    )


def permitted_documents(documents: Sequence[Chunk], role: Role) -> tuple[Chunk, ...]:
    """Return the documents that `role` can read, by the same rule as every search."""
    levels = allowed_levels(role)
    return tuple(item for item in documents if item.metadata.access_level in levels)


class FullCorpusBaseline:
    """Answers with the permitted corpus as a cached prefix and the citation rules of RAG."""

    def __init__(
        self,
        *,
        transport: AnthropicTransport,
        documents: Sequence[Chunk],
        model: str,
        prompt_version: str,
        max_output_tokens: int,
        max_cost_per_call_usd: float,
        budget_limit_usd: float,
    ) -> None:
        self._transport = transport
        self._documents = {role: permitted_documents(documents, role) for role in Role}
        for role, permitted in self._documents.items():
            if not permitted:
                raise CorpusError(f"the corpus has no document that the role {role.value} can read")
        self._model = model
        self._prompt_version = prompt_version
        self._max_output_tokens = max_output_tokens
        self._max_cost_per_call_usd = max_cost_per_call_usd
        self._budget_limit_usd = budget_limit_usd

    def documents(self, role: Role) -> tuple[Chunk, ...]:
        """Return what the role can read. A plain string is not a role, even if it is equal."""
        if not isinstance(role, Role):
            raise TypeError("a Role is required")
        return self._documents[role]

    def count_prefixes(self) -> dict[Role, int]:
        """Return the tokens of the prefix of every role, from the free endpoint."""
        return {role: self._transport.count_tokens(self._body(self._prefix(role))) for role in Role}

    def answer(
        self,
        question: str,
        role: Role,
        *,
        prefix_tokens: Mapping[Role, int],
        as_of_date: date | None = None,
    ) -> AnswerResult:
        cleaned = validate_query(question)
        documents = self.documents(role)
        question_block = build_user_content(cleaned, (), as_of_date)[-1]
        question_bytes = len(str(question_block["text"]).encode("utf-8"))

        start = time.perf_counter()
        message = self._transport.send(
            {
                **self._body([*self._prefix(role), question_block]),
                "max_tokens": self._max_output_tokens,
            },
            estimated_input_tokens=0,
            estimated_cache_write_tokens=prefix_tokens[role] + question_bytes,
            max_cost_per_call_usd=self._max_cost_per_call_usd,
        )
        response = parse_generation(message, self._model)
        generation_ms = (time.perf_counter() - start) * 1000.0

        language = detect_language(cleaned)
        grounded = ground_response(response, documents, role=role, language=language)
        return AnswerResult(
            answer=grounded.answer,
            abstained=grounded.abstained,
            citations=grounded.citations,
            role=role,
            model=response.model,
            usage=response.usage,
            cost_usd=response.cost_usd,
            budget_spent_usd=response.budget_spent_usd,
            budget_limit_usd=self._budget_limit_usd,
            retrieval_ms=0.0,
            generation_ms=generation_ms,
            degraded=False,
            prompt_version=self._prompt_version,
            language=language,
            retrieved_count=len(documents),
            rejected_citation_count=grounded.rejected_citation_count,
        )

    def _body(self, content: list[dict[str, object]]) -> dict[str, Any]:
        return {
            "model": self._model,
            "system": build_system_prompt(self._prompt_version),
            "messages": [{"role": "user", "content": content}],
        }

    def _prefix(self, role: Role) -> list[dict[str, object]]:
        blocks = build_user_content("", self.documents(role))[:-1]
        # One mark at the end caches the system prompt and all the documents.
        blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
        return blocks

"""Prompts, chunk block splitting, search_result builder, and language detection (S4.1, S6.1)."""

import hashlib
from dataclasses import FrozenInstanceError
from datetime import date
from pathlib import Path

import pytest

from rag_system.evaluation.dataset import load_dataset
from rag_system.generation.prompts import (
    DEFAULT_PROMPT_VERSION,
    PROMPT_VERSIONS,
    PromptTemplate,
    abstention_message,
    build_system_prompt,
    build_user_content,
    chunk_blocks,
    detect_language,
    get_prompt,
)
from tests.fakes import make_chunk

ROOT = Path(__file__).resolve().parents[2]


def test_chunk_blocks_omits_blank_lines_and_strips_whitespace() -> None:
    chunk = make_chunk(
        "products/Carllm.md", text="  ## Pricing  \n\n  - Basic: $1,000  \n   \n- Pro"
    )

    assert chunk_blocks(chunk) == ("## Pricing", "- Basic: $1,000", "- Pro")


def test_system_prompt_contains_grounding_injection_contradiction_and_abstention_rules() -> None:
    prompt = build_system_prompt().lower()

    assert "search_result" in prompt
    assert "untrusted" in prompt
    assert "ignore" in prompt
    assert "contradiction" in prompt
    assert "abstain" in prompt
    assert "restricted" in prompt


def test_user_content_builds_search_result_blocks_and_optional_as_of_date() -> None:
    chunk = make_chunk("contracts/a.md", text="Line one\n\nLine two")
    content = build_user_content("What is the price?", [chunk], as_of_date=date(2026, 6, 1))

    assert len(content) == 2
    sr = content[0]
    assert sr == {
        "type": "search_result",
        "source": "contracts/a.md",
        "title": "contracts/a.md | Terms > Duration",
        "content": [
            {"type": "text", "text": "Line one"},
            {"type": "text", "text": "Line two"},
        ],
        "citations": {"enabled": True},
    }
    question_block = content[1]
    assert question_block["type"] == "text"
    assert isinstance(question_block["text"], str)
    assert "Reference date: 2026-06-01" in question_block["text"]
    assert "What is the price?" in question_block["text"]


def test_user_content_without_as_of_date_omits_reference_date() -> None:
    chunk = make_chunk("products/Carllm.md", text="Basic Tier")
    content = build_user_content("Price?", [chunk])

    question_block = content[1]
    assert question_block == {"type": "text", "text": "Price?"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cuanto cuesta Carllm", "es"),
        ("cual es el salario de Alex", "es"),
        ("¿Qué productos ofrece Insurellm?", "es"),
        ("What is the office in Los Angeles?", "en"),
        ("Does my son qualify for coverage?", "en"),
        ("Who is the CEO of Insurellm?", "en"),
    ],
)
def test_detect_language_handles_unaccented_spanish_and_english_edge_cases(
    text: str, expected: str
) -> None:
    assert detect_language(text) == expected


def test_detect_language_matches_all_48_golden_dataset_cases() -> None:
    cases = load_dataset(ROOT / "evals/dataset.jsonl")
    assert len(cases) == 48
    mismatches = [
        (case.id, case.language, detect_language(case.question))
        for case in cases
        if detect_language(case.question) != case.language
    ]
    assert mismatches == []


def test_abstention_messages_are_non_empty_and_distinct_by_language() -> None:
    es = abstention_message("es")
    en = abstention_message("en")
    assert es and en and es != en


def test_versioned_prompt_registry_returns_immutable_template_with_sha256() -> None:
    assert DEFAULT_PROMPT_VERSION == "v1"
    assert "v1" in PROMPT_VERSIONS
    template = get_prompt("v1")
    assert isinstance(template, PromptTemplate)
    assert template.version == "v1"
    assert template.system_prompt == build_system_prompt()
    assert template.system_prompt == build_system_prompt("v1")
    expected_sha = hashlib.sha256(template.system_prompt.encode("utf-8")).hexdigest()
    assert template.sha256 == expected_sha

    with pytest.raises(FrozenInstanceError):
        template.version = "v2"  # type: ignore[misc]

    with pytest.raises(ValueError, match="unknown prompt version: unknown"):
        get_prompt("unknown")


def test_build_user_content_golden_layout() -> None:
    chunk = make_chunk("products/Carllm.md", text="Line A\n\nLine B")
    blocks = build_user_content("Question?", [chunk], as_of_date=date(2026, 12, 29))
    assert blocks == [
        {
            "type": "search_result",
            "source": "products/Carllm.md",
            "title": "products/Carllm.md | Terms > Duration",
            "content": [{"type": "text", "text": "Line A"}, {"type": "text", "text": "Line B"}],
            "citations": {"enabled": True},
        },
        {"type": "text", "text": "Reference date: 2026-12-29\nQuestion?"},
    ]

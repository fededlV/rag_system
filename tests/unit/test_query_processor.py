"""Bilingual offline query processor tests (S4.1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rag_system.evaluation.dataset import load_dataset
from rag_system.generation.prompts import detect_language as prompts_detect_language
from rag_system.retrieval.query_processor import ProcessedQuery, detect_language, process_query

SENTINEL = "sentinel-3f9a1c"


def test_detect_language_matches_all_dataset_cases_and_prompts_reexport() -> None:
    assert prompts_detect_language is detect_language
    cases = load_dataset(Path("evals/dataset.jsonl"))
    assert len(cases) == 48
    for case in cases:
        assert detect_language(case.question) == case.language, case.id


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("cuanto cuesta Carllm", "es"),
        ("cual es el salario de Alex", "es"),
        ("Who works in Los Angeles?", "en"),
        ("Does Alex have a son?", "en"),
    ],
)
def test_detect_language_edge_cases(query: str, expected: str) -> None:
    assert detect_language(query) == expected


def test_english_query_is_not_expanded() -> None:
    processed = process_query("What is the price of the Carllm Basic Tier?")
    assert processed.language == "en"
    assert processed.dense_query == processed.original
    assert processed.sparse_query == processed.original
    assert processed.expanded_terms == ()


@pytest.mark.parametrize(
    ("question", "expected_terms"),
    [
        (
            "¿Cuáles son las tarifas de Markellm para las compañías de seguros?",
            ("pricing", "fee", "insurance", "companies"),
        ),
        (
            "¿Cuál es el número de contrato y la tarifa mensual del contrato de Lifellm "
            "con Evergreen Life Insurance?",
            ("contract", "number", "monthly", "fee", "contracts"),
        ),
        (
            "¿Cuándo se reestructuró Insurellm y cómo cambió su cantidad de empleados "
            "desde su pico de 2020?",
            ("restructure", "restructuring", "headcount", "employees"),
        ),
    ],
)
def test_spanish_calibration_worked_examples(
    question: str, expected_terms: tuple[str, ...]
) -> None:
    processed = process_query(question)
    assert processed.language == "es"
    assert processed.dense_query == question
    assert processed.expanded_terms == expected_terms
    assert processed.sparse_query == f"{question} {' '.join(expected_terms)}"


def test_spanish_query_without_glossary_hits_keeps_original_sparse_query() -> None:
    question = "¿Hola mundo?"
    processed = process_query(question)
    assert processed.language == "es"
    assert processed.expanded_terms == ()
    assert processed.sparse_query == question


def test_processed_query_repr_hides_all_text_and_terms() -> None:
    processed = ProcessedQuery(
        original=f"orig-{SENTINEL}",
        language="es",
        dense_query=f"dense-{SENTINEL}",
        sparse_query=f"sparse-{SENTINEL}",
        expanded_terms=(f"term-{SENTINEL}",),
    )
    rendered = repr(processed)
    assert SENTINEL not in rendered
    assert "language='es'" in rendered

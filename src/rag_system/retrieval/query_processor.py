"""Deterministic offline bilingual query processing for hybrid ES/EN retrieval (S4.1)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Literal

type Language = Literal["es", "en"]

_SPANISH_CHARS = frozenset("¿¡áéíóúüñ")
_SPANISH_STRONG_WORDS = frozenset(
    {
        "cual",
        "cuales",
        "cuanto",
        "cuanta",
        "cuantos",
        "como",
        "quien",
        "donde",
        "cuando",
        "salario",
        "contrato",
        "contratos",
        "precio",
        "producto",
        "empresa",
        "empleado",
        "empleados",
        "renovacion",
    }
)
_SPANISH_FUNCTION_WORDS = frozenset(
    {
        "el",
        "la",
        "los",
        "las",
        "un",
        "una",
        "de",
        "del",
        "al",
        "que",
        "por",
        "para",
        "sobre",
        "tiene",
        "tienen",
        "esta",
        "son",
    }
)
_WORD_RE = re.compile(r"[a-zA-ZáéíóúüñÁÉÍÓÚÜÑ]+")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Frozen ES->EN domain glossary (S4.1). Phrases are matched longest-first and consume tokens.
_PHRASE_GLOSSARY: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = tuple(
    sorted(
        (
            (("fecha", "de", "inicio"), ("start", "date")),
            (("cantidad", "de", "empleados"), ("headcount", "employees")),
            (("numero", "de", "contrato"), ("contract", "number")),
            (("companias", "de", "seguros"), ("insurance", "companies")),
            (("tarifa", "mensual"), ("monthly", "fee")),
            (("pago", "mensual"), ("monthly", "payment")),
            (("oferta", "publica"), ("ipo", "public")),
            (("simbolo", "bursatil"), ("ticker", "stock")),
            (("renovacion", "automatica"), ("automatic", "renewal")),
            (("plan", "basico"), ("basic", "tier")),
        ),
        key=lambda item: -len(item[0]),
    )
)

_UNIGRAM_GLOSSARY: dict[str, tuple[str, ...]] = {
    "salario": ("salary", "compensation"),
    "salarios": ("salary", "compensation"),
    "sueldo": ("salary", "compensation"),
    "tarifa": ("pricing", "fee"),
    "tarifas": ("pricing", "fee"),
    "precio": ("price", "pricing"),
    "precios": ("price", "pricing"),
    "cuesta": ("price", "cost"),
    "costo": ("price", "cost"),
    "contrato": ("contract", "contracts"),
    "contratos": ("contract", "contracts"),
    "renovacion": ("renewal",),
    "vigente": ("active", "renewal"),
    "vigentes": ("active", "renewal"),
    "activo": ("active", "renewal"),
    "activos": ("active", "renewal"),
    "reestructuro": ("restructure", "restructuring"),
    "reestructuracion": ("restructure", "restructuring"),
    "empleado": ("employee", "headcount"),
    "empleados": ("employee", "headcount"),
    "resumen": ("overview", "summary"),
    "empresa": ("company",),
    "compania": ("company",),
    "producto": ("product",),
    "productos": ("product",),
    "soporte": ("support",),
    "evaluacion": ("performance", "review"),
    "desempeno": ("performance", "review"),
    "ubicacion": ("location",),
    "historia": ("history",),
    "cultura": ("culture",),
    "carrera": ("careers",),
    "carreras": ("careers",),
    "cliente": ("client", "customer"),
    "clientes": ("client", "customer"),
    "mensual": ("monthly",),
    "anual": ("annual",),
    "fecha": ("date",),
    "inicio": ("start",),
    "vencimiento": ("term", "duration"),
    "duracion": ("term", "duration"),
}


@dataclass(frozen=True)
class ProcessedQuery:
    """Processed query carrying language and dense/sparse query texts.

    All query and term fields omit their contents from `repr()` so logs never leak queries.
    """

    original: str = field(repr=False)
    language: Language
    dense_query: str = field(repr=False)
    sparse_query: str = field(repr=False)
    expanded_terms: tuple[str, ...] = field(repr=False)


def detect_language(text: str) -> Language:
    """Deterministically detect Spanish (`es`) vs English (`en`), defaulting to `en`."""
    lowered = text.lower()
    if any(ch in _SPANISH_CHARS for ch in lowered):
        return "es"
    tokens = _WORD_RE.findall(lowered)
    if any(token in _SPANISH_STRONG_WORDS for token in tokens):
        return "es"
    if sum(1 for token in tokens if token in _SPANISH_FUNCTION_WORDS) >= 2:
        return "es"
    return "en"


def _normalize_tokens(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _ASCII_TOKEN_RE.findall(stripped)


def _expand_spanish(text: str) -> tuple[str, ...]:
    tokens = _normalize_tokens(text)
    expanded: list[str] = []
    seen: set[str] = set()
    index = 0
    total = len(tokens)

    while index < total:
        matched_len = 0
        matched_terms: tuple[str, ...] = ()
        for phrase, terms in _PHRASE_GLOSSARY:
            size = len(phrase)
            if index + size <= total and tuple(tokens[index : index + size]) == phrase:
                matched_len = size
                matched_terms = terms
                break

        if matched_len > 0:
            for term in matched_terms:
                if term not in seen:
                    seen.add(term)
                    expanded.append(term)
            index += matched_len
            continue

        for term in _UNIGRAM_GLOSSARY.get(tokens[index], ()):
            if term not in seen:
                seen.add(term)
                expanded.append(term)
        index += 1

    return tuple(expanded)


def process_query(text: str) -> ProcessedQuery:
    """Detect language and expand Spanish domain terms for English BM25 search."""
    language = detect_language(text)
    if language == "en":
        return ProcessedQuery(
            original=text,
            language="en",
            dense_query=text,
            sparse_query=text,
            expanded_terms=(),
        )

    terms = _expand_spanish(text)
    sparse_query = f"{text} {' '.join(terms)}" if terms else text
    return ProcessedQuery(
        original=text,
        language="es",
        dense_query=text,
        sparse_query=sparse_query,
        expanded_terms=terms,
    )

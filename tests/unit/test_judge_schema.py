"""Schemas that the judge sends as structured outputs (S4.1)."""

import json
from typing import Any

import pytest
from pydantic import BaseModel, Field

from rag_system.evaluation.judge import load_deepeval
from rag_system.evaluation.judge_schema import ALLOWED_KEYWORDS, to_output_schema

load_deepeval()

from deepeval.metrics.answer_relevancy import schema as relevancy  # noqa: E402
from deepeval.metrics.faithfulness import schema as faithfulness  # noqa: E402
from deepeval.metrics.g_eval import schema as g_eval  # noqa: E402

SCHEMAS = [
    faithfulness.Truths,
    faithfulness.Claims,
    faithfulness.Verdicts,
    relevancy.Statements,
    relevancy.Verdicts,
    g_eval.ReasonScore,
]


def check(node: dict[str, Any]) -> None:
    assert set(node) <= ALLOWED_KEYWORDS
    if node.get("type") == "object":
        assert node["additionalProperties"] is False
        assert node["required"] == list(node["properties"])
    for child in (*node.get("properties", {}).values(), *node.get("$defs", {}).values()):
        check(child)
    for child in (*node.get("anyOf", ()), *([node["items"]] if "items" in node else ())):
        check(child)


@pytest.mark.parametrize("model", SCHEMAS, ids=lambda model: f"{model.__module__}.{model.__name__}")
def test_every_schema_of_the_metrics_is_accepted(model: type[BaseModel]) -> None:
    schema = to_output_schema(model)

    assert schema["type"] == "object"
    check(schema)
    json.dumps(schema)


def test_limits_titles_and_defaults_are_removed_but_not_properties_with_those_names() -> None:
    class Inner(BaseModel):
        title: str = Field(default="x", min_length=1, max_length=9)

    class Outer(BaseModel):
        default: float = Field(ge=0, lt=1, multiple_of=0.5)
        maximum: float = Field(gt=0, le=1)
        items: list[Inner] = Field(min_length=1, max_length=3)

    assert to_output_schema(Outer) == {
        "type": "object",
        "properties": {
            "default": {"type": "number"},
            "maximum": {"type": "number"},
            "items": {"type": "array", "items": {"$ref": "#/$defs/Inner"}},
        },
        "required": ["default", "maximum", "items"],
        "additionalProperties": False,
        "$defs": {
            "Inner": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
                "additionalProperties": False,
            }
        },
    }


def test_unknown_keyword_is_rejected() -> None:
    class Pattern(BaseModel):
        code: str = Field(pattern="^a$")

    with pytest.raises(ValueError, match="pattern"):
        to_output_schema(Pattern)

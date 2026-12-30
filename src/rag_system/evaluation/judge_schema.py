"""Turns a Pydantic schema into one that the structured outputs of the API accept."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# The API rejects limits, and the other two would only add tokens.
_REMOVED = frozenset(
    {
        "title",
        "default",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
    }
)
ALLOWED_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "anyOf",
        "enum",
        "const",
        "description",
        "$ref",
        "$defs",
    }
)


def to_output_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return the schema with closed objects and required properties, or raise `ValueError`."""
    return _transform(model.model_json_schema())


def _transform(node: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for keyword, value in node.items():
        if keyword in _REMOVED:
            continue
        if keyword not in ALLOWED_KEYWORDS:
            raise ValueError(f"unsupported JSON schema keyword: {keyword}")
        if keyword in ("properties", "$defs"):
            result[keyword] = {name: _transform(child) for name, child in value.items()}
        elif keyword == "items":
            result[keyword] = _transform(value)
        elif keyword == "anyOf":
            result[keyword] = [_transform(child) for child in value]
        else:
            result[keyword] = value
    if result.get("type") == "object":
        result["required"] = list(result.get("properties", {}))
        result["additionalProperties"] = False
    return result

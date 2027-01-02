"""What the published schema says beyond the signatures of the routes: errors and credentials."""

from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel
from pydantic.json_schema import models_json_schema

from rag_system.api.auth import PROTECTED_PREFIX
from rag_system.api.errors import PROBLEMS, RETRYABLE, ProblemCode

# The problems of every public route, of every protected one, and of the ones for `admin`.
PUBLIC_PROBLEMS: tuple[ProblemCode, ...] = ("body_too_large", "internal_error")
ANY_ROLE_PROBLEMS: tuple[ProblemCode, ...] = (
    *PUBLIC_PROBLEMS,
    "unauthorized",
    "invalid_request",
    "rate_limited",
    "auth_unavailable",
)
ADMIN_PROBLEMS: tuple[ProblemCode, ...] = (*ANY_ROLE_PROBLEMS, "forbidden")

_SECURITY_SCHEME = "ApiKey"
_REF_TEMPLATE = "#/components/schemas/{model}"


class Problem(BaseModel):
    """Problem details (RFC 9457). `code` identifies the error, and `title` only its status."""

    type: str
    title: str
    status: int
    code: ProblemCode
    request_id: str


class InvalidValue(BaseModel):
    """Where a request is invalid, and a static reason. It never holds the submitted value."""

    location: list[str | int]
    reason: str


class InvalidRequestProblem(Problem):
    errors: list[InvalidValue]


def problem_responses(*codes: ProblemCode) -> dict[int | str, dict[str, Any]]:
    """Return the `responses` of a route that can answer with these problems."""
    responses: dict[int | str, dict[str, Any]] = {}
    for status in sorted({PROBLEMS[code] for code in codes}):
        listed = sorted(code for code in codes if PROBLEMS[code] == status)
        model = InvalidRequestProblem if "invalid_request" in listed else Problem
        details = {"type": "object", "properties": {"code": {"enum": listed}}}
        reference = {"$ref": _REF_TEMPLATE.format(model=model.__name__)}
        response: dict[str, Any] = {
            "description": status.phrase,
            "content": {"application/problem+json": {"schema": {"allOf": [reference, details]}}},
        }
        if "unauthorized" in listed:
            response["headers"] = {
                "WWW-Authenticate": {"required": True, "schema": {"const": "Bearer"}}
            }
        retryable = RETRYABLE.intersection(listed)
        if retryable:
            response["headers"] = {
                "Retry-After": {
                    "description": f"Seconds to wait. Only for: {', '.join(sorted(retryable))}.",
                    "required": retryable == set(listed),
                    "schema": {"type": "integer", "minimum": 1},
                }
            }
        responses[int(status)] = response
    return responses


def build_schema(app: FastAPI) -> dict[str, Any]:
    """Return the OpenAPI schema of the service."""
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    components = schema.setdefault("components", {})
    _, problems = models_json_schema(
        [(Problem, "serialization"), (InvalidRequestProblem, "serialization")],
        ref_template=_REF_TEMPLATE,
    )
    schemas = {**components.get("schemas", {}), **problems["$defs"]}
    components["schemas"] = dict(sorted(schemas.items()))
    components["securitySchemes"] = {
        _SECURITY_SCHEME: {
            "type": "http",
            "scheme": "bearer",
            "description": "A key of `rag api-key create`. Its role decides the access.",
        }
    }
    for path, operations in schema["paths"].items():
        for operation in operations.values():
            # The rule of the guard, so that a new route cannot look public by mistake.
            if path.startswith(PROTECTED_PREFIX):
                operation["security"] = [{_SECURITY_SCHEME: []}]
            for parameter in operation.get("parameters", []):
                parameter["schema"] = _without_null(parameter["schema"])
    return schema


def _without_null(schema: dict[str, Any]) -> dict[str, Any]:
    """Drop the `null` of an optional parameter: in a URL, it can only be absent."""
    options = [option for option in schema.get("anyOf", []) if option != {"type": "null"}]
    if len(options) != 1:
        return schema
    return {**options[0], **{name: value for name, value in schema.items() if name != "anyOf"}}

"""Request and failures of the judge adapter (S4.1, S4.4, S1.5)."""

import importlib.metadata
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, Field

from rag_system.domain.errors import BudgetExceededError, GenerationError
from rag_system.evaluation.judge import (
    AnthropicJudge,
    JudgeError,
    JudgeUnavailableError,
    deepeval_version,
    load_deepeval,
)
from tests.unit.test_anthropic_transport import make_transport


class Verdict(BaseModel):
    verdict: str


class Unsupported(BaseModel):
    code: str = Field(pattern="a")


class FakeJudgeApi:
    """Returns the queued answers in order, and the last one for every later request."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return answer if isinstance(answer, httpx.Response) else reply(json.dumps(answer))


def reply(text: str, stop_reason: str = "end_turn", **changes: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "stop_reason": stop_reason,
            "content": [
                {"type": "thinking", "thinking": "", "signature": "s"},
                {"type": "text", "text": text},
            ],
            "usage": {"input_tokens": 10, "output_tokens": 5},
            **changes,
        },
    )


def make_judge(
    tmp_path: Path, api: Any, *, model: str = "claude-haiku-5-5", cap: float = 0.1
) -> AnthropicJudge:
    return AnthropicJudge(
        transport=make_transport(tmp_path, api),
        model=model,
        max_output_tokens=4096,
        effort="low",
        max_cost_per_call_usd=cap,
    )


def test_request_holds_the_schema_and_no_rejected_parameter(tmp_path: Path) -> None:
    api = FakeJudgeApi({"verdict": "sí"})

    result = make_judge(tmp_path, api).as_deepeval_model().generate("¿Vale?", schema=Verdict)

    assert result == Verdict(verdict="sí")
    assert api.bodies == [
        {
            "model": "claude-haiku-5-5",
            "max_tokens": 4096,
            "output_config": {
                "effort": "low",
                "format": {
                    "type": "json_schema",
                    "schema": {
                        "type": "object",
                        "properties": {"verdict": {"type": "string"}},
                        "required": ["verdict"],
                        "additionalProperties": False,
                    },
                },
            },
            "messages": [{"role": "user", "content": "¿Vale?"}],
        }
    ]


@pytest.mark.parametrize(
    ("schema", "error_type"), [(None, "schema_required"), (Unsupported, "unsupported_schema")]
)
def test_request_without_a_valid_schema_is_not_sent(
    tmp_path: Path, schema: type[BaseModel] | None, error_type: str
) -> None:
    api = FakeJudgeApi({})
    model = make_judge(tmp_path, api).as_deepeval_model()

    with pytest.raises(JudgeError, match=error_type):
        model.generate_with_schema("prompt", schema=schema)

    assert api.bodies == []


@pytest.mark.parametrize(
    ("answer", "error_type"),
    [
        (reply("{}", "refusal"), "refusal"),
        (reply("{}", "max_tokens"), "max_tokens"),
        (reply("{}", "schema_enforcement_failed"), "schema_enforcement_failed"),
        (reply("{}", "private text"), "unexpected_stop"),
        (reply("not json"), "invalid_response"),
        (reply('{"verdict": 3}'), "invalid_response"),
        (reply("", content=[]), "invalid_response"),
        (reply("", content="text"), "invalid_response"),
        (reply("", content=[{"type": "text", "text": 4}]), "invalid_response"),
    ],
)
def test_unusable_answer_is_one_call_and_a_static_code(
    tmp_path: Path, answer: httpx.Response, error_type: str
) -> None:
    api = FakeJudgeApi(answer)

    with pytest.raises(JudgeError) as raised:
        make_judge(tmp_path, api).as_deepeval_model().generate_with_schema("p", schema=Verdict)

    assert raised.value.error_type == error_type
    assert len(api.bodies) == 1


def test_type_error_never_reaches_deepeval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeJudgeApi({"verdict": "yes"})
    judge = make_judge(tmp_path, api)

    def fail(prompt: str, schema: object) -> BaseModel:
        raise TypeError("internal")

    monkeypatch.setattr(judge, "complete", fail)

    with pytest.raises(JudgeError, match="adapter_error"):
        judge.as_deepeval_model().generate_with_schema("p", schema=Verdict)


def test_api_and_cost_errors_keep_their_type(tmp_path: Path) -> None:
    model = make_judge(tmp_path, FakeJudgeApi(httpx.Response(401))).as_deepeval_model()
    with pytest.raises(GenerationError) as raised:
        model.generate_with_schema("p", schema=Verdict)
    assert raised.value.status_code == 401

    api = FakeJudgeApi({"verdict": "yes"})
    with pytest.raises(BudgetExceededError, match="per-call cap"):
        make_judge(tmp_path, api, cap=0.0001).as_deepeval_model().generate("p", schema=Verdict)
    assert api.bodies == []


def test_missing_package_is_reported_with_the_command_to_install_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    assert deepeval_version().startswith("4.3.")
    monkeypatch.setattr(importlib.metadata, "version", missing)
    with pytest.raises(JudgeUnavailableError, match="uv sync --group eval"):
        deepeval_version()

    load_deepeval.cache_clear()
    monkeypatch.setitem(sys.modules, "deepeval.metrics", None)
    with pytest.raises(JudgeUnavailableError, match="uv sync --group eval"):
        load_deepeval()

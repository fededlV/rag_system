"""An Anthropic API that answers generation, judge, and token count requests in tests."""

import json
from typing import Any


class FakeAnthropic:
    """Cites the first passage, and gives the judge metrics their best score."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.generations: list[dict[str, Any]] = []
        self.judgements: list[dict[str, Any]] = []
        self.statuses: list[int] = []
        """Status codes of the next paid requests. Without any, every request succeeds."""

    @property
    def paid_calls(self) -> int:
        return len(self.generations) + len(self.judgements)

    def respond(self, path: str, content: bytes) -> tuple[int, dict[str, Any]]:
        body = json.loads(content)
        self.paths.append(path)
        if path.endswith("/count_tokens"):
            return 200, {"input_tokens": 100 * len(body["messages"][0]["content"])}
        is_judge = "output_config" in body
        (self.judgements if is_judge else self.generations).append(body)
        status = self.statuses.pop(0) if self.statuses else 200
        if status != 200:
            return status, {"error": {"type": "error"}}
        return 200, {
            "stop_reason": "end_turn",
            "content": [_judge(body) if is_judge else _generate(body)],
            "usage": {"input_tokens": 1000, "output_tokens": 100},
        }


def _generate(body: dict[str, Any]) -> dict[str, Any]:
    passage = body["messages"][0]["content"][0]
    citation = {
        "type": "search_result_location",
        "search_result_index": 0,
        "source": passage["source"],
        "title": passage["title"],
        "cited_text": passage["content"][0]["text"],
        "start_block_index": 0,
        "end_block_index": 1,
    }
    return {"type": "text", "text": "answer-marker-5521", "citations": [citation]}


def _judge(body: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {
        "truths": ["judge-marker-8830"],
        "claims": ["judge-marker-8830"],
        "statements": ["judge-marker-8830"],
        "verdicts": [{"verdict": "yes", "reason": None}],
        "reason": "judge-marker-8830",
        "score": 10,
    }
    names = body["output_config"]["format"]["schema"]["properties"]
    return {"type": "text", "text": json.dumps({name: values[name] for name in names})}

"""Run cap and call reservations through the real transport and store (S2.3)."""

import math
from pathlib import Path
from typing import Any

import httpx
import pytest

from rag_system.domain.errors import BudgetExceededError, CostLedgerError, GenerationError
from rag_system.domain.models import Role
from rag_system.evaluation.run_budget import RunBudget, RunReservations
from rag_system.observability.store import EvaluationStore
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.policies import RetryPolicy
from tests.unit.test_anthropic_transport import (
    BODY,
    PAYLOAD,
    block_removals,
    make_transport,
    reserved,
)

# 100,000 cache-write tokens and 300 output tokens of Haiku.
ESTIMATE = 0.0125 + 0.00015
LIMITS: dict[str, Any] = {"estimated_input_tokens": 0, "estimated_cache_write_tokens": 100_000}


def make_budget(store: EvaluationStore, cap: float = 1.0) -> RunBudget:
    budget = RunBudget(store, "run", cap)
    budget.begin_case("case-1", Role.HR)
    return budget


def test_call_is_reserved_before_it_is_sent_and_settled_with_its_real_cost(
    tmp_path: Path, store: EvaluationStore
) -> None:
    during: list[tuple[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        (call,) = store.paid_calls("run")
        during.append((call.status, call.cost_usd))
        return httpx.Response(200, json=PAYLOAD)

    reservations = RunReservations(make_budget(store), "judge")
    response = make_transport(tmp_path, handler, reservations=reservations).send(BODY, **LIMITS)

    ((status, reserved),) = during
    assert status == "reserved"
    assert math.isclose(reserved, ESTIMATE, abs_tol=1e-12)
    (call,) = store.paid_calls("run")
    assert (call.kind, call.case_id, call.role, call.status) == ("judge", "case-1", "hr", "settled")
    assert (call.input_tokens, call.output_tokens, call.cache_read_tokens) == (40, 2, 1000)
    assert call.cost_usd == response.cost_usd == store.run_spent("run")
    assert call.estimated is False


@pytest.mark.parametrize(
    ("answer", "cost", "estimated"),
    [
        (httpx.Response(502), ESTIMATE, True),
        (httpx.Response(200, text="no json"), ESTIMATE, True),
        (httpx.Response(400), 0.0, False),
        (httpx.Response(529), 0.0, False),
    ],
)
def test_failed_call_is_settled_with_what_the_ledger_has(
    tmp_path: Path, store: EvaluationStore, answer: httpx.Response, cost: float, estimated: bool
) -> None:
    transport = make_transport(
        tmp_path,
        lambda request: answer,
        reservations=RunReservations(make_budget(store), "generation"),
        retry_policy=RetryPolicy(
            max_attempts=2, base_delay_seconds=1.0, max_delay_seconds=1.0, jitter_ratio=0.0
        ),
        sleep=lambda seconds: None,
    )

    with pytest.raises(GenerationError):
        transport.send(BODY, **LIMITS)

    (call,) = store.paid_calls("run")
    assert (call.status, call.estimated) == ("settled", estimated)
    assert math.isclose(call.cost_usd, cost, abs_tol=1e-12)


def test_call_rejected_before_sending_leaves_no_row(tmp_path: Path, store: EvaluationStore) -> None:
    transport = make_transport(
        tmp_path,
        lambda request: pytest.fail("sent"),
        reservations=RunReservations(make_budget(store), "generation"),
    )

    with pytest.raises(BudgetExceededError, match="per-call cap"):
        transport.send(BODY, **LIMITS, max_cost_per_call_usd=0.001)

    assert store.paid_calls("run") == ()


def test_cost_that_the_ledger_cannot_record_stays_reserved(
    tmp_path: Path, store: EvaluationStore
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        (tmp_path / "ledger.jsonl").mkdir()
        return httpx.Response(200, json=PAYLOAD)

    transport = make_transport(
        tmp_path, handler, reservations=RunReservations(make_budget(store), "generation")
    )

    with pytest.raises(CostLedgerError):
        transport.send(BODY, **LIMITS)

    (call,) = store.paid_calls("run")
    assert call.status == "reserved"
    assert math.isclose(store.run_spent("run"), ESTIMATE, abs_tol=1e-12)


def test_run_cap_is_inclusive_and_survives_a_new_process(store: EvaluationStore) -> None:
    # The first call never ends, as when the process dies.
    make_budget(store, cap=0.5).reserve("generation", "m", 0.25)

    resumed = make_budget(EvaluationStore(store.path), cap=0.5)
    assert resumed.spent() == 0.25
    with pytest.raises(BudgetExceededError, match=r"0\.250000.*0\.250100.*run cap \(\$0\.500000\)"):
        resumed.reserve("judge", "m", 0.2501)
    resumed.reserve("judge", "m", 0.25)

    assert resumed.spent() == 0.5


def test_interruption_while_the_ledger_records_a_paid_call_keeps_the_reservation(
    tmp_path: Path, store: EvaluationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(CostGuard, "record_usage", interrupt)
    transport = make_transport(
        tmp_path,
        lambda request: httpx.Response(200, json=PAYLOAD),
        reservations=RunReservations(make_budget(store), "generation"),
    )

    with pytest.raises(KeyboardInterrupt):
        transport.send(BODY, **LIMITS)

    assert store.paid_calls("run")[0].status == "reserved"
    assert math.isclose(store.run_spent("run"), ESTIMATE, abs_tol=1e-12)


def test_call_over_the_run_cap_leaves_no_project_reservation(
    tmp_path: Path, store: EvaluationStore
) -> None:
    transport = make_transport(
        tmp_path,
        lambda request: pytest.fail("sent"),
        reservations=RunReservations(make_budget(store, cap=0.001), "generation"),
    )

    with pytest.raises(BudgetExceededError, match="run cap"):
        transport.send(BODY, **LIMITS)

    # The project reservation existed, because it is committed first.
    assert (tmp_path / "ledger.jsonl.reservations.sqlite3").exists()
    assert reserved(tmp_path) == 0.0


@pytest.mark.parametrize("removable", [True, False])
def test_interruption_before_sending_releases_the_project_reservation(
    tmp_path: Path, store: EvaluationStore, removable: bool
) -> None:
    class Interrupted(RunReservations):
        def reserve(self, *, model: str, estimated_cost_usd: float) -> int:
            if not removable:
                block_removals(tmp_path)
            raise KeyboardInterrupt

    transport = make_transport(
        tmp_path,
        lambda request: pytest.fail("sent"),
        reservations=Interrupted(make_budget(store), "generation"),
    )

    with pytest.raises(KeyboardInterrupt):
        transport.send(BODY, **LIMITS)

    assert math.isclose(reserved(tmp_path), 0.0 if removable else ESTIMATE, abs_tol=1e-12)

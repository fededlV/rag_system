"""Cost cap of one evaluation run, kept in the store so that no interruption resets it."""

from __future__ import annotations

from rag_system.domain.errors import BudgetExceededError
from rag_system.domain.models import Role, TokenUsage
from rag_system.observability.store import CallKind, EvaluationStore


class RunBudget:
    """Counts every call of a run, including the ones of an interrupted case."""

    def __init__(self, store: EvaluationStore, run_id: str, max_run_cost_usd: float) -> None:
        self._store = store
        self._run_id = run_id
        self._max_run_cost_usd = max_run_cost_usd
        self._case_id = ""
        self._role = ""

    def begin_case(self, case_id: str, role: Role) -> None:
        """Assign the next calls to this case."""
        self._case_id = case_id
        self._role = role.value

    def spent(self) -> float:
        return self._store.run_spent(self._run_id)

    def reserve(self, kind: CallKind, model: str, estimated_cost_usd: float) -> int:
        spent = self.spent()
        if spent + estimated_cost_usd > self._max_run_cost_usd:
            raise BudgetExceededError(
                f"run spend (${spent:.6f}) plus estimated call (${estimated_cost_usd:.6f}) "
                f"exceeds the run cap (${self._max_run_cost_usd:.2f})"
            )
        return self._store.reserve_call(
            self._run_id,
            kind=kind,
            model=model,
            case_id=self._case_id,
            role=self._role,
            cost_usd=estimated_cost_usd,
        )

    def settle(self, call_id: int, usage: TokenUsage, cost_usd: float, estimated: bool) -> None:
        self._store.settle_call(call_id, usage=usage, cost_usd=cost_usd, estimated=estimated)


class RunReservations:
    """The `CallReservations` of one kind of call."""

    def __init__(self, budget: RunBudget, kind: CallKind) -> None:
        self._budget = budget
        self._kind = kind

    def reserve(self, *, model: str, estimated_cost_usd: float) -> int:
        return self._budget.reserve(self._kind, model, estimated_cost_usd)

    def settle(
        self, reservation_id: int, *, usage: TokenUsage, cost_usd: float, estimated: bool
    ) -> None:
        self._budget.settle(reservation_id, usage, cost_usd, estimated)

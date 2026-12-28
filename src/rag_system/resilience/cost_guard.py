"""Append-only JSONL cost ledger and hard budget guard (S3.2, S3.3, S3.4)."""

from __future__ import annotations

import json
import math
import os
from datetime import UTC, datetime
from pathlib import Path

from rag_system.domain.errors import BudgetExceededError, CostLedgerError
from rag_system.domain.models import TokenUsage
from rag_system.observability.telemetry import get_logger
from rag_system.resilience.pricing import PricingTable

_LOGGER = get_logger("rag_system.resilience.cost_guard")
_REPAIR_HINT = "inspect and repair the damaged line without deleting prior history"


class CostGuard:
    """Enforces per-query and cumulative USD caps backed by a local JSONL ledger."""

    def __init__(
        self,
        pricing: PricingTable,
        ledger_path: Path | str,
        max_budget_usd: float,
        max_cost_per_query_usd: float,
    ) -> None:
        self._pricing = pricing
        self._ledger_path = Path(ledger_path)
        self._max_budget_usd = max_budget_usd
        self._max_cost_per_query_usd = max_cost_per_query_usd

    @property
    def ledger_path(self) -> Path:
        return self._ledger_path

    @property
    def max_budget_usd(self) -> float:
        return self._max_budget_usd

    def _ledger_exists(self) -> bool:
        try:
            return self._ledger_path.exists()
        except OSError as error:
            raise CostLedgerError(
                f"{self._ledger_path}: cannot access ledger ({type(error).__name__})"
            ) from None

    def _ledger_is_file(self) -> bool:
        try:
            return self._ledger_path.is_file()
        except OSError as error:
            raise CostLedgerError(
                f"{self._ledger_path}: cannot access ledger ({type(error).__name__})"
            ) from None

    def total_spent(self) -> float:
        """Return cumulative USD spent in the ledger, failing closed on any corruption."""
        if not self._ledger_exists():
            return 0.0
        if not self._ledger_is_file():
            raise CostLedgerError(f"{self._ledger_path}: ledger path is not a regular file")
        try:
            raw = self._ledger_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise CostLedgerError(
                f"{self._ledger_path}: cannot read ledger ({type(error).__name__})"
            ) from None

        if not raw:
            return 0.0
        if not raw.endswith("\n"):
            raise CostLedgerError(f"{self._ledger_path}: missing trailing newline; {_REPAIR_HINT}")

        total = 0.0
        for line_no, line in enumerate(raw.splitlines(), start=1):
            total += self._parse_line_cost(line, line_no)
        return total

    def check_writable(self) -> None:
        """Verify that the ledger can be appended without creating the file early."""
        if self._ledger_exists():
            if not self._ledger_is_file() or not os.access(self._ledger_path, os.W_OK):
                raise CostLedgerError(f"{self._ledger_path}: ledger file is not writable")
            return
        parent = self._ledger_path.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise CostLedgerError(
                f"{self._ledger_path}: cannot prepare ledger directory ({type(error).__name__})"
            ) from None
        if not os.access(parent, os.W_OK | os.X_OK):
            raise CostLedgerError(f"{self._ledger_path}: ledger directory is not writable")

    def check_budget(
        self, model: str, estimated_input_tokens: int, max_output_tokens: int
    ) -> float:
        """Verify budget headroom and ledger writability before any paid API call."""
        spent = self.total_spent()
        self.check_writable()
        estimated = self._pricing.calculate_cost(
            model,
            TokenUsage(input_tokens=estimated_input_tokens, output_tokens=max_output_tokens),
        )
        if estimated > self._max_cost_per_query_usd:
            raise BudgetExceededError(
                f"estimated call cost (${estimated:.6f}) exceeds per-query cap "
                f"(${self._max_cost_per_query_usd:.2f})"
            )
        if spent >= self._max_budget_usd or spent + estimated > self._max_budget_usd:
            raise BudgetExceededError(
                f"spent (${spent:.6f}) plus estimated call (${estimated:.6f}) exceeds "
                f"total budget cap (${self._max_budget_usd:.2f})"
            )
        return estimated

    def record_usage(
        self, model: str, usage: TokenUsage, *, estimated: bool = False
    ) -> tuple[float, float]:
        """Append one metadata-only cost record and return `(cost_usd, new_total_spent)`."""
        spent_before = self.total_spent()
        cost = self._pricing.calculate_cost(model, usage)
        entry = {
            "timestamp": datetime.now(UTC).isoformat(),
            "model": model,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_creation_input_tokens": usage.cache_creation_input_tokens,
            "cache_read_input_tokens": usage.cache_read_input_tokens,
            "cost_usd": cost,
            "estimated": estimated,
        }
        payload = (json.dumps(entry, allow_nan=False) + "\n").encode("utf-8")
        try:
            self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
            created = not self._ledger_path.exists()
            fd = os.open(
                self._ledger_path,
                os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                0o600,
            )
            try:
                written = os.write(fd, payload)
                if written != len(payload):
                    raise CostLedgerError(f"{self._ledger_path}: partial write to cost ledger")
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as error:
            raise CostLedgerError(
                f"{self._ledger_path}: failed to append cost record ({type(error).__name__})"
            ) from None

        if created:
            _LOGGER.info("cost_ledger.created")
        return cost, spent_before + cost

    def _parse_line_cost(self, line: str, line_no: int) -> float:
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError, RecursionError):
            raise CostLedgerError(
                f"{self._ledger_path}: line {line_no}: malformed JSON; {_REPAIR_HINT}"
            ) from None
        if not isinstance(obj, dict) or "cost_usd" not in obj:
            raise CostLedgerError(
                f"{self._ledger_path}: line {line_no}: missing cost_usd; {_REPAIR_HINT}"
            )
        value = obj["cost_usd"]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise CostLedgerError(
                f"{self._ledger_path}: line {line_no}: invalid cost_usd; {_REPAIR_HINT}"
            )
        try:
            numeric = float(value)
        except OverflowError:
            raise CostLedgerError(
                f"{self._ledger_path}: line {line_no}: invalid cost_usd; {_REPAIR_HINT}"
            ) from None
        if not math.isfinite(numeric) or numeric < 0.0:
            raise CostLedgerError(
                f"{self._ledger_path}: line {line_no}: invalid cost_usd; {_REPAIR_HINT}"
            )
        return numeric

"""Score a finished run and store it in `evaluations`.

success_rate  = completed tasks / planned tasks, as a fraction from 0 to 1.
cost_per_task = total run cost / planned tasks. Failed tasks also cost money.
Both are 0 when the run ended before any task was planned.

This measures task completion, not report quality (see `critic_score` for that).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from app.db.repositories import (
    EvaluationRepository,
    Record,
    RunRepository,
    TaskRepository,
    TaskStatus,
)

_RATE_PLACES = Decimal("0.0001")
_COST_PLACES = Decimal("0.00000001")


@dataclass(frozen=True, slots=True)
class Metrics:
    success_rate: Decimal
    total_cost_usd: Decimal
    cost_per_task: Decimal


def compute_metrics(tasks: Sequence[Record], total_cost_usd: Decimal) -> Metrics:
    planned = len(tasks)
    completed = sum(1 for task in tasks if task["status"] == TaskStatus.COMPLETED)
    if planned == 0:
        return Metrics(Decimal("0"), total_cost_usd, Decimal("0"))
    return Metrics(
        success_rate=(Decimal(completed) / planned).quantize(_RATE_PLACES),
        total_cost_usd=total_cost_usd,
        cost_per_task=(total_cost_usd / planned).quantize(_COST_PLACES),
    )


class Evaluator:
    def __init__(
        self, runs: RunRepository, tasks: TaskRepository, evaluations: EvaluationRepository
    ) -> None:
        self._runs = runs
        self._tasks = tasks
        self._evaluations = evaluations

    async def evaluate(self, run_id: uuid.UUID, user_id: uuid.UUID) -> Record | None:
        """Call once, after the last billed event. Returns the existing row if present."""
        existing = await self._evaluations.list_for_run(run_id, user_id)
        if existing:
            return existing[0]
        run = await self._runs.get(run_id, user_id)
        if run is None:
            return None
        metrics = compute_metrics(
            await self._tasks.list_for_run(run_id, user_id), run["cost_usd"]
        )
        return await self._evaluations.create(
            run_id, user_id, metrics.success_rate,
            metrics.total_cost_usd, metrics.cost_per_task,
        )

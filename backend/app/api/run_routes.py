"""Create and inspect research runs. Money values are JSON strings, to keep precision."""

import asyncio
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.deps import AuthUser
from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.repositories import Record, RunStatus
from app.graph.nodes import Dependencies
from app.graph.workflow import execute_run
from app.tracing.replay import replay_run
from app.tracing.tracer import clean_text

logger = get_logger(__name__)
router = APIRouter(tags=["runs"])


# ---- background execution -----------------------------------------------------


class TooManyRunsError(Exception):
    pass


class ShuttingDownError(Exception):
    pass


class RunManager:
    """Runs research as asyncio tasks in this process.

    Runs do not survive a restart, and the per-user limit is per process. Use a job
    queue with separate workers if you need either across processes.
    """

    def __init__(
        self,
        deps: Dependencies,
        execute: Callable[[Dependencies, uuid.UUID, uuid.UUID], Awaitable[None]] = execute_run,
    ) -> None:
        self._deps = deps
        self._execute = execute
        self._tasks: dict[asyncio.Task[None], tuple[uuid.UUID, uuid.UUID]] = {}
        self._active: Counter[uuid.UUID] = Counter()
        self._closing = False

    async def create_and_start(
        self, user_id: uuid.UUID, goal: str, budget_usd: Decimal, max_steps: int
    ) -> Record:
        if self._closing:
            raise ShuttingDownError
        if self._active[user_id] >= self._deps.settings.max_active_runs_per_user:
            raise TooManyRunsError
        self._active[user_id] += 1  # taken before awaiting, so requests cannot race past
        try:
            run = await self._deps.runs.create(user_id, goal, budget_usd, max_steps)
            if self._closing:
                await self._deps.runs.set_status(run["id"], user_id, RunStatus.FAILED)
                raise ShuttingDownError
        except BaseException:
            self._active[user_id] -= 1
            raise
        task = asyncio.create_task(
            self._execute(self._deps, run["id"], user_id), name=f"run-{run['id']}"
        )
        self._tasks[task] = (run["id"], user_id)
        task.add_done_callback(self._finished)
        return run

    def _finished(self, task: "asyncio.Task[None]") -> None:
        run_id, user_id = self._tasks.pop(task)
        self._active[user_id] -= 1
        if not task.cancelled() and task.exception() is not None:
            logger.error(
                "run_task_crashed", extra={"run_id": run_id}, exc_info=task.exception()
            )

    async def shutdown(self) -> None:
        """Cancel active runs; each records itself as failed."""
        self._closing = True
        active = dict(self._tasks)
        for task in active:
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)
        # A task cancelled before it started never ran its own cleanup. This update
        # changes nothing for runs that already reached a final status.
        for run_id, user_id in active.values():
            try:
                await self._deps.runs.set_status(run_id, user_id, RunStatus.FAILED)
            except Exception:
                logger.exception("run_cleanup_failed", extra={"run_id": run_id})


def get_dependencies(request: Request) -> Dependencies:
    return request.app.state.deps


def get_run_manager(request: Request) -> RunManager:
    return request.app.state.run_manager


Deps = Annotated[Dependencies, Depends(get_dependencies)]
Manager = Annotated[RunManager, Depends(get_run_manager)]


# ---- schemas ------------------------------------------------------------------


class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: str = Field(min_length=10, max_length=4000)
    budget_usd: Decimal | None = Field(None, gt=0, decimal_places=4)
    max_steps: int | None = Field(None, ge=1)

    @field_validator("goal")
    @classmethod
    def _clean_goal(cls, value: str) -> str:
        value = clean_text(value).strip()
        if len(value) < 10:
            raise ValueError("Goal must contain at least 10 characters")
        return value


class RunOut(BaseModel):
    id: uuid.UUID
    goal: str
    status: str
    budget_usd: Decimal
    max_steps: int
    steps_used: int
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal
    created_at: datetime
    updated_at: datetime


class RunList(BaseModel):
    items: list[RunOut]
    limit: int
    offset: int


class TaskOut(BaseModel):
    id: uuid.UUID
    title: str
    description: str
    depends_on: list[uuid.UUID] | None
    status: str
    output: str | None
    created_at: datetime


class SourceOut(BaseModel):
    id: uuid.UUID | int
    task_id: uuid.UUID | None
    url: str
    title: str | None
    snippet: str | None
    created_at: datetime


class ReportOut(BaseModel):
    version: int
    content_md: str
    critic_score: float | None
    critic_feedback: str | None
    created_at: datetime


class EvaluationOut(BaseModel):
    success_rate: Decimal
    total_cost_usd: Decimal
    cost_per_task: Decimal
    created_at: datetime


class RunDetail(RunOut):
    tasks: list[TaskOut]
    sources: list[SourceOut]
    reports: list[ReportOut]
    evaluation: EvaluationOut | None


class TraceEventOut(BaseModel):
    id: uuid.UUID | int
    run_id: uuid.UUID
    step_index: int
    agent_name: str
    event_type: str
    input_payload: Any
    output_payload: Any
    model_used: str | None
    tokens_in: int | None
    tokens_out: int | None
    cost_usd: Decimal | None
    latency_ms: int | None
    created_at: datetime


class TotalsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    events: int
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal
    latency_ms: int


class ReplayOut(BaseModel):
    run: RunOut
    events: list[TraceEventOut]
    totals: TotalsOut
    by_agent: dict[str, TotalsOut]
    missing_steps: list[int]


class EvalSummaryOut(BaseModel):
    summary: list[dict[str, Any]]  # columns are defined by the eval_summary view


def _not_found() -> HTTPException:
    # Same answer for "missing" and "someone else's", so run ids cannot be probed.
    return HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")


# ---- routes -------------------------------------------------------------------


@router.post("/runs", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
async def create_run(body: RunCreate, user: AuthUser, manager: Manager) -> Record:
    settings = get_settings()
    budget = body.budget_usd if body.budget_usd is not None else settings.default_budget_usd
    max_steps = body.max_steps if body.max_steps is not None else settings.default_max_steps
    if budget > settings.max_budget_usd:
        raise HTTPException(422, f"budget_usd cannot exceed {settings.max_budget_usd}")
    if max_steps > settings.max_steps_limit:
        raise HTTPException(422, f"max_steps cannot exceed {settings.max_steps_limit}")
    try:
        return await manager.create_and_start(user.id, body.goal, budget, max_steps)
    except TooManyRunsError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many active runs"
        ) from exc
    except ShuttingDownError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Server is shutting down"
        ) from exc


@router.get("/runs", response_model=RunList)
async def list_runs(
    user: AuthUser,
    deps: Deps,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> dict[str, Any]:
    items = await deps.runs.list_for_user(user.id, limit, offset)
    return {"items": items, "limit": limit, "offset": offset}


@router.get("/runs/{run_id}", response_model=RunDetail)
async def get_run(run_id: uuid.UUID, user: AuthUser, deps: Deps, request: Request) -> Record:
    run = await deps.runs.get(run_id, user.id)
    if run is None:
        raise _not_found()
    tasks, sources, reports, evaluations = await asyncio.gather(
        deps.tasks.list_for_run(run_id, user.id),
        deps.sources.list_for_run(run_id, user.id),
        deps.reports.list_for_run(run_id, user.id),
        request.app.state.evaluations.list_for_run(run_id, user.id),
    )
    return {**run, "tasks": tasks, "sources": sources, "reports": reports,
            "evaluation": evaluations[0] if evaluations else None}


@router.get("/runs/{run_id}/replay", response_model=ReplayOut)
async def get_replay(
    run_id: uuid.UUID, user: AuthUser, deps: Deps, request: Request
) -> dict[str, Any]:
    timeline = await replay_run(run_id, user.id, deps.runs, request.app.state.traces)
    if timeline is None:
        raise _not_found()
    return {
        "run": timeline.run,
        "events": timeline.events,
        "totals": TotalsOut.model_validate(timeline.totals),
        "by_agent": {k: TotalsOut.model_validate(v) for k, v in timeline.by_agent.items()},
        "missing_steps": timeline.missing_steps,
    }


@router.get("/evals", response_model=EvalSummaryOut)
async def get_evals(user: AuthUser, request: Request) -> dict[str, Any]:
    return {"summary": await request.app.state.evaluations.summary_for_user(user.id)}

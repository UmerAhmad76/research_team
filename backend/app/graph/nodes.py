"""Node logic: call agents through the ExecutionGuard and persist their results."""

import uuid
from dataclasses import dataclass
from functools import partial
from typing import Any

import httpx

from app.agents import LLM
from app.agents.critic import critique
from app.agents.planner import plan
from app.agents.researcher import research
from app.agents.writer import CitedSource, TaskFindings, write_report
from app.core.config import Settings
from app.core.errors import RunHaltedError, ToolError
from app.core.logging import get_logger
from app.evals.evaluator import Evaluator
from app.db.repositories import (
    NewSource,
    NewTask,
    Record,
    ReportVersionRepository,
    RunRepository,
    SourceRepository,
    TaskRepository,
    TaskStatus,
)
from app.graph.state import RunState
from app.guards.execution_guard import ExecutionGuard, RunContext
from app.tools.tavily_search import SearchResult, TavilySearch
from app.tools.url_fetcher import Page, URLFetcher
from app.tracing.tracer import Tracer, clean_text

logger = get_logger(__name__)


class ResearchFailedError(Exception):
    """No sub-task produced findings, so there is nothing to write about."""


@dataclass(slots=True)
class Dependencies:
    settings: Settings
    runs: RunRepository
    tasks: TaskRepository
    sources: SourceRepository
    reports: ReportVersionRepository
    tracer: Tracer
    guard: ExecutionGuard
    search: TavilySearch
    fetcher: URLFetcher
    evaluator: Evaluator | None = None


def _context(state: RunState) -> RunContext:
    return RunContext(state["run_id"], state["user_id"])


def _require(value: Any) -> Any:
    """Repositories return a falsy value when a tenant-scoped write matches nothing."""
    if not value:
        raise PermissionError("Database write did not match a run owned by this user")
    return value


class GraphNodes:
    def __init__(self, deps: Dependencies) -> None:
        self.deps = deps

    def _llm(self, ctx: RunContext) -> LLM:
        return partial(self.deps.guard.call_llm, ctx)

    async def planner(self, state: RunState) -> dict[str, Any]:
        ctx = _context(state)
        planned = await plan(self._llm(ctx), state["goal"], self.deps.settings.llm_max_tokens)
        ids = {task.key: uuid.uuid4() for task in planned}
        _require(await self.deps.tasks.create_many(ctx.run_id, ctx.user_id, [
            NewTask(
                id=ids[t.key],
                title=clean_text(t.title),
                description=clean_text(t.description),
                depends_on=tuple(ids[key] for key in dict.fromkeys(t.depends_on)),
            )
            for t in planned
        ]))
        return {}

    async def research_task(
        self, state: RunState, task: Record, dependencies: list[Record]
    ) -> Record:
        """Run one sub-task and commit it at once. Returns the updated task."""
        ctx, deps = _context(state), self.deps
        _require(await deps.tasks.set_status(
            task["id"], ctx.run_id, ctx.user_id, TaskStatus.RUNNING
        ))

        async def search(query: str) -> list[SearchResult]:
            return await deps.guard.run_tool(
                ctx, "researcher", "tavily_search",
                {"task_id": task["id"], "query": query},
                partial(deps.search.search, query),
                lambda found: {"urls": [r.url for r in found]},
            )

        async def fetch(url: str) -> Page:
            return await deps.guard.run_tool(
                ctx, "researcher", "url_fetch", {"task_id": task["id"], "url": url},
                partial(deps.fetcher.fetch, url),
                lambda page: {"url": page.url, "title": page.title, "chars": len(page.text)},
            )

        try:
            result = await research(
                self._llm(ctx), search, fetch, state["goal"], task["title"],
                task["description"],
                [(d["title"], d["output"] or "") for d in dependencies],
                deps.settings.llm_max_tokens,
            )
        except BaseException as exc:
            # Also covers cancellation, so no task is left "running".
            reason = exc.message if isinstance(exc, RunHaltedError) else type(exc).__name__
            await self.fail_task(state, task, f"Research failed: {reason}")
            raise
        findings = clean_text(result.findings)
        _require(await deps.tasks.complete_with_sources(
            task["id"], ctx.run_id, ctx.user_id, findings,
            [
                NewSource(clean_text(s.url), clean_text(s.title)[:500], clean_text(s.snippet))
                for s in result.sources
                # Very long URLs can exceed the unique index's row size limit.
                if len(s.url) <= 2000 and _is_web_url(s.url)
            ],
        ))
        return {**task, "status": TaskStatus.COMPLETED.value, "output": findings}

    async def fail_task(self, state: RunState, task: Record, reason: str) -> Record:
        ctx = _context(state)
        await self.deps.tasks.set_status(
            task["id"], ctx.run_id, ctx.user_id, TaskStatus.FAILED, clean_text(reason)
        )
        return {**task, "status": TaskStatus.FAILED.value, "output": reason}

    async def _evidence(self, ctx: RunContext) -> tuple[list[TaskFindings], list[CitedSource]]:
        tasks = await self.deps.tasks.list_for_run(ctx.run_id, ctx.user_id)
        sources = await self.deps.sources.list_for_run(ctx.run_id, ctx.user_id)
        # Sort by stable keys so writer and critic get the same source numbers. Take
        # sources from each task in turn so that a source limit does not drop whole tasks.
        grouped: dict[uuid.UUID, list[Record]] = {}
        for source in sorted(sources, key=lambda s: (str(s["task_id"]), s["url"])):
            grouped.setdefault(source["task_id"], []).append(source)
        ordered = [
            group[rank]
            for rank in range(max(map(len, grouped.values()), default=0))
            for group in grouped.values()
            if rank < len(group)
        ]
        return (
            [
                TaskFindings(t["title"], t["output"] or "", t["status"] == TaskStatus.COMPLETED)
                for t in tasks
            ],
            [CitedSource(s["url"], s["title"] or s["url"]) for s in ordered],
        )

    async def writer(self, state: RunState) -> dict[str, Any]:
        ctx = _context(state)
        findings, sources = await self._evidence(ctx)
        version = state.get("report_version", 0) + 1
        report = clean_text(await write_report(
            self._llm(ctx), state["goal"], findings, sources,
            self.deps.settings.llm_max_tokens,
            previous_draft=state.get("report_md"), feedback=state.get("critic_feedback"),
        ))
        _require(await self.deps.reports.create(ctx.run_id, ctx.user_id, version, report))
        return {"report_version": version, "report_md": report}

    async def critic(self, state: RunState) -> dict[str, Any]:
        ctx = _context(state)
        findings, sources = await self._evidence(ctx)
        verdict = await critique(
            self._llm(ctx), state["goal"], state["report_md"], findings, sources,
            self.deps.settings.critic_pass_score, self.deps.settings.llm_max_tokens,
        )
        # Round down to the stored precision so rounding never turns a fail into a pass.
        score = int(verdict.score * 100) / 100
        feedback = clean_text(verdict.feedback)
        _require(await self.deps.reports.set_critique(
            ctx.run_id, ctx.user_id, state["report_version"], score, feedback
        ))
        return {"critic_score": score, "critic_passed": verdict.passed,
                "critic_feedback": feedback}


def _is_web_url(url: str) -> bool:
    try:
        return httpx.URL(url).scheme in ("http", "https")
    except httpx.InvalidURL:
        return False

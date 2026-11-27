"""Planner -> parallel researchers -> Writer <-> Critic."""

import asyncio
import uuid
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.core.errors import RunCancelledError, RunHaltedError
from app.core.logging import get_logger
from app.db.repositories import NewTraceEvent, Record, RunStatus, TaskStatus
from app.graph.nodes import Dependencies, GraphNodes, ResearchFailedError
from app.graph.state import RunState

logger = get_logger(__name__)


async def run_research(nodes: GraphNodes, state: RunState) -> dict[str, Any]:
    """Run the task DAG in waves. Tasks in a wave run concurrently (bounded)."""
    all_tasks = await nodes.deps.tasks.list_for_run(state["run_id"], state["user_id"])
    done: dict[uuid.UUID, Record] = {}
    pending = {task["id"]: task for task in all_tasks}
    semaphore = asyncio.Semaphore(nodes.deps.settings.researcher_concurrency)

    async def bounded(task: Record) -> Record:
        async with semaphore:
            dependencies = [done[d] for d in task["depends_on"] or []]
            return await nodes.research_task(state, task, dependencies)

    while pending:
        # Skip tasks whose prerequisites failed.
        blocked = [
            t for t in pending.values()
            if any(d in done and done[d]["status"] == TaskStatus.FAILED
                   for d in t["depends_on"] or [])
        ]
        for task in blocked:
            done[task["id"]] = await nodes.fail_task(
                state, task, "Skipped: a prerequisite task failed"
            )
            del pending[task["id"]]
        if blocked:
            continue
        ready = [t for t in pending.values() if all(d in done for d in t["depends_on"] or [])]
        if not ready:
            raise ResearchFailedError("Task dependencies cannot be satisfied")
        # return_exceptions: one failure must not abandon or cancel its siblings.
        results = await asyncio.gather(*map(bounded, ready), return_exceptions=True)
        halted: RunHaltedError | None = None
        for task, result in zip(ready, results):
            del pending[task["id"]]
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
                if isinstance(result, RunHaltedError):
                    halted = result
                logger.warning(
                    "research_task_failed",
                    extra={"run_id": state["run_id"], "task_id": task["id"],
                           "error_type": type(result).__name__},
                )
                done[task["id"]] = {**task, "status": TaskStatus.FAILED.value, "output": None}
            else:
                done[task["id"]] = result
        if halted is not None:  # completed siblings are already saved
            for task in pending.values():
                await nodes.fail_task(state, task, f"Not run: {halted.message}")
            raise halted

    if not any(t["status"] == TaskStatus.COMPLETED for t in done.values()):
        raise ResearchFailedError("Every research task failed")
    return {}


def build_workflow(nodes: GraphNodes) -> CompiledStateGraph:
    settings = nodes.deps.settings

    async def researchers(state: RunState) -> dict[str, Any]:
        return await run_research(nodes, state)

    def after_critic(state: RunState) -> str:
        if (state["critic_passed"]
                or state["report_version"] >= settings.max_report_versions):
            return END
        return "writer"

    graph = StateGraph(RunState)
    graph.add_node("planner", nodes.planner)
    graph.add_node("researchers", researchers)
    graph.add_node("writer", nodes.writer)
    graph.add_node("critic", nodes.critic)
    graph.add_edge(START, "planner")
    graph.add_edge("planner", "researchers")
    graph.add_edge("researchers", "writer")
    graph.add_edge("writer", "critic")
    graph.add_conditional_edges("critic", after_critic, {"writer": "writer", END: END})
    return graph.compile()


async def execute_run(deps: Dependencies, run_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Run a pending run to a final status. Call this from a background task.

    The run ends with exactly one status event: run_completed, run_failed or
    run_cancelled (unless the database itself is unreachable).
    """
    run = await deps.runs.claim(run_id, user_id)
    if run is None:
        logger.warning("run_not_claimable", extra={"run_id": run_id})
        return

    async def emit(event_type: str, payload: dict[str, Any]) -> None:
        # Status events bypass the guard so a halted run can still record why.
        await deps.tracer.record(run_id, user_id, NewTraceEvent(
            agent_name="system", event_type=event_type, output_payload=payload
        ))

    async def evaluate() -> None:
        # Runs before the final event, so clients that see it can read the evaluation.
        if deps.evaluator is None:
            return
        try:
            await deps.evaluator.evaluate(run_id, user_id)
        except Exception:  # scoring must never change how the run ended
            logger.exception("evaluation_failed", extra={"run_id": run_id})

    async def cancelled() -> None:
        await evaluate()
        await emit("run_cancelled", {})

    async def finish(status: RunStatus, payload: dict[str, Any]) -> None:
        if await deps.runs.set_status(run_id, user_id, status):
            await evaluate()
            await emit(f"run_{status.value}", payload)
        else:  # the run was cancelled while we were finishing
            await cancelled()

    try:
        await emit("run_started", {"goal": run["goal"]})
        workflow = build_workflow(GraphNodes(deps))
        final = await workflow.ainvoke(
            {"run_id": run_id, "user_id": user_id, "goal": run["goal"]},
            config={"recursion_limit": 10 + 2 * deps.settings.max_report_versions},
        )
        await finish(RunStatus.COMPLETED, {
            "report_version": final["report_version"],
            "critic_score": final["critic_score"],
            "critic_passed": final["critic_passed"],
        })
    except RunCancelledError:
        await cancelled()
    except RunHaltedError as exc:
        await finish(RunStatus.FAILED, {"reason": exc.code, "message": exc.message})
    except asyncio.CancelledError:  # server shutdown
        await asyncio.shield(finish(RunStatus.FAILED, {"reason": "interrupted"}))
        raise
    except Exception as exc:
        logger.exception("run_failed", extra={"run_id": run_id})
        # Only the error type is exposed to clients; details stay in the server log.
        await finish(RunStatus.FAILED, {"reason": type(exc).__name__})
    finally:
        deps.guard.discard(run_id)
        deps.tracer.discard(run_id)

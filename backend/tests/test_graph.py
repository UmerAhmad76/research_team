"""Workflow, evaluator and streaming tests with in-memory fakes."""

import asyncio
import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from tests.test_guards import FakeClaude, FakeStore, make_settings, reply

from app.api.stream_routes import event_stream
from app.core.errors import ToolError
from app.evals.evaluator import compute_metrics
from app.graph.nodes import Dependencies
from app.graph.workflow import execute_run
from app.guards.execution_guard import ExecutionGuard
from app.tools.tavily_search import SearchResult
from app.tracing.listener import RESYNC, TraceBroker
from app.tracing.tracer import Tracer


class World(FakeStore):
    """All repositories for one run, in memory."""

    def __init__(self, **limits):
        super().__init__(**limits)
        self.run_id, self.user_id = uuid.uuid4(), uuid.uuid4()
        self.run.update(status="pending", goal="Research something useful")
        self.tasks, self.sources, self.reports = {}, {}, {}

    # runs
    async def claim(self, run_id, user_id):
        if self.run["status"] != "pending":
            return None
        self.run["status"] = "running"
        return dict(self.run)

    async def set_status(self, *args):
        # RunRepository: (run_id, user_id, status)
        if len(args) == 3:
            if self.run["status"] not in ("pending", "running"):
                return False
            self.run["status"] = args[2].value
            return True
        # TaskRepository: (task_id, run_id, user_id, status, output=None)
        task = self.tasks[args[0]]
        task["status"] = args[3].value
        if len(args) > 4 and args[4] is not None:
            task["output"] = args[4]
        return True


class TaskStore:
    def __init__(self, world):
        self.world = world
        self.set_status = world.set_status

    async def create_many(self, run_id, user_id, new_tasks):
        for t in new_tasks:
            self.world.tasks[t.id] = {
                "id": t.id, "title": t.title, "description": t.description,
                "depends_on": list(t.depends_on), "status": "pending", "output": None,
            }
        return list(self.world.tasks.values())

    async def list_for_run(self, run_id, user_id):
        return [dict(t) for t in self.world.tasks.values()]

    async def complete_with_sources(self, task_id, run_id, user_id, output, sources):
        self.world.tasks[task_id].update(status="completed", output=output)
        for s in sources:
            self.world.sources.setdefault(
                s.url, {"url": s.url, "title": s.title, "task_id": task_id}
            )
        return True


class SourceStore:
    def __init__(self, world):
        self.world = world

    async def list_for_run(self, run_id, user_id):
        return list(self.world.sources.values())


class ReportStore:
    def __init__(self, world):
        self.world = world

    async def create(self, run_id, user_id, version, content_md):
        self.world.reports[version] = {"content_md": content_md, "score": None}
        return self.world.reports[version]

    async def set_critique(self, run_id, user_id, version, score, feedback):
        self.world.reports[version]["score"] = score
        return True


class Search:
    async def search(self, query):
        return [SearchResult("https://example.com/shared", "Shared", "snippet")]


class Fetcher:
    async def fetch(self, url):
        raise ToolError("offline")  # researchers must cope using search snippets


PLAN = {"tasks": [
    {"key": f"t{i}", "title": f"Task {i}", "description": "d", "depends_on": []}
    for i in range(1, 7)
]}
PLAN["tasks"][5]["depends_on"] = ["t1"]


class Script:
    """Answers each agent according to its system prompt."""

    def __init__(self, scores, failing_task=None, on_research=None):
        self.scores, self.failing_task = list(scores), failing_task
        self.on_research = on_research
        self.writer_prompts = []

    def __call__(self, **kw):
        system, prompt = kw["system"], kw["messages"][0]["content"]
        if system.startswith("You plan"):
            return reply(json.dumps(PLAN))
        if system.startswith("You write web"):
            if self.on_research:
                self.on_research()
            if self.failing_task and f"Task: {self.failing_task}\n" in prompt:
                return reply(stop_reason="max_tokens")
            return reply(json.dumps({"queries": ["a query"]}))
        if system.startswith("You are a careful"):
            return reply("A finding (https://example.com/shared)")
        if system.startswith("You write research"):
            self.writer_prompts.append(prompt)
            return reply("# Report\n\nText [1]")
        score = self.scores.pop(0)
        return reply(json.dumps({"score": score, "passed": True, "feedback": "Be clearer"}))


async def run(script, created=None, **limits):
    world = World(**limits)
    if created is not None:
        created.append(world)
    settings, tracer = make_settings(), Tracer(world)
    deps = Dependencies(
        settings=settings, runs=world, tasks=TaskStore(world), sources=SourceStore(world),
        reports=ReportStore(world), tracer=tracer,
        guard=ExecutionGuard(FakeClaude(script), world, tracer, settings),
        search=Search(), fetcher=Fetcher(),
    )
    await execute_run(deps, world.run_id, world.user_id)
    return world


def last_event(world):
    return world.events[-1][1]


@pytest.mark.asyncio
async def test_revises_until_the_critic_passes():
    script = Script([5, 8.0])
    world = await run(script)
    assert world.run["status"] == "completed"
    assert [r["score"] for r in world.reports.values()] == [5, 8.0]
    assert "Be clearer" in script.writer_prompts[1]
    assert len(world.sources) == 1 and "## Sources" in world.reports[2]["content_md"]
    assert [step for step, _ in world.events] == list(range(1, len(world.events) + 1))


@pytest.mark.asyncio
async def test_stops_after_three_versions_even_if_failing():
    world = await run(Script([1, 1, 1]))
    assert len(world.reports) == 3 and world.run["status"] == "completed"
    assert last_event(world).output_payload["critic_passed"] is False


@pytest.mark.asyncio
async def test_score_just_below_threshold_does_not_pass():
    world = await run(Script([7.999, 9]))
    assert len(world.reports) == 2


@pytest.mark.asyncio
async def test_one_failed_researcher_keeps_the_others():
    script = Script([9], failing_task="Task 1")
    world = await run(script)
    statuses = {t["title"]: t["status"] for t in world.tasks.values()}
    assert statuses["Task 1"] == statuses["Task 6"] == "failed"  # 6 depends on 1
    assert all(statuses[f"Task {i}"] == "completed" for i in range(2, 6))
    assert "RESEARCH FAILED" in script.writer_prompts[0]
    assert world.run["status"] == "completed"


@pytest.mark.asyncio
async def test_step_limit_fails_the_run():
    world = await run(Script([9]), max_steps=8)
    assert world.run["status"] == "failed"
    assert last_event(world).output_payload["reason"] == "step_limit_reached"
    assert all(t["status"] in ("completed", "failed") for t in world.tasks.values())


@pytest.mark.asyncio
async def test_cancellation_is_not_overwritten():
    worlds = []

    def cancel():
        worlds[0].run["status"] = "cancelled"

    world = await run(Script([9], on_research=cancel), created=worlds)
    assert world.run["status"] == "cancelled"
    assert last_event(world).event_type == "run_cancelled"
    assert not world.reports


def test_evaluation_metrics():
    tasks = [{"status": "completed"}, {"status": "completed"}, {"status": "failed"}]
    metrics = compute_metrics(tasks, Decimal("0.3"))
    assert metrics.success_rate == Decimal("0.6667")
    assert metrics.cost_per_task == Decimal("0.1")
    assert compute_metrics([], Decimal("0.1")).success_rate == 0


def trace(run_id, step, kind="llm_call"):
    return {
        "id": uuid.uuid4(), "run_id": run_id, "step_index": step, "agent_name": "a",
        "event_type": kind, "input_payload": {"text": "line1\nline2"}, "output_payload": {},
        "model_used": None, "tokens_in": 0, "tokens_out": 0, "cost_usd": Decimal("0"),
        "latency_ms": 0, "created_at": datetime.now(timezone.utc),
    }


class History:
    def __init__(self):
        self.rows, self.status = [], "running"

    async def list_for_run(self, run_id, user_id, after_step=0):
        return [r for r in self.rows if r["step_index"] > after_step]

    async def get(self, run_id, user_id):
        return {"status": self.status}


def open_stream(history, broker, run_id, user_id, last=0, grace=60.0, shutdown=None):
    return event_stream(
        run_id, user_id, last, broker, history, history,
        shutdown or asyncio.Event(), 0.02, grace,
    )


def step_of(chunk):
    return int(chunk.split("\n")[0].removeprefix("id: "))


@pytest.mark.asyncio
async def test_stream_has_no_gaps_or_duplicates_and_closes():
    run_id, user_id = uuid.uuid4(), uuid.uuid4()
    history, broker = History(), TraceBroker()
    history.rows = [trace(run_id, 1), trace(run_id, 2)]
    steps = []

    async def consume():
        async for chunk in open_stream(history, broker, run_id, user_id):
            if chunk.startswith("id: "):
                assert chunk.endswith("\n\n") and chunk.count("\n") == 3
                steps.append(step_of(chunk))

    consumer = asyncio.create_task(consume())
    await asyncio.sleep(0.01)
    history.rows += [trace(run_id, 3), trace(run_id, 4)]
    broker.publish({**history.rows[3], "user_id": user_id})  # 3 was missed: a gap
    broker.publish({**history.rows[2], "user_id": user_id})  # late duplicate
    await asyncio.sleep(0.01)
    history.rows.append(trace(run_id, 5, "run_completed"))
    for subscription in broker._subscribers[run_id]:
        subscription.publish(RESYNC)
    await asyncio.wait_for(consumer, 1)
    assert steps == [1, 2, 3, 4, 5]
    assert not broker._subscribers


@pytest.mark.asyncio
async def test_stream_resumes_and_gives_up_on_a_missing_final_event():
    run_id = uuid.uuid4()
    history = History()
    history.rows, history.status = [trace(run_id, 1), trace(run_id, 2)], "failed"
    stream = open_stream(history, TraceBroker(), run_id, uuid.uuid4(), last=1, grace=0.03)

    async def collect():
        return [c async for c in stream]

    chunks = await asyncio.wait_for(collect(), 1)
    assert [step_of(c) for c in chunks if c.startswith("id: ")] == [2]


@pytest.mark.asyncio
async def test_stream_ends_on_shutdown():
    broker, shutdown = TraceBroker(), asyncio.Event()
    stream = open_stream(History(), broker, uuid.uuid4(), uuid.uuid4(), shutdown=shutdown)

    async def collect():
        return [c async for c in stream]

    task = asyncio.create_task(collect())
    await asyncio.sleep(0.01)
    shutdown.set()
    await asyncio.wait_for(task, 1)
    assert not broker._subscribers

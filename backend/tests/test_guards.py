"""ExecutionGuard tests with in-memory fakes. No database, network or API keys.

Run from `backend/`:  python -m pytest
"""

import asyncio
import uuid
from decimal import Decimal
from types import SimpleNamespace

import anthropic
import httpx2  # the HTTP library used by the Anthropic SDK
import pytest

from app.agents import LLMRequest
from app.core.config import MODEL_PRICING, Settings
from app.core.errors import (
    BudgetExceededError,
    LLMRefusalError,
    LLMTruncatedError,
    RunCancelledError,
    StepLimitError,
)
from app.guards.execution_guard import ExecutionGuard, RunContext
from app.tracing.tracer import Tracer

PRIMARY, FALLBACK = "claude-sonnet-5-5", "claude-haiku-5-5"


def make_settings(**overrides) -> Settings:
    values = {
        "database_url": "postgresql://research_app:x@localhost/test",
        "jwt_secret_key": "k" * 64,
        "anthropic_api_key": "test",
        "tavily_api_key": "test",
        "primary_model": PRIMARY,
        "fallback_model": FALLBACK,
        "llm_retry_attempts": 3,
        "llm_retry_min_wait_seconds": 0,
        "llm_retry_max_wait_seconds": 0,
        "researcher_concurrency": 4,
        "critic_pass_score": 8.0,
        "max_report_versions": 3,
        **overrides,
    }
    return Settings(_env_file=None, **values)


class FakeStore:
    """Stands in for `runs` and `trace_events`, including the counter trigger."""

    def __init__(self, budget="5", max_steps=100):
        self.run = {
            "status": "running", "budget_usd": Decimal(budget), "max_steps": max_steps,
            "steps_used": 0, "cost_usd": Decimal("0"),
        }
        self.events = []

    async def get_guard_state(self, run_id, user_id):
        await asyncio.sleep(0)
        return dict(self.run)

    async def append(self, run_id, user_id, event):
        step = len(self.events) + 1
        await asyncio.sleep(0.001)  # without the Tracer lock, steps would collide
        self.events.append((step, event))
        self.run["steps_used"] += 1
        self.run["cost_usd"] += event.cost_usd
        return {"step_index": step}


def api_error(status: int) -> anthropic.APIStatusError:
    classes = {400: anthropic.BadRequestError, 401: anthropic.AuthenticationError,
               404: anthropic.NotFoundError, 429: anthropic.RateLimitError,
               500: anthropic.InternalServerError}
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return classes[status]("error", response=httpx2.Response(status, request=request), body=None)


def reply(text="ok", stop_reason="end_turn", tokens_in=1000, tokens_out=200):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
        usage=SimpleNamespace(
            input_tokens=tokens_in, output_tokens=tokens_out,
            cache_creation_input_tokens=0, cache_read_input_tokens=0,
        ),
    )


class FakeClaude:
    def __init__(self, behaviour=lambda **kwargs: reply()):
        self.behaviour = behaviour
        self.models = []
        self.messages = self

    def with_options(self, **_):
        return self

    async def create(self, **kwargs):
        self.models.append(kwargs["model"])
        await asyncio.sleep(0.002)
        result = self.behaviour(**kwargs)
        if isinstance(result, Exception):
            raise result
        return result


REQUEST = LLMRequest(agent_name="writer", system="s", prompt="p", max_tokens=1000)


def make_guard(store, claude):
    guard = ExecutionGuard(claude, store, Tracer(store), make_settings())
    return guard, RunContext(uuid.uuid4(), uuid.uuid4())


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"cost_usd": Decimal("5")}, BudgetExceededError),
        ({"steps_used": 100}, StepLimitError),
        ({"status": "cancelled"}, RunCancelledError),
    ],
)
@pytest.mark.asyncio
async def test_limits_block_the_call(change, error):
    store, claude = FakeStore(), FakeClaude()
    store.run.update(change)
    guard, ctx = make_guard(store, claude)
    with pytest.raises(error):
        await guard.call_llm(ctx, REQUEST)
    assert claude.models == []


@pytest.mark.asyncio
async def test_success_records_exact_cost_and_skips_thinking_blocks():
    store, claude = FakeStore(), FakeClaude()
    guard, ctx = make_guard(store, claude)
    result = await guard.call_llm(ctx, REQUEST)
    assert (result.text, result.model) == ("ok", PRIMARY)
    assert store.run["cost_usd"] == Decimal("0.004")  # 1000 * $2/M + 200 * $10/M


def test_haiku_long_prompt_pricing():
    pricing = MODEL_PRICING[FALLBACK]
    assert pricing.cost_usd(100_000, 0) == Decimal("0.01")
    assert pricing.cost_usd(100_001, 0) == Decimal("0.0500005")


@pytest.mark.parametrize("status", [429, 500])
@pytest.mark.asyncio
async def test_transient_errors_retry_then_fall_back(status):
    claude = FakeClaude(lambda **kw: api_error(status) if kw["model"] == PRIMARY else reply())
    store = FakeStore()
    guard, ctx = make_guard(store, claude)
    assert (await guard.call_llm(ctx, REQUEST)).model == FALLBACK
    assert claude.models == [PRIMARY] * 3 + [FALLBACK]
    assert [e.event_type for _, e in store.events] == ["llm_error"] * 3 + ["llm_call"]


@pytest.mark.asyncio
async def test_missing_model_falls_back_at_once():
    claude = FakeClaude(lambda **kw: api_error(404) if kw["model"] == PRIMARY else reply())
    guard, ctx = make_guard(FakeStore(), claude)
    await guard.call_llm(ctx, REQUEST)
    assert claude.models == [PRIMARY, FALLBACK]


@pytest.mark.parametrize("status", [400, 401])
@pytest.mark.asyncio
async def test_permanent_errors_do_not_fall_back(status):
    claude = FakeClaude(lambda **kw: api_error(status))
    guard, ctx = make_guard(FakeStore(), claude)
    with pytest.raises(anthropic.APIStatusError):
        await guard.call_llm(ctx, REQUEST)
    assert claude.models == [PRIMARY]


@pytest.mark.parametrize(
    ("stop_reason", "error"),
    [("refusal", LLMRefusalError), ("max_tokens", LLMTruncatedError)],
)
@pytest.mark.asyncio
async def test_unusable_billed_reply_is_recorded_and_not_repeated(stop_reason, error):
    store = FakeStore()
    claude = FakeClaude(lambda **kw: reply(stop_reason=stop_reason))
    guard, ctx = make_guard(store, claude)
    with pytest.raises(error):
        await guard.call_llm(ctx, REQUEST)
    assert claude.models == [PRIMARY]
    assert store.run["cost_usd"] == Decimal("0.004")


@pytest.mark.asyncio
async def test_uses_fallback_when_primary_does_not_fit():
    claude = FakeClaude()
    guard, ctx = make_guard(FakeStore(budget="0.005"), claude)
    await guard.call_llm(ctx, REQUEST)
    assert claude.models == [FALLBACK]


@pytest.mark.asyncio
async def test_parallel_calls_cannot_spend_the_same_budget():
    # Each primary call really costs $0.01; the budget covers only a few of them.
    def expensive(**kw):
        return reply(tokens_in=0, tokens_out=1000)

    store = FakeStore(budget="0.025")
    guard, ctx = make_guard(store, FakeClaude(expensive))
    results = await asyncio.gather(
        *(guard.call_llm(ctx, REQUEST) for _ in range(12)), return_exceptions=True
    )
    assert store.run["cost_usd"] <= store.run["budget_usd"]
    assert all(not isinstance(r, Exception) or isinstance(r, BudgetExceededError)
               for r in results)


@pytest.mark.asyncio
async def test_parallel_calls_respect_step_limit_and_keep_steps_sequential():
    store = FakeStore(max_steps=5)
    guard, ctx = make_guard(store, FakeClaude())
    results = await asyncio.gather(
        *(guard.call_llm(ctx, REQUEST) for _ in range(12)), return_exceptions=True
    )
    assert sum(not isinstance(r, Exception) for r in results) == 5
    assert sum(isinstance(r, StepLimitError) for r in results) == 7
    assert [step for step, _ in store.events] == [1, 2, 3, 4, 5]


@pytest.mark.asyncio
async def test_failed_tool_is_traced_and_releases_its_reservation():
    store = FakeStore()
    guard, ctx = make_guard(store, FakeClaude())

    async def broken():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await guard.run_tool(ctx, "researcher", "search", {}, broken, lambda r: {})
    assert store.events[0][1].event_type == "tool_error"
    ledger = guard._ledgers[ctx.run_id]
    assert (ledger.pending_steps, ledger.reserved_usd) == (0, 0)

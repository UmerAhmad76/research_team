"""Every LLM and tool call goes through here: limits, retries, fallback, cost, tracing.

Budget: besides the required `cost_usd >= budget_usd` check, each call reserves an
estimate of its maximum cost, so parallel calls cannot all spend the same remaining
money. A call that does not fit on the primary model uses the fallback if that fits;
otherwise it waits for in-flight calls, then raises BudgetExceededError.

Limits of this approach: reservations live in this process only; the input estimate
is a heuristic; and a failed request returns no usage, so any charge for it is not
recorded.
"""

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_random_exponential,
)

from app.agents import LLMRequest, LLMResult
from app.core.config import MODEL_PRICING, Settings
from app.core.errors import (
    BudgetExceededError,
    LLMError,
    LLMOutputError,
    LLMRefusalError,
    LLMTruncatedError,
    RunCancelledError,
    RunHaltedError,
    StepLimitError,
)
from app.core.logging import get_logger
from app.db.repositories import NewTraceEvent, RunRepository, RunStatus
from app.tracing.tracer import Tracer

logger = get_logger(__name__)
T = TypeVar("T")

_INPUT_OVERHEAD_TOKENS = 1_000  # covers hidden formatting and structured-output prompts


@dataclass(frozen=True, slots=True)
class RunContext:
    run_id: uuid.UUID
    user_id: uuid.UUID


class _Ledger:
    """In-flight spend and steps for one run."""

    def __init__(self) -> None:
        self.condition = asyncio.Condition()
        self.reserved_usd = Decimal("0")
        self.pending_steps = 0


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, (anthropic.APIConnectionError, LLMOutputError)):
        return True  # APIConnectionError includes timeouts
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code in (408, 409, 429) or exc.status_code >= 500
    return False


def _allows_fallback(exc: BaseException) -> bool:
    # 404 means the model is unavailable or retired. Other 4xx errors (bad request,
    # bad key, no permission) would fail the same way again, so they surface.
    return _is_transient(exc) or isinstance(exc, anthropic.NotFoundError)


def _output_schema(model: type[BaseModel]) -> dict[str, Any]:
    # transform_schema removes constraints the API rejects; Pydantic still checks them.
    return {"type": "json_schema", "schema": anthropic.transform_schema(model)}


def estimate_input_tokens(request: LLMRequest) -> int:
    """Deliberately high: about one token per two UTF-8 bytes, plus overhead."""
    size = len(request.system.encode()) + len(request.prompt.encode())
    if request.output_model is not None:
        size += len(json.dumps(request.output_model.model_json_schema()))
    return size // 2 + _INPUT_OVERHEAD_TOKENS


class ExecutionGuard:
    """Share one instance per process so reservations are seen by all callers."""

    def __init__(
        self,
        client: anthropic.AsyncAnthropic,
        runs: RunRepository,
        tracer: Tracer,
        settings: Settings,
    ) -> None:
        # Retries belong to tenacity; SDK retries would multiply them and skip checks.
        self._client = client.with_options(
            max_retries=0, timeout=settings.llm_timeout_seconds
        )
        self._runs = runs
        self._tracer = tracer
        self._settings = settings
        self._ledgers: dict[uuid.UUID, _Ledger] = {}

    def discard(self, run_id: uuid.UUID) -> None:
        self._ledgers.pop(run_id, None)

    # ---- limits -------------------------------------------------------------

    async def _read_state(self, ctx: RunContext) -> Mapping[str, Any]:
        """Raise if the run is cancelled, over budget or out of steps."""
        state = await self._runs.get_guard_state(ctx.run_id, ctx.user_id)
        if state is None or state["status"] == RunStatus.CANCELLED:
            raise RunCancelledError(ctx.run_id)
        if state["status"] != RunStatus.RUNNING:
            raise RunHaltedError(ctx.run_id, f"Run is not active: {state['status']}")
        if state["cost_usd"] >= state["budget_usd"]:
            raise BudgetExceededError(ctx.run_id, state["cost_usd"], state["budget_usd"])
        if state["steps_used"] >= state["max_steps"]:
            raise StepLimitError(ctx.run_id, state["steps_used"], state["max_steps"])
        return state

    async def check(self, ctx: RunContext) -> None:
        await self._read_state(ctx)

    async def _reserve(
        self, ctx: RunContext, costs: Mapping[str, Decimal]
    ) -> tuple[str, Decimal]:
        """Reserve one step and the cost of the first affordable model in `costs`."""
        ledger = self._ledgers.setdefault(ctx.run_id, _Ledger())
        async with ledger.condition:
            while True:
                state = await self._read_state(ctx)
                if state["steps_used"] + ledger.pending_steps < state["max_steps"]:
                    available = state["budget_usd"] - state["cost_usd"] - ledger.reserved_usd
                    for model, cost in costs.items():
                        if cost <= available:
                            ledger.reserved_usd += cost
                            ledger.pending_steps += 1
                            return model, cost
                    if ledger.pending_steps == 0:
                        raise BudgetExceededError(
                            ctx.run_id, state["cost_usd"], state["budget_usd"]
                        )
                # Wake on release; the timeout also notices cancellation.
                with suppress(TimeoutError):
                    await asyncio.wait_for(ledger.condition.wait(), 2.0)

    async def _release(self, ctx: RunContext, cost: Decimal) -> None:
        ledger = self._ledgers[ctx.run_id]
        async with ledger.condition:
            ledger.reserved_usd -= cost
            ledger.pending_steps -= 1
            ledger.condition.notify_all()

    # ---- LLM calls ------------------------------------------------------------

    async def call_llm(self, ctx: RunContext, request: LLMRequest) -> LLMResult:
        primary, fallback = self._settings.primary_model, self._settings.fallback_model
        try:
            return await self._with_retries(ctx, request, primary, fallback)
        except Exception as exc:
            if isinstance(exc, RunHaltedError) or not _allows_fallback(exc):
                raise
            logger.warning(
                "llm_fallback",
                extra={"run_id": ctx.run_id, "agent": request.agent_name,
                       "error_type": type(exc).__name__},
            )
            return await self._with_retries(ctx, request, fallback, None)

    async def _with_retries(
        self, ctx: RunContext, request: LLMRequest, model: str, cheaper: str | None
    ) -> LLMResult:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(self._settings.llm_retry_attempts),
            wait=wait_random_exponential(
                multiplier=self._settings.llm_retry_min_wait_seconds,
                min=self._settings.llm_retry_min_wait_seconds,
                max=self._settings.llm_retry_max_wait_seconds,
            ),
            retry=retry_if_exception(_is_transient),
            reraise=True,
        )
        async for attempt in retrying:
            with attempt:
                return await self._attempt(
                    ctx, request, model, cheaper, attempt.retry_state.attempt_number
                )
        raise AssertionError("unreachable")

    async def _attempt(
        self, ctx: RunContext, request: LLMRequest, model: str,
        cheaper: str | None, attempt: int,
    ) -> LLMResult:
        estimate = estimate_input_tokens(request)
        candidates = [model] + ([cheaper] if cheaper and cheaper != model else [])
        model, reserved = await self._reserve(
            ctx,
            {m: MODEL_PRICING[m].cost_usd(estimate, request.max_tokens) for m in candidates},
        )
        try:
            return await self._send(ctx, request, model, attempt)
        finally:
            # Runs after the trace row has updated cost_usd (or after a failure).
            await asyncio.shield(self._release(ctx, reserved))

    async def _send(
        self, ctx: RunContext, request: LLMRequest, model: str, attempt: int
    ) -> LLMResult:
        output_config: dict[str, Any] = {"effort": request.effort}
        if request.output_model is not None:
            output_config["format"] = _output_schema(request.output_model)
        input_payload = {
            "system": request.system, "prompt": request.prompt,
            "max_tokens": request.max_tokens, "effort": request.effort, "attempt": attempt,
        }
        started = time.perf_counter()

        def elapsed() -> int:
            return int((time.perf_counter() - started) * 1000)

        try:
            # No temperature/top_p/top_k: the 5.5 models reject or disallow them.
            response = await self._client.messages.create(
                model=model,
                max_tokens=request.max_tokens,
                system=request.system,
                messages=[{"role": "user", "content": request.prompt}],
                output_config=output_config,
            )
        except anthropic.APIError as exc:
            await self._tracer.record(ctx.run_id, ctx.user_id, NewTraceEvent(
                agent_name=request.agent_name, event_type="llm_error",
                input_payload=input_payload,
                output_payload={"error_type": type(exc).__name__,
                                "status_code": getattr(exc, "status_code", None)},
                model_used=model, latency_ms=elapsed(),
            ))
            raise

        usage = response.usage
        tokens_in = (
            usage.input_tokens
            + (usage.cache_creation_input_tokens or 0)
            + (usage.cache_read_input_tokens or 0)
        )
        tokens_out = usage.output_tokens  # includes thinking tokens
        # Thinking blocks may come first, so select by type.
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        parsed: BaseModel | None = None
        failure: LLMError | None = None
        if response.stop_reason == "refusal":
            failure = LLMRefusalError(f"{model} declined the {request.agent_name} request")
        elif response.stop_reason in ("max_tokens", "model_context_window_exceeded"):
            failure = LLMTruncatedError(f"Response was cut off: {response.stop_reason}")
        elif not text:
            failure = LLMOutputError("Response contained no text")
        elif request.output_model is not None:
            try:
                parsed = request.output_model.model_validate_json(text)
            except ValidationError as exc:
                failure = LLMOutputError(f"Invalid structured output: {exc.error_count()} errors")

        # Billed responses are recorded even if unusable. Shielded so that shutdown
        # cannot cancel the write after the money has been spent.
        await asyncio.shield(self._tracer.record(ctx.run_id, ctx.user_id, NewTraceEvent(
            agent_name=request.agent_name,
            event_type="llm_call" if failure is None else "llm_error",
            input_payload=input_payload,
            output_payload={
                "text": text, "stop_reason": response.stop_reason,
                "error": str(failure) if failure else None,
            },
            model_used=model, tokens_in=tokens_in, tokens_out=tokens_out,
            cost_usd=MODEL_PRICING[model].cost_usd(tokens_in, tokens_out),
            latency_ms=elapsed(),
        )))
        if failure is not None:
            raise failure
        return LLMResult(text=text, parsed=parsed, model=model)

    # ---- tool calls -------------------------------------------------------------

    async def run_tool(
        self,
        ctx: RunContext,
        agent_name: str,
        tool_name: str,
        input_payload: Mapping[str, Any],
        call: Callable[[], Awaitable[T]],
        summarize: Callable[[T], Mapping[str, Any]],
    ) -> T:
        """Run a tool as one traced step. Tool API fees are not part of `cost_usd`."""
        _, reserved = await self._reserve(ctx, {"tool": Decimal("0")})
        started = time.perf_counter()
        event_type, output = "tool_error", {}
        try:
            try:
                result = await call()
                event_type, output = "tool_call", dict(summarize(result))
                return result
            except Exception as exc:
                output = {"error_type": type(exc).__name__, "error": str(exc)}
                raise
            finally:
                await asyncio.shield(self._tracer.record(ctx.run_id, ctx.user_id, NewTraceEvent(
                    agent_name=agent_name, event_type=event_type,
                    input_payload={"tool": tool_name, **input_payload},
                    output_payload=output,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )))
        finally:
            await asyncio.shield(self._release(ctx, reserved))

"""GET /runs/{id}/stream: live trace events as Server-Sent Events.

Each message is `id: <step_index>` plus `data: <event JSON>`. Past events are sent
first. To resume, reconnect with the `Last-Event-ID` header. The stream ends after
the run's final event. Authentication uses the Authorization header, so browsers
need a fetch-based SSE client (native EventSource cannot set headers).
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from app.api.deps import AuthUser
from app.api.run_routes import TraceEventOut
from app.core.config import get_settings
from app.db.repositories import Record, RunRepository, RunStatus, TraceEventRepository
from app.tracing.listener import RESYNC, Subscription, TraceBroker

router = APIRouter(tags=["stream"])

TERMINAL_EVENTS = frozenset({"run_completed", "run_failed", "run_cancelled"})
_TERMINAL_STATUSES = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
)


def format_event(event: Record) -> str:
    payload = TraceEventOut.model_validate(event).model_dump_json()  # one line
    return f"id: {event['step_index']}\ndata: {payload}\n\n"


async def _next_message(
    subscription: Subscription, shutdown: asyncio.Event, timeout: float
) -> object:
    """Return a queued message, or None on timeout or shutdown."""
    getter = asyncio.ensure_future(subscription.queue.get())
    stopper = asyncio.ensure_future(shutdown.wait())
    try:
        done, _ = await asyncio.wait(
            {getter, stopper}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        return getter.result() if getter in done else None
    finally:
        getter.cancel()
        stopper.cancel()


async def event_stream(
    run_id: uuid.UUID,
    user_id: uuid.UUID,
    last_step: int,
    broker: TraceBroker,
    runs: RunRepository,
    traces: TraceEventRepository,
    shutdown: asyncio.Event,
    heartbeat: float,
    final_event_grace: float,
) -> AsyncIterator[str]:
    # Subscribe BEFORE reading history, so nothing can fall between the two.
    subscription = broker.subscribe(run_id, user_id)
    loop = asyncio.get_running_loop()
    finished_since: float | None = None
    reload = True
    try:
        yield "retry: 3000\n\n"
        while not shutdown.is_set():
            if reload:
                reload = False
                for event in await traces.list_for_run(run_id, user_id, last_step):
                    last_step = event["step_index"]
                    yield format_event(event)
                    if event["event_type"] in TERMINAL_EVENTS:
                        return
            message = await _next_message(subscription, shutdown, heartbeat)
            if message is None:
                if shutdown.is_set():
                    return
                yield ": keep-alive\n\n"
                run = await runs.get(run_id, user_id)
                if run is None:
                    return
                # Reloading also covers a lost notification. If a finished run never
                # gets its final event (for example after a crash), stop waiting.
                reload = True
                if run["status"] in _TERMINAL_STATUSES:
                    if finished_since is None:
                        finished_since = loop.time()
                    elif loop.time() - finished_since >= final_event_grace:
                        return
            elif message == RESYNC:
                reload = True
            elif message["step_index"] > last_step + 1:
                reload = True  # a gap: load from the database, in order
            elif message["step_index"] == last_step + 1:
                last_step = message["step_index"]
                yield format_event(message)
                if message["event_type"] in TERMINAL_EVENTS:
                    return
    finally:
        broker.unsubscribe(subscription)


@router.get("/runs/{run_id}/stream")
async def stream_run(
    run_id: uuid.UUID,
    user: AuthUser,
    request: Request,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    state = request.app.state
    run = await state.deps.runs.get(run_id, user.id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")
    last_step = 0
    if last_event_id is not None:
        # The upper bound keeps the value inside PostgreSQL's integer range.
        if not (last_event_id.isascii() and last_event_id.isdigit()
                and len(last_event_id) <= 9):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid Last-Event-ID")
        last_step = int(last_event_id)
    settings = get_settings()
    return StreamingResponse(
        event_stream(
            run_id, user.id, last_step, state.broker, state.deps.runs, state.traces,
            state.shutdown_event, settings.sse_heartbeat_seconds,
            settings.llm_timeout_seconds + 30,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

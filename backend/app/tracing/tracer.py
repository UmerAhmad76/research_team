"""Append-only writer for `trace_events` with sequential `step_index` values."""

import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import asyncpg

from app.db.repositories import NewTraceEvent, Record, TraceEventRepository

MAX_PAYLOAD_STRING = 20_000
_MAX_COLLISION_RETRIES = 5


def clean_text(value: str) -> str:
    """Remove characters PostgreSQL cannot store (NUL and lone surrogates)."""
    return value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def sanitize(value: Any) -> Any:
    """Clean and bound a JSON payload."""
    if isinstance(value, str):
        text = clean_text(value)
        if len(text) > MAX_PAYLOAD_STRING:
            return f"{text[:MAX_PAYLOAD_STRING]}...[truncated {len(text) - MAX_PAYLOAD_STRING} chars]"
        return text
    if isinstance(value, Mapping):
        return {clean_text(str(k)): sanitize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(item) for item in value]
    return value


class Tracer:
    """Share one instance per process: it owns the per-run locks."""

    def __init__(self, repository: TraceEventRepository) -> None:
        self._repository = repository
        self._locks: dict[uuid.UUID, asyncio.Lock] = {}

    async def record(
        self, run_id: uuid.UUID, user_id: uuid.UUID, event: NewTraceEvent
    ) -> Record:
        event = replace(
            event,
            input_payload=sanitize(event.input_payload),
            output_payload=sanitize(event.output_payload),
        )
        async with self._locks.setdefault(run_id, asyncio.Lock()):
            for attempt in range(1, _MAX_COLLISION_RETRIES + 1):
                try:
                    row = await self._repository.append(run_id, user_id, event)
                    break
                except asyncpg.UniqueViolationError:
                    # Another process took this step_index; recompute and try again.
                    if attempt == _MAX_COLLISION_RETRIES:
                        raise
        if row is None:
            raise PermissionError("Run does not exist or is not owned by this user")
        return row

    def discard(self, run_id: uuid.UUID) -> None:
        """Free the lock once a run has finished and no writers remain."""
        self._locks.pop(run_id, None)

"""Async SQL repositories.

Tenant isolation: every query on run-owned data takes `user_id` and filters on it.
Child tables have no `user_id`, so they are scoped through `runs`. A write for a run
the user does not own affects no rows and returns None (or an empty result).
The only exceptions are the `users` lookups needed to authenticate.

`runs.steps_used`, `tokens_in`, `tokens_out` and `cost_usd` belong to the
`trace_events` trigger. Nothing here writes them.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any

import asyncpg

Record = dict[str, Any]


# These values must match any CHECK constraints or enum types in the database.
class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class NewTask:
    """`id` is set by the caller so `depends_on` can refer to sibling tasks."""

    title: str
    description: str
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    depends_on: tuple[uuid.UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class NewSource:
    url: str
    title: str | None = None
    snippet: str | None = None


@dataclass(frozen=True, slots=True)
class NewTraceEvent:
    agent_name: str
    event_type: str
    input_payload: Mapping[str, Any] = field(default_factory=dict)
    output_payload: Mapping[str, Any] = field(default_factory=dict)
    model_used: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: Decimal = Decimal("0")
    latency_ms: int = 0


def _one(row: asyncpg.Record | None) -> Record | None:
    return dict(row) if row is not None else None


def _many(rows: Sequence[asyncpg.Record]) -> list[Record]:
    return [dict(row) for row in rows]


class _Repository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool


class UserRepository(_Repository):
    async def create(self, email: str, password_hash: str) -> Record | None:
        """Create a user, or return None if the email is already registered."""
        try:
            async with self._pool.acquire() as conn, conn.transaction():
                # Serialises concurrent sign-ups for one email, even without UNIQUE.
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", email)
                row = await conn.fetchrow(
                    """
                    INSERT INTO users (email, password_hash)
                    SELECT $1::text, $2::text
                    WHERE NOT EXISTS (SELECT 1 FROM users WHERE lower(email) = lower($1::text))
                    RETURNING id, email, created_at
                    """,
                    email,
                    password_hash,
                )
        except asyncpg.UniqueViolationError:
            return None
        return _one(row)

    async def get_by_email(self, email: str) -> Record | None:
        """Authentication only: includes `password_hash`."""
        return _one(await self._pool.fetchrow(
            "SELECT id, email, password_hash, created_at FROM users "
            "WHERE lower(email) = lower($1)",
            email,
        ))

    async def get_by_id(self, user_id: uuid.UUID) -> Record | None:
        return _one(await self._pool.fetchrow(
            "SELECT id, email, created_at FROM users WHERE id = $1", user_id
        ))


_RUN_COLUMNS = (
    "id, user_id, goal, status, budget_usd, max_steps, steps_used, "
    "tokens_in, tokens_out, cost_usd, created_at, updated_at"
)


class RunRepository(_Repository):
    async def create(
        self, user_id: uuid.UUID, goal: str, budget_usd: Decimal, max_steps: int
    ) -> Record:
        row = await self._pool.fetchrow(
            f"""
            INSERT INTO runs (user_id, goal, status, budget_usd, max_steps)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING {_RUN_COLUMNS}
            """,
            user_id, goal, RunStatus.PENDING.value, budget_usd, max_steps,
        )
        return dict(row)

    async def get(self, run_id: uuid.UUID, user_id: uuid.UUID) -> Record | None:
        return _one(await self._pool.fetchrow(
            f"SELECT {_RUN_COLUMNS} FROM runs WHERE id = $1 AND user_id = $2",
            run_id, user_id,
        ))

    async def list_for_user(
        self, user_id: uuid.UUID, limit: int = 20, offset: int = 0
    ) -> list[Record]:
        return _many(await self._pool.fetch(
            f"""
            SELECT {_RUN_COLUMNS} FROM runs
            WHERE user_id = $1
            ORDER BY created_at DESC, id DESC
            LIMIT $2 OFFSET $3
            """,
            user_id, limit, offset,
        ))

    async def get_guard_state(self, run_id: uuid.UUID, user_id: uuid.UUID) -> Record | None:
        """Fresh limits and counters, read before every LLM call."""
        return _one(await self._pool.fetchrow(
            """
            SELECT status, budget_usd, max_steps, steps_used, cost_usd
            FROM runs WHERE id = $1 AND user_id = $2
            """,
            run_id, user_id,
        ))

    async def claim(self, run_id: uuid.UUID, user_id: uuid.UUID) -> Record | None:
        """Atomically move pending -> running, so only one worker executes a run."""
        return _one(await self._pool.fetchrow(
            f"""
            UPDATE runs SET status = 'running', updated_at = now()
            WHERE id = $1 AND user_id = $2 AND status = 'pending'
            RETURNING {_RUN_COLUMNS}
            """,
            run_id, user_id,
        ))

    async def set_status(
        self, run_id: uuid.UUID, user_id: uuid.UUID, status: RunStatus
    ) -> bool:
        """Change an active run's status. Completed, failed and cancelled are final."""
        row = await self._pool.fetchrow(
            """
            UPDATE runs SET status = $3, updated_at = now()
            WHERE id = $1 AND user_id = $2
              AND status IN ('pending', 'running')
            RETURNING id
            """,
            run_id, user_id, status.value,
        )
        return row is not None

    async def cancel(self, run_id: uuid.UUID, user_id: uuid.UUID) -> bool:
        return await self.set_status(run_id, user_id, RunStatus.CANCELLED)


_TASK_COLUMNS = "id, run_id, title, description, depends_on, status, output, created_at"
_TASK_COLUMNS_T = ", ".join(f"t.{column}" for column in _TASK_COLUMNS.split(", "))


class TaskRepository(_Repository):
    async def create_many(
        self, run_id: uuid.UUID, user_id: uuid.UUID, tasks: Sequence[NewTask]
    ) -> list[Record]:
        """Insert a whole plan atomically. Returns [] if the run is not the user's."""
        created: list[Record] = []
        async with self._pool.acquire() as conn, conn.transaction():
            for task in tasks:
                row = await conn.fetchrow(
                    f"""
                    INSERT INTO tasks (id, run_id, title, description, depends_on, status)
                    SELECT $1::uuid, r.id, $4::text, $5::text, $6::uuid[], $7
                    FROM runs r WHERE r.id = $2 AND r.user_id = $3
                    RETURNING {_TASK_COLUMNS}
                    """,
                    task.id, run_id, user_id, task.title, task.description,
                    list(task.depends_on), TaskStatus.PENDING.value,
                )
                if row is None:
                    return []  # ownership fails for the first row, so nothing was written
                created.append(dict(row))
        return created

    async def list_for_run(self, run_id: uuid.UUID, user_id: uuid.UUID) -> list[Record]:
        return _many(await self._pool.fetch(
            f"""
            SELECT {_TASK_COLUMNS_T}
            FROM tasks t JOIN runs r ON r.id = t.run_id
            WHERE t.run_id = $1 AND r.user_id = $2
            ORDER BY t.created_at, t.id
            """,
            run_id, user_id,
        ))

    async def set_status(
        self,
        task_id: uuid.UUID,
        run_id: uuid.UUID,
        user_id: uuid.UUID,
        status: TaskStatus,
        output: str | None = None,
    ) -> bool:
        row = await self._pool.fetchrow(
            """
            UPDATE tasks t SET status = $4, output = COALESCE($5, t.output)
            FROM runs r
            WHERE t.id = $1 AND t.run_id = $2 AND r.id = t.run_id AND r.user_id = $3
            RETURNING t.id
            """,
            task_id, run_id, user_id, status.value, output,
        )
        return row is not None

    async def complete_with_sources(
        self,
        task_id: uuid.UUID,
        run_id: uuid.UUID,
        user_id: uuid.UUID,
        output: str,
        sources: Sequence[NewSource],
    ) -> bool:
        """Commit one researcher's output and sources together, independently of others."""
        async with self._pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """
                UPDATE tasks t SET status = $4, output = $5
                FROM runs r
                WHERE t.id = $1 AND t.run_id = $2 AND r.id = t.run_id AND r.user_id = $3
                RETURNING t.id
                """,
                task_id, run_id, user_id, TaskStatus.COMPLETED.value, output,
            )
            if row is None:
                return False
            # A fixed insert order prevents deadlocks between parallel researchers
            # that found the same URLs.
            for source in sorted(sources, key=lambda s: s.url):
                await _insert_source(conn, run_id, user_id, task_id, source)
        return True


_SOURCE_COLUMNS = "id, run_id, task_id, url, title, snippet, created_at"


async def _insert_source(
    conn: asyncpg.Connection | asyncpg.Pool,
    run_id: uuid.UUID,
    user_id: uuid.UUID,
    task_id: uuid.UUID,
    source: NewSource,
) -> asyncpg.Record | None:
    # The join also checks that the task belongs to this run.
    return await conn.fetchrow(
        f"""
        INSERT INTO sources (run_id, task_id, url, title, snippet)
        SELECT r.id, t.id, $4::text, $5::text, $6::text
        FROM runs r JOIN tasks t ON t.run_id = r.id
        WHERE r.id = $1 AND r.user_id = $2 AND t.id = $3
        ON CONFLICT DO NOTHING
        RETURNING {_SOURCE_COLUMNS}
        """,
        run_id, user_id, task_id, source.url, source.title, source.snippet,
    )


class SourceRepository(_Repository):
    async def add(
        self, run_id: uuid.UUID, user_id: uuid.UUID, task_id: uuid.UUID, source: NewSource
    ) -> Record | None:
        """Return None for a duplicate URL, or a run/task the user does not own."""
        return _one(await _insert_source(self._pool, run_id, user_id, task_id, source))

    async def list_for_run(self, run_id: uuid.UUID, user_id: uuid.UUID) -> list[Record]:
        return _many(await self._pool.fetch(
            """
            SELECT s.id, s.run_id, s.task_id, s.url, s.title, s.snippet, s.created_at
            FROM sources s JOIN runs r ON r.id = s.run_id
            WHERE s.run_id = $1 AND r.user_id = $2
            ORDER BY s.created_at, s.url
            """,
            run_id, user_id,
        ))


_TRACE_COLUMNS = (
    "id, run_id, step_index, agent_name, event_type, input_payload, output_payload, "
    "model_used, tokens_in, tokens_out, cost_usd, latency_ms, created_at"
)
_TRACE_COLUMNS_E = ", ".join(f"e.{column}" for column in _TRACE_COLUMNS.split(", "))


class TraceEventRepository(_Repository):
    """Append-only: there are deliberately no update or delete methods."""

    async def append(
        self, run_id: uuid.UUID, user_id: uuid.UUID, event: NewTraceEvent
    ) -> Record | None:
        """Insert with the next `step_index` (starting at 1).

        The caller (Tracer) must hold the per-run asyncio.Lock. UNIQUE(run_id,
        step_index) rejects collisions from other processes.
        """
        return _one(await self._pool.fetchrow(
            f"""
            INSERT INTO trace_events (
                run_id, step_index, agent_name, event_type, input_payload, output_payload,
                model_used, tokens_in, tokens_out, cost_usd, latency_ms
            )
            SELECT r.id,
                   (SELECT COALESCE(MAX(e.step_index), 0) + 1
                      FROM trace_events e WHERE e.run_id = r.id),
                   $3::text, $4::text, $5::jsonb, $6::jsonb, $7::text,
                   $8::integer, $9::integer, $10::numeric, $11::integer
            FROM runs r WHERE r.id = $1 AND r.user_id = $2
            RETURNING {_TRACE_COLUMNS}
            """,
            run_id, user_id, event.agent_name, event.event_type,
            dict(event.input_payload), dict(event.output_payload), event.model_used,
            event.tokens_in, event.tokens_out, event.cost_usd, event.latency_ms,
        ))

    async def list_for_run(
        self, run_id: uuid.UUID, user_id: uuid.UUID, after_step: int = 0
    ) -> list[Record]:
        """Ordered by `step_index`; `after_step` lets an SSE client resume."""
        return _many(await self._pool.fetch(
            f"""
            SELECT {_TRACE_COLUMNS_E}
            FROM trace_events e JOIN runs r ON r.id = e.run_id
            WHERE e.run_id = $1 AND r.user_id = $2 AND e.step_index > $3
            ORDER BY e.step_index
            """,
            run_id, user_id, after_step,
        ))

    async def get_for_subscribers(
        self, event_id: str, user_ids: Sequence[uuid.UUID]
    ) -> Record | None:
        """Fetch a notified event only if one of the subscribed users owns its run.

        The NOTIFY payload is text; `trace_events.id` may be a uuid or an integer.
        The payload is parsed as a uuid or integer so the primary key index is used.
        The returned `user_id` must be matched to the subscriber before delivery.
        """
        try:
            key: uuid.UUID | int = uuid.UUID(event_id)
        except ValueError:
            if not event_id.isdecimal():
                return None
            key = int(event_id)
        return _one(await self._pool.fetchrow(
            f"""
            SELECT {_TRACE_COLUMNS_E}, r.user_id
            FROM trace_events e JOIN runs r ON r.id = e.run_id
            WHERE e.id = $1 AND r.user_id = ANY($2::uuid[])
            """,
            key, list(user_ids),
        ))


_REPORT_COLUMNS = "id, run_id, version, content_md, critic_score, critic_feedback, created_at"
_REPORT_COLUMNS_V = ", ".join(f"v.{column}" for column in _REPORT_COLUMNS.split(", "))


class ReportVersionRepository(_Repository):
    async def create(
        self, run_id: uuid.UUID, user_id: uuid.UUID, version: int, content_md: str
    ) -> Record | None:
        return _one(await self._pool.fetchrow(
            f"""
            INSERT INTO report_versions (run_id, version, content_md)
            SELECT r.id, $3::integer, $4::text
            FROM runs r WHERE r.id = $1 AND r.user_id = $2
            RETURNING {_REPORT_COLUMNS}
            """,
            run_id, user_id, version, content_md,
        ))

    async def set_critique(
        self, run_id: uuid.UUID, user_id: uuid.UUID, version: int,
        score: float, feedback: str,
    ) -> bool:
        row = await self._pool.fetchrow(
            """
            UPDATE report_versions v SET critic_score = $4, critic_feedback = $5
            FROM runs r
            WHERE v.run_id = $1 AND r.id = v.run_id AND r.user_id = $2 AND v.version = $3
            RETURNING v.id
            """,
            run_id, user_id, version, Decimal(str(score)), feedback,
        )
        return row is not None

    async def list_for_run(self, run_id: uuid.UUID, user_id: uuid.UUID) -> list[Record]:
        return _many(await self._pool.fetch(
            f"""
            SELECT {_REPORT_COLUMNS_V}
            FROM report_versions v JOIN runs r ON r.id = v.run_id
            WHERE v.run_id = $1 AND r.user_id = $2
            ORDER BY v.version
            """,
            run_id, user_id,
        ))


_EVAL_COLUMNS = "id, run_id, success_rate, total_cost_usd, cost_per_task, created_at"


class EvaluationRepository(_Repository):
    async def create(
        self, run_id: uuid.UUID, user_id: uuid.UUID, success_rate: Decimal,
        total_cost_usd: Decimal, cost_per_task: Decimal,
    ) -> Record | None:
        return _one(await self._pool.fetchrow(
            f"""
            INSERT INTO evaluations (run_id, success_rate, total_cost_usd, cost_per_task)
            SELECT r.id, $3::numeric, $4::numeric, $5::numeric
            FROM runs r WHERE r.id = $1 AND r.user_id = $2
            RETURNING {_EVAL_COLUMNS}
            """,
            run_id, user_id, success_rate, total_cost_usd, cost_per_task,
        ))

    async def list_for_run(self, run_id: uuid.UUID, user_id: uuid.UUID) -> list[Record]:
        return _many(await self._pool.fetch(
            """
            SELECT v.id, v.run_id, v.success_rate, v.total_cost_usd,
                   v.cost_per_task, v.created_at
            FROM evaluations v JOIN runs r ON r.id = v.run_id
            WHERE v.run_id = $1 AND r.user_id = $2
            ORDER BY v.created_at DESC
            """,
            run_id, user_id,
        ))

    async def summary_for_user(self, user_id: uuid.UUID) -> list[Record]:
        """Assumes the `eval_summary` view exposes a `user_id` column."""
        return _many(await self._pool.fetch(
            "SELECT * FROM eval_summary WHERE user_id = $1", user_id
        ))

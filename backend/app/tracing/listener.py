"""One dedicated connection LISTENs for new trace events and fans them out in memory.

Delivery is best effort. When events may have been missed (reconnect, full queue,
failed fetch), subscribers get `RESYNC` and must reload from the database with
`TraceEventRepository.list_for_run(after_step=...)`.

Pub/sub is per process. Each uvicorn worker needs its own listener.
"""

import asyncio
import uuid
from dataclasses import dataclass
from typing import Final

import asyncpg

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.pool import init_connection, verify_restricted_role
from app.db.repositories import Record, TraceEventRepository

logger = get_logger(__name__)

CHANNEL = "trace_events_channel"
RESYNC: Final = "resync"
SUBSCRIBER_QUEUE_SIZE = 500
_INBOX_SIZE = 10_000
_HEALTH_CHECK_SECONDS = 15.0
_MAX_BACKOFF_SECONDS = 30.0

Message = Record | str


@dataclass(eq=False, slots=True)  # eq=False keeps instances hashable by identity
class Subscription:
    run_id: uuid.UUID
    user_id: uuid.UUID
    queue: "asyncio.Queue[Message]"

    def publish(self, message: Message) -> None:
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:  # slow client: drop the backlog and make it reload
            self.resync()

    def resync(self) -> None:
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(RESYNC)


class TraceBroker:
    def __init__(self) -> None:
        self._subscribers: dict[uuid.UUID, set[Subscription]] = {}

    def subscribe(self, run_id: uuid.UUID, user_id: uuid.UUID) -> Subscription:
        """The caller must already have checked that `user_id` owns `run_id`."""
        subscription = Subscription(run_id, user_id, asyncio.Queue(SUBSCRIBER_QUEUE_SIZE))
        self._subscribers.setdefault(run_id, set()).add(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        group = self._subscribers.get(subscription.run_id)
        if group is not None:
            group.discard(subscription)
            if not group:
                del self._subscribers[subscription.run_id]

    def user_ids(self) -> list[uuid.UUID]:
        return list({s.user_id for group in self._subscribers.values() for s in group})

    def publish(self, event: Record) -> None:
        owner = event["user_id"]
        message = {k: v for k, v in event.items() if k != "user_id"}
        for subscription in tuple(self._subscribers.get(event["run_id"], ())):
            if subscription.user_id == owner:
                subscription.publish(message)

    def resync_all(self) -> None:
        for group in self._subscribers.values():
            for subscription in group:
                subscription.resync()


class TraceListener:
    def __init__(
        self, broker: TraceBroker, repository: TraceEventRepository, dsn: str | None = None
    ) -> None:
        self._broker = broker
        self._repository = repository
        self._dsn = dsn
        self._inbox: asyncio.Queue[str] = asyncio.Queue(_INBOX_SIZE)
        self._conn: asyncpg.Connection | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._lost = asyncio.Event()

    async def start(self) -> None:
        """Connect before returning, so startup fails loudly if LISTEN cannot work."""
        if self._tasks:
            return
        await self._connect()
        self._tasks = [
            asyncio.create_task(self._supervise(), name="trace-listen-supervisor"),
            asyncio.create_task(self._dispatch(), name="trace-listen-dispatcher"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        await self._disconnect()

    async def _connect(self) -> None:
        dsn = self._dsn or get_settings().database_url.get_secret_value()
        conn = await asyncpg.connect(dsn=dsn, timeout=10)
        try:
            await verify_restricted_role(conn)
            await init_connection(conn)
            self._lost.clear()
            conn.add_termination_listener(lambda _conn: self._lost.set())
            await conn.add_listener(CHANNEL, self._on_notify)
        except BaseException:
            conn.terminate()
            raise
        self._conn = conn
        logger.info("trace_listener_connected")

    async def _disconnect(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None and not conn.is_closed():
            try:
                await conn.close(timeout=5)
            except Exception:
                conn.terminate()

    def _on_notify(self, _conn: object, _pid: int, _channel: str, payload: str) -> None:
        try:
            self._inbox.put_nowait(payload)
        except asyncio.QueueFull:
            self._broker.resync_all()

    async def _supervise(self) -> None:
        backoff = 1.0
        while True:
            try:
                if self._conn is None:
                    await self._connect()
                    self._broker.resync_all()  # notifications sent while down are gone
                    backoff = 1.0
                try:
                    await asyncio.wait_for(self._lost.wait(), _HEALTH_CHECK_SECONDS)
                except TimeoutError:
                    await self._conn.execute("SELECT 1", timeout=5)  # catches silent drops
                    continue
                raise ConnectionError("LISTEN connection closed")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("trace_listener_connection_lost")
                await self._disconnect()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _MAX_BACKOFF_SECONDS)

    async def _dispatch(self) -> None:
        """A single consumer, so events are published in notification order."""
        while True:
            event_id = await self._inbox.get()
            user_ids = self._broker.user_ids()
            if not user_ids:
                continue
            try:
                event = await self._repository.get_for_subscribers(event_id, user_ids)
                if event is not None:
                    self._broker.publish(event)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("trace_dispatch_failed", extra={"trace_event_id": event_id})
                self._broker.resync_all()

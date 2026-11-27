"""FastAPI application. Run from `backend/`: uvicorn app.main:app --reload"""

import asyncio
import signal
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import anthropic
import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import auth_routes, run_routes, stream_routes
from app.api.run_routes import RunManager
from app.core.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.db.pool import close_pool, init_pool
from app.db.repositories import (
    EvaluationRepository,
    ReportVersionRepository,
    RunRepository,
    SourceRepository,
    TaskRepository,
    TraceEventRepository,
)
from app.evals.evaluator import Evaluator
from app.graph.nodes import Dependencies
from app.guards.execution_guard import ExecutionGuard
from app.tools.tavily_search import TavilySearch
from app.tools.url_fetcher import URLFetcher
from app.tracing.listener import TraceBroker, TraceListener
from app.tracing.tracer import Tracer

logger = get_logger(__name__)


def _watch_shutdown_signals(event: asyncio.Event) -> Callable[[], None]:
    """Set `event` as soon as the server is told to stop.

    Uvicorn waits for open responses BEFORE running lifespan shutdown, so open SSE
    streams would block restarts. This chains onto its signal handlers to end them.
    It relies on uvicorn installing handlers with `signal.signal`; if that changes,
    `--timeout-graceful-shutdown` still bounds the wait. Returns a restore function.
    """
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    loop = asyncio.get_running_loop()
    originals = {}
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous = signal.getsignal(signum)
        if not callable(previous):
            continue

        def handler(number, frame, previous=previous):
            loop.call_soon_threadsafe(event.set)
            previous(number, frame)

        originals[signum] = previous
        signal.signal(signum, handler)

    def restore() -> None:
        for signum, previous in originals.items():
            signal.signal(signum, previous)

    return restore


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging(settings.log_level)
    shutdown_event = asyncio.Event()
    cleanups: list[Callable] = []  # awaited in reverse order
    restore_signals: Callable[[], None] = lambda: None
    try:
        pool = await init_pool()
        cleanups.append(close_pool)

        claude = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value()
        )
        cleanups.append(claude.close)
        search_http = httpx.AsyncClient(timeout=settings.http_timeout_seconds)
        cleanups.append(search_http.aclose)
        fetcher = URLFetcher(
            timeout_seconds=settings.http_timeout_seconds,
            max_bytes=settings.url_fetch_max_bytes,
            max_chars=settings.url_fetch_max_chars,
        )
        cleanups.append(fetcher.aclose)

        runs, tasks = RunRepository(pool), TaskRepository(pool)
        traces, evaluations = TraceEventRepository(pool), EvaluationRepository(pool)
        tracer = Tracer(traces)
        deps = Dependencies(
            settings=settings,
            runs=runs,
            tasks=tasks,
            sources=SourceRepository(pool),
            reports=ReportVersionRepository(pool),
            tracer=tracer,
            guard=ExecutionGuard(claude, runs, tracer, settings),
            search=TavilySearch(
                search_http, settings.tavily_api_key.get_secret_value(),
                settings.tavily_max_results,
            ),
            fetcher=fetcher,
            evaluator=Evaluator(runs, tasks, evaluations),
        )

        broker = TraceBroker()
        listener = TraceListener(broker, traces)
        await listener.start()
        cleanups.append(listener.stop)

        manager = RunManager(deps)
        cleanups.append(manager.shutdown)  # runs first, while everything else is open

        app.state.deps = deps
        app.state.traces = traces
        app.state.evaluations = evaluations
        app.state.broker = broker
        app.state.run_manager = manager
        app.state.shutdown_event = shutdown_event
        restore_signals = _watch_shutdown_signals(shutdown_event)
        logger.info("application_started", extra={"environment": settings.environment})
        yield
    finally:
        shutdown_event.set()
        restore_signals()
        for cleanup in reversed(cleanups):
            try:
                await cleanup()
            except Exception:
                logger.exception("shutdown_step_failed")
        logger.info("application_stopped")


async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default response repeats the submitted input, including passwords.
    errors = [
        {"type": e["type"], "loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()
    ]
    return JSONResponse({"detail": errors}, status_code=422)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
    )
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    for module in (auth_routes, run_routes, stream_routes):
        app.include_router(module.router)
    return app


app = create_app()

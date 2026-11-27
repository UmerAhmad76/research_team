"""asyncpg pool lifecycle. The LISTEN connection is separate (see tracing/listener.py)."""

import json

import asyncpg

from app.core.config import REQUIRED_DB_ROLE, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_pool: asyncpg.Pool | None = None


def _dumps(value: object) -> str:
    # default=str covers UUID, Decimal and datetime inside trace payloads.
    return json.dumps(value, default=str, ensure_ascii=False)


async def init_connection(conn: asyncpg.Connection) -> None:
    """Map json/jsonb to Python objects. Also use this on the LISTEN connection."""
    for type_name in ("json", "jsonb"):
        await conn.set_type_codec(
            type_name, schema="pg_catalog", encoder=_dumps, decoder=json.loads
        )


async def verify_restricted_role(conn: asyncpg.Connection) -> None:
    """Fail unless the live session is the restricted, unprivileged application role."""
    row = await conn.fetchrow(
        "SELECT current_user AS name, rolsuper, rolbypassrls "
        "FROM pg_catalog.pg_roles WHERE rolname = current_user"
    )
    if row is None or row["name"] != REQUIRED_DB_ROLE:
        raise RuntimeError(f"Database session must run as '{REQUIRED_DB_ROLE}'")
    if row["rolsuper"] or row["rolbypassrls"]:
        raise RuntimeError(f"'{REQUIRED_DB_ROLE}' must not have SUPERUSER or BYPASSRLS")


async def init_pool() -> asyncpg.Pool:
    global _pool
    if _pool is not None:
        return _pool
    settings = get_settings()
    pool = await asyncpg.create_pool(
        dsn=settings.database_url.get_secret_value(),
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        command_timeout=settings.db_command_timeout_seconds,
        init=init_connection,
    )
    try:
        async with pool.acquire() as conn:
            await verify_restricted_role(conn)
    except BaseException:
        await pool.close()
        raise
    _pool = pool
    logger.info("database_pool_ready", extra={"max_size": settings.db_pool_max_size})
    return pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        pool, _pool = _pool, None
        await pool.close()
        logger.info("database_pool_closed")


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool is not initialised; call init_pool() first")
    return _pool

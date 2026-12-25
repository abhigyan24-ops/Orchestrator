"""
Database connection pool using asyncpg (PostgreSQL only).

Reads DATABASE_URL from environment. Provides an async context manager
for acquiring connections from a shared pool.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import AsyncIterator, Callable

import asyncpg

_pool: asyncpg.Pool | None = None
_after_commit: ContextVar[list[Callable[[], None]] | None] = ContextVar("after_commit", default=None)


async def init_pool(dsn: str | None = None, **kwargs) -> asyncpg.Pool:
    """Create the global connection pool.

    Args:
        dsn: PostgreSQL connection string. Falls back to DATABASE_URL env var.
        **kwargs: Extra keyword arguments forwarded to asyncpg.create_pool().
    """
    global _pool
    if _pool is not None:
        return _pool

    database_url = dsn or os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL environment variable is required. "
            "Example: postgresql://orchestrator:orchestrator@localhost:5432/orchestrator"
        )

    _pool = await asyncpg.create_pool(
        database_url,
        min_size=kwargs.pop("min_size", 2),
        max_size=kwargs.pop("max_size", 10),
        **kwargs,
    )
    return _pool


async def close_pool() -> None:
    """Gracefully close the global connection pool."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def get_pool() -> asyncpg.Pool:
    """Return the existing pool, initialising it if necessary."""
    if _pool is None:
        await init_pool()
    return _pool  # type: ignore[return-value]


@asynccontextmanager
async def get_connection() -> AsyncIterator[asyncpg.Connection]:
    """Acquire a connection from the pool as an async context manager.

    Usage::

        async with get_connection() as conn:
            row = await conn.fetchrow("SELECT 1")
    """
    pool = await get_pool()
    async with pool.acquire() as conn:
        yield conn


@asynccontextmanager
async def transaction(conn: asyncpg.Connection | None = None) -> AsyncIterator[asyncpg.Connection]:
    """Use the caller's connection, or a new one. Either way the block succeeds or fails as a whole."""
    if conn is not None:
        async with conn.transaction():
            yield conn
    else:
        waiting: list[Callable[[], None]] = []
        token = _after_commit.set(waiting)
        try:
            async with get_connection() as c, c.transaction():
                yield c
        finally:
            _after_commit.reset(token)
        for callback in waiting:
            callback()


def after_commit(callback: Callable[[], None]) -> None:
    """Run the callback once the open transaction is saved, and not at all if it fails. Without a transaction it runs now."""
    waiting = _after_commit.get()
    if waiting is None:
        callback()
    elif callback not in waiting:
        waiting.append(callback)


async def apply_schema(conn: asyncpg.Connection | None = None) -> list[str]:
    """Create the base tables, then run the migrations this database has not seen yet.

    Safe to call on every start: a lock keeps two starting servers from doing it at the same time.
    Returns the names of the migrations that ran.
    """
    here = Path(__file__).parent
    async with transaction(conn) as c:
        await c.execute("SELECT pg_advisory_xact_lock(730501)")
        await c.execute((here / "schema.sql").read_text(encoding="utf-8"))
        await c.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
        )
        seen = {r["name"] for r in await c.fetch("SELECT name FROM schema_migrations")}
        new = [f for f in sorted((here / "migrations").glob("*.sql")) if f.name not in seen]
        for f in new:
            await c.execute(f.read_text(encoding="utf-8"))
            await c.execute("INSERT INTO schema_migrations (name) VALUES ($1)", f.name)
    return [f.name for f in new]


async def apply_seed(conn: asyncpg.Connection | None = None) -> None:
    """Read db/seed_data.sql and execute it against the given connection."""
    seed_path = Path(__file__).parent / "seed_data.sql"
    sql = seed_path.read_text(encoding="utf-8")

    if conn is not None:
        await conn.execute(sql)
    else:
        async with get_connection() as c:
            await c.execute(sql)

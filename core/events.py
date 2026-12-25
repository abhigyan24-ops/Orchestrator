"""The history of each task, and the signal that something changed.

Everything that changes a task calls record(). The control room and the swarm workers wait for that signal,
so neither of them has to query the database every few seconds.
"""
import asyncio
from contextlib import contextmanager
from typing import Iterator, Optional

from asyncpg import Connection

from db.connection import after_commit, transaction

MAX_DETAIL = 60_000

_version = 0
_listeners: set[asyncio.Event] = set()


def changed() -> None:
    global _version
    _version += 1
    for listener in list(_listeners):
        listener.set()


def version() -> int:
    return _version


@contextmanager
def listen() -> Iterator[asyncio.Event]:
    listener = asyncio.Event()
    _listeners.add(listener)
    try:
        yield listener
    finally:
        _listeners.discard(listener)


async def wait_for_change(since: int, timeout: float) -> int:
    """Return as soon as the version differs from `since`, or after the timeout."""
    with listen() as listener:
        if _version == since:
            try:
                await asyncio.wait_for(listener.wait(), timeout)
                await asyncio.sleep(0.2)  # several changes often come together
            except asyncio.TimeoutError:
                pass
    return _version


async def record(task_id: int, kind: str, message: str, detail: str = "", conn: Optional[Connection] = None) -> None:
    if len(detail) > MAX_DETAIL:
        detail = detail[:MAX_DETAIL] + "\n[shortened]"
    # PostgreSQL text cannot hold the null character, and test output sometimes does.
    detail, message = detail.replace("\x00", ""), message.replace("\x00", "")
    async with transaction(conn) as c:
        await c.execute(
            "INSERT INTO task_events (task_id, kind, message, detail) VALUES ($1, $2, $3, $4)",
            task_id, kind, message, detail or None,
        )
        # A worker that looks before the change is saved would find nothing and go back to sleep.
        after_commit(changed)


async def history(task_id: int) -> list[dict]:
    async with transaction() as c:
        rows = await c.fetch(
            "SELECT id, kind, message, detail, created_at FROM task_events WHERE task_id = $1 ORDER BY id", task_id
        )
    return [dict(r) for r in rows]

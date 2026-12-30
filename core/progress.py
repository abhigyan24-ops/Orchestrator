"""How far a run has come with a task, and what people asked for after they saw the result.

Free quotas run out in the middle of a task, and a free server restarts without asking. What the models wrote until then
is paid for already. So a run saves it after every step: the changed files, who wrote them, and what is wrong with them.
The next run goes on from there.
"""
import json
from typing import Optional

from asyncpg import Connection

from db.connection import transaction

MAX_CHARS = 2_000_000


async def save(task_id: int, claim: str, state: dict) -> None:
    """Only the run that holds the task may save. A very large change is not kept, and would be written again."""
    text = json.dumps(state)
    if len(text) > MAX_CHARS:
        return
    async with transaction() as c:
        await c.execute(
            """
            INSERT INTO task_progress (task_id, state) SELECT id, $3 FROM tasks WHERE id = $1 AND claim_token = $2
            ON CONFLICT (task_id) DO UPDATE SET state = EXCLUDED.state, updated_at = NOW()
            """, task_id, claim, text)


async def put(task_id: int, state: dict, conn: Connection) -> None:
    await conn.execute(
        "INSERT INTO task_progress (task_id, state) VALUES ($1, $2) "
        "ON CONFLICT (task_id) DO UPDATE SET state = EXCLUDED.state, updated_at = NOW()", task_id, json.dumps(state))


async def load(task_id: int, conn: Optional[Connection] = None) -> dict:
    async with transaction(conn) as c:
        text = await c.fetchval("SELECT state FROM task_progress WHERE task_id = $1", task_id)
    return json.loads(text) if text else {}


async def clear(task_id: int, conn: Optional[Connection] = None) -> None:
    async with transaction(conn) as c:
        await c.execute("DELETE FROM task_progress WHERE task_id = $1", task_id)


async def requests(task_id: int) -> list[str]:
    """What people asked for on this task, oldest first."""
    async with transaction() as c:
        return [r["text"] for r in await c.fetch("SELECT text FROM task_requests WHERE task_id = $1 ORDER BY id", task_id)]


async def unread(task_id: int, feedback: list[tuple[str, str]]) -> bool:
    """Is there a review on GitHub that the team has not worked on yet?"""
    if not feedback:
        return False
    async with transaction() as c:
        known = {r["source"] for r in await c.fetch("SELECT source FROM task_requests WHERE task_id = $1", task_id)}
    return any(source not in known for source, _ in feedback)


async def corrections(task_id: int, project_id: str, limit: int = 1500) -> str:
    """What people corrected in other tasks of the project, newest first. Whoever writes the next change should know it."""
    async with transaction() as c:
        rows = await c.fetch(
            "SELECT r.text FROM task_requests r JOIN tasks t ON t.id = r.task_id "
            "WHERE t.project_id = $1 AND t.id <> $2 ORDER BY r.id DESC LIMIT 20", project_id, task_id)
    lines, used = [], 0
    for row in rows:
        line = "- " + " ".join(row["text"].split())[:300]
        if used + len(line) > limit:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)

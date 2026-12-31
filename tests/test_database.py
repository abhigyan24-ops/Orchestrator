"""An update that changes the tables, on a server whose database sits behind a connection pooler."""
import os
import re
from pathlib import Path

import asyncpg
import httpx
import pytest

from api.routes import router
from app import app
from core import context_manager, plans, task_manager
from db.connection import close_pool, get_connection, init_pool
from tests.pooler import pooler

WAITS_OR_NEEDS_GITHUB = {"/api/changes", "/api/issues"}


async def _use_everything(project: str) -> None:
    """Every address that shows something, and every function that gets a whole row back."""
    first = await task_manager.add_task(project, "Add a cart", "backend")
    second = await task_manager.add_task(project, "Show the cart", "frontend", depends_on=first.id)
    assert (await task_manager.get_next_task(project, "codex")).id == first.id
    assert "marked done" in await task_manager.report_progress(first.id, True, "The cart works.")
    assert second.id in [t.id for t in await task_manager.list_tasks(project)]
    assert await task_manager.other_parts(first) == []
    assert (await context_manager.upsert_context(project, "One page")).architecture == "One page"

    async with get_connection() as c:
        plan = await c.fetchval("INSERT INTO plans (project_id) VALUES ($1) RETURNING id", project)
        await c.execute("INSERT INTO plan_messages (plan_id, author, text) VALUES ($1, 'you', 'Add a cart')", plan)
    await plans.save_tasks(plan, [], 1)
    async with get_connection() as c:
        await c.execute("UPDATE plans SET approved_at = NOW() WHERE id = $1", plan)
        await c.execute("UPDATE tasks SET plan_id = $1 WHERE id = $2", plan, first.id)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", headers={"Authorization": "Bearer token"}, timeout=30) as web:
        for route in router.routes:
            if "GET" in route.methods and route.path not in WAITS_OR_NEEDS_GITHUB:
                path = route.path.format(task_id=first.id, plan_id=plan, project_id=project)
                answer = await web.get(path)
                assert answer.status_code == 200, f"{path} answered {answer.status_code}: {answer.text[:200]}"


@pytest.mark.asyncio
async def test_new_columns_do_not_break_queries_that_a_pooler_remembers(monkeypatch):
    """The live board was down after an update: the pooler still had `SELECT *` from the server before, with the columns of that time."""
    monkeypatch.setenv("MCP_AUTH_TOKEN", "token")
    database = os.environ["TEST_DATABASE_URL"]
    await close_pool()
    async with pooler(database) as address:
        try:
            await init_pool(address)
            await _use_everything("before")
            await close_pool()

            update = await asyncpg.connect(database)
            for row in await update.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"):
                await update.execute(f"ALTER TABLE {row['tablename']} ADD COLUMN came_with_an_update INTEGER")
            await update.close()

            await init_pool(address)
            await _use_everything("after")
        finally:
            await close_pool()


def test_queries_name_their_columns():
    """`*` gives the same text another meaning with every new column. The test above only covers the queries it knows."""
    for file in [Path("app.py"), *(f for folder in ("api", "core", "db", "mcp_server") for f in Path(folder).glob("*.py"))]:
        found = re.findall(r"(?:SELECT|RETURNING)\s+(?:\w+\.)?\*.*|,\s*\w+\.\*.*", file.read_text(encoding="utf-8"))
        assert not found, f"{file}: {found}"

"""Turns a plan from the PM LLM into tasks in the queue. Used by the dashboard and by the MCP tool."""
import asyncio
from typing import List, Optional

from core import context_manager, pm_llm
from core.models import Task
from core.task_manager import add_task
from db.connection import get_connection


def _text(value) -> str:
    """Models return some fields as a string and sometimes as a list."""
    if isinstance(value, list):
        return "\n".join(f"- {item}" for item in value)
    return str(value or "")


def _complexity(value) -> int:
    try:
        return min(5, max(1, int(value)))
    except (TypeError, ValueError):
        return 1


def order_by_dependency(plan: List[dict]) -> List[dict]:
    """Put each task after the one it depends on. Raises ValueError for a cycle."""
    titles = {t.get("title") for t in plan}
    ordered, done, left = [], set(), list(plan)
    while left:
        ready = [t for t in left if t.get("depends_on") not in titles or t.get("depends_on") in done]
        if not ready:
            raise ValueError("The plan has tasks that wait for each other.")
        ordered += ready
        done |= {t.get("title") for t in ready}
        left = [t for t in left if t not in ready]
    return ordered


async def plan_feature(project_id: str, description: str, repo_url: Optional[str] = None) -> List[Task]:
    ctx = await context_manager.get_context(project_id)
    plan = await asyncio.to_thread(
        pm_llm.decompose_feature, project_id, description, ctx.model_dump_json() if ctx else ""
    )
    if not plan:
        raise ValueError("The PM model did not return a usable plan.")

    created: dict[str, Task] = {}
    async with get_connection() as conn, conn.transaction():
        for t in order_by_dependency(plan):
            title = _text(t.get("title")) or "Untitled task"
            parent = created.get(t.get("depends_on"))
            created[title] = await add_task(
                project_id=project_id,
                title=title,
                category=_text(t.get("category")) or "boilerplate",
                brief=_text(t.get("brief")),
                acceptance_criteria=_text(t.get("acceptance_criteria")),
                complexity_score=_complexity(t.get("complexity_score")),
                depends_on=parent.id if parent else None,
                repo_url=repo_url,
                conn=conn,
            )
    return list(created.values())

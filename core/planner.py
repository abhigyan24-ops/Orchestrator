"""Turns a plan from the PM LLM into tasks in the queue. Used by the dashboard and by the MCP tool."""
import shutil
import tempfile
from typing import List, Optional

from core import context_manager, pm_llm
from core.git_agent import GitAgent
from core.models import Task
from core.repo_map import RepoMap
from core.task_manager import add_task
from core.team import developer_for
from db.connection import transaction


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


def _parents(task: dict, titles: set) -> set:
    """The titles this task waits for. Models return a list, one title or nothing, and sometimes invent titles."""
    value = task.get("depends_on") or []
    return {t for t in ([value] if isinstance(value, str) else value) if isinstance(t, str) and t in titles and t != task.get("title")}


def order_by_dependency(plan: List[dict]) -> List[dict]:
    """Put each task after the ones it depends on. Raises ValueError for a cycle."""
    titles = {t.get("title") for t in plan}
    ordered, done, left = [], set(), list(plan)
    while left:
        ready = [t for t in left if _parents(t, titles) <= done]
        if not ready:
            raise ValueError("The plan has tasks that wait for each other.")
        ordered += ready
        done |= {t.get("title") for t in ready}
        left = [t for t in left if t not in ready]
    return ordered


def _arrange(plan: list[dict]) -> list[dict]:
    """Two rules that the project head knows but does not always follow.

    Developers write the tests for their own change, so separate test tasks in a plan with code only cost quota.
    Documentation waits for the code, or it would describe something that may never be finished.
    """
    kind = lambda t: developer_for(_text(t.get("category")))
    if any(kind(t) not in ("docs", "tester") for t in plan):
        plan = [t for t in plan if kind(t) != "tester"]
    late = [t for t in plan if kind(t) in ("docs", "tester")]
    code = [t.get("title") for t in plan if t not in late]
    for t in late:
        # What the code itself waits for is left out, so this cannot create a cycle.
        t["depends_on"] = code + [p for p in _parents(t, {x.get("title") for x in late}) if p != t.get("title")]
    names = {t.get("title") for t in late}
    for t in plan:
        if t not in late:
            t["depends_on"] = [p for p in _parents(t, {x.get("title") for x in plan}) if p not in names]
    return plan


async def _outline(repo_url: Optional[str], query: str) -> str:
    """What is in the repository, so the plan fits it. Planning also works without."""
    if not repo_url:
        return ""
    folder = tempfile.mkdtemp(prefix="orchestrator_plan_")
    try:
        await GitAgent(repo_url, folder).clone_repo()
        return RepoMap(folder).overview(10_000, query)
    except (RuntimeError, ValueError, OSError) as e:
        print(f"Planner: could not read the repository: {e}")
        return ""
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def plan_feature(project_id: str, description: str, repo_url: Optional[str] = None) -> List[Task]:
    ctx = await context_manager.get_context(project_id)
    plan = await pm_llm.decompose_feature(project_id, description, ctx.model_dump_json() if ctx else "", await _outline(repo_url, description))
    if not plan:
        raise ValueError("The PM model did not return a usable plan.")

    plan = _arrange(plan)
    created: dict[str, Task] = {}
    titles = {t.get("title") for t in plan}
    async with transaction() as conn:
        for t in order_by_dependency(plan):
            title = _text(t.get("title")) or "Untitled task"
            created[title] = await add_task(
                project_id=project_id,
                title=title,
                category=_text(t.get("category")) or "general",
                brief=_text(t.get("brief")),
                description=description[:4000],   # the original request, in case the plan left out a detail
                acceptance_criteria=_text(t.get("acceptance_criteria")),
                complexity_score=_complexity(t.get("complexity_score")),
                depends_on=sorted(created[p].id for p in _parents(t, titles)),
                repo_url=repo_url,
                conn=conn,
            )
    return list(created.values())

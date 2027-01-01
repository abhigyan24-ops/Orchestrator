"""Starting later, and how the team's own work ended."""
from datetime import datetime, timedelta, timezone

import pytest

from core import plans, results, task_manager
from core.models import TaskStatus
from db.connection import get_connection
from tests.test_run import GOOD, bench  # noqa: F401

REPO = "https://github.com/me/shop"


async def put(title, hours=None, **fields):
    task = await task_manager.add_task("p", title, fields.pop("category", "backend"), repo_url=REPO, files=["a.py"])
    fields |= {"start_at": datetime.now(timezone.utc) + timedelta(hours=hours)} if hours else {}
    async with get_connection() as c:
        for name, value in fields.items():
            await c.execute(f"UPDATE tasks SET {name} = $2 WHERE id = $1", task.id, value)
    return task.id


async def test_a_task_waits_for_its_hour_and_holds_up_nobody(db_pool):
    first, second = await put("later", hours=5), await put("now")
    assert (await task_manager.claim_for_swarm())[0] == second, "both change the same file, but the older one does not begin yet"
    assert await task_manager.claim_for_swarm() is None
    assert (await task_manager.get_next_task("p", "cursor")) is None, "other tools wait as well"
    async with get_connection() as c:
        await c.execute("UPDATE tasks SET status = 'done' WHERE id = $1", second)
    await task_manager.start_now(first)
    assert (await task_manager.claim_for_swarm())[0] == first
    with pytest.raises(ValueError):
        await task_manager.start_now(first)


async def test_an_hour_that_has_come(db_pool):
    task = await put("due", hours=-1)
    assert (await task_manager.claim_for_swarm())[0] == task


async def test_nobody_can_wait_for_weeks(db_pool):
    with pytest.raises(ValueError, match="two days"):
        await plans.approve(1, 1, datetime.now(timezone.utc) + timedelta(days=9))


async def test_only_finished_work_counts(db_pool):
    pr = {"pr_url": f"{REPO}/pull/1"}
    await put("a", status="done", lines=50, **pr)
    await put("b", status="cancelled", lines=51, **pr)
    await put("c", status="tests_failed", category="css")
    for status in ("pending", "ready", "cancelled", "done"):     # open, or nobody ever saw a result
        await put(status, status=status)
    found = await results.overview()
    assert (found["accepted"], found["all"]) == (1, 3)
    assert [(k["accepted"], k["all"]) for k in found["kinds"]] == [(1, 2), (0, 1)]
    assert found["sizes"] == [{"name": "Up to 50 lines", "accepted": 1, "all": 1}, {"name": "51 to 200 lines", "accepted": 0, "all": 1}]


async def test_a_run_remembers_its_size(bench):  # noqa: F811
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.DONE
    async with get_connection() as c:
        assert await c.fetchval("SELECT lines FROM tasks WHERE id = $1", task.id) == 9

"""Jobs that repeat, and finished changes that are tested together. Real git and real tests, only GitHub is played."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from core import repeats, together
from core.models import TaskStatus
from core.task_manager import add_task, get_task, list_tasks
from db.connection import get_connection
from tests.local_github import URL, LocalGitHub, git, make_remote, push_files
from tests.test_run import GOOD, bench  # noqa: F401

NOW = lambda **more: datetime.now(timezone.utc) + timedelta(**more)        # noqa: E731
CALC = "def add(a, b):\n    return a + b\n"
TEST = "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"


# ---- Jobs that repeat ----

async def job(**more):
    return await repeats.add(**{"project_id": "p", "repo_url": URL, "title": "Write a missing test", "category": "testing", "days": 1, "first_at": NOW()} | more)


async def sql(text, *values):
    async with get_connection() as c:
        return await c.fetch(text, *values)


async def test_a_job_comes_back_but_never_twice_at_once(db_pool):
    number = await job()
    assert await repeats.create_due() == 1 and await repeats.create_due() == 0
    task, = await list_tasks(project_id="p", status=None, limit=9)
    assert (task.title, task.repeat_id, task.status) == ("Write a missing test", number, TaskStatus.READY)

    await sql("UPDATE repeats SET next_at = NOW() - INTERVAL '3 days 1 hour'")
    assert await repeats.create_due() == 0, "the last result is still open"
    (row,) = await repeats.overview()
    assert NOW() < row["next_at"] <= NOW(days=1), "missed times are not made up for"

    await sql("UPDATE tasks SET status = 'done'")
    await sql("UPDATE repeats SET next_at = NOW()")
    assert await repeats.create_due() == 1
    await repeats.remove(number)
    assert await repeats.overview() == []
    with pytest.raises(LookupError):
        await repeats.remove(number)


async def test_there_is_a_limit(db_pool):
    for _ in range(repeats.MOST):
        await job(first_at=NOW(hours=5))
    with pytest.raises(ValueError, match="at most"):
        await job()
    with pytest.raises(ValueError, match="first time"):
        await job(first_at=NOW(days=30))
    assert await repeats.create_due() == 0


async def test_its_result_waits_for_a_person(bench):  # noqa: F811
    bench.play([GOOD])
    real = bench.run

    await job(title="Add mul", category="backend", description="Add mul(a, b) that multiplies.")
    await repeats.create_due()
    from core import swarm, task_manager
    claimed = await task_manager.claim_for_swarm()
    await swarm.execute_task_with_swarm(*claimed)
    task = await get_task(claimed[0])
    assert task.status == TaskStatus.PENDING and "a job that repeats" in task.result_summary and real


# ---- Tested together ----

class GitHub(LocalGitHub):
    async def merge_pr(self, pr_number, title, tested_sha, message=""):
        """Like GitHub: together with whatever is on the default branch by now."""
        work = self.bare.parent / f"merge{pr_number}"
        git("clone", str(self.bare), str(work), cwd=self.bare.parent)
        git("-c", "user.name=t", "-c", "user.email=t@example.com", "merge", "--no-ff", "--no-edit", tested_sha, cwd=work)
        git("push", "origin", "HEAD:main", cwd=work)
        self.pulls[pr_number] |= {"merged": True, "state": "closed"}


@pytest.fixture
def shop(tmp_path, monkeypatch, db_pool):
    remote = make_remote(tmp_path, {"calc.py": CALC, "other.py": "X = 1\n", "tests/test_calc.py": TEST})
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setattr(together, "GitAgent", GitHub)
    monkeypatch.setattr(together, "_found", {})
    monkeypatch.setattr(LocalGitHub, "pulls", {})
    monkeypatch.setattr(LocalGitHub, "bare", remote)

    async def change(files, title="A change"):
        number = len(LocalGitHub.pulls) + 1
        push_files(tmp_path, remote, files, title, f"b{number}")
        sha = git("rev-parse", f"b{number}", cwd=remote)
        git("update-ref", f"refs/pull/{number}/head", sha, cwd=remote)
        LocalGitHub.pulls[number] = {"merged": False, "state": "open", "sha": sha, "title": title, "body": ""}
        task = await add_task("p", title, "backend", repo_url=URL)
        await sql("UPDATE tasks SET status = 'pending', pr_url = $2 WHERE id = $1", task.id, f"{URL}/pull/{number}")
        return task.id

    async def test():
        await together.start(URL)
        await asyncio.wait_for(asyncio.gather(*together._jobs.values()), 60)
        return (await together.overview())[0]

    change.test, change.remote = test, remote
    return change


RENAMED = {"calc.py": "def plus(a, b):\n    return a + b\n", "tests/test_calc.py": TEST.replace("add", "plus")}
USES_ADD = {"total.py": "from calc import add\n\n\ndef total(xs):\n    t = 0\n    for x in xs:\n        t = add(t, x)\n    return t\n",
            "tests/test_total.py": "from total import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n"}


async def test_the_one_that_breaks_the_others_is_found(shop):
    """Each passes alone. The third renames what the second one calls."""
    first, second = await shop({"a.py": "A = 1\n"}), await shop(USES_ADD)
    third, fourth = await shop(RENAMED), await shop({"other.py": "X = 2\n"})
    fifth = await shop({"other.py": "X = 3\n"})
    found = await shop.test()
    assert found["state"] == "done", found["error"]
    assert found["fits"] == [first, second, fourth]
    assert found["breaks"] == {third: f"The tests fail together with #{first}, #{second}.", fifth: "It changes the same lines as another one or as newer work."}

    assert await together.merge(URL) == f"Merged #{first}, #{second}, #{fourth}."
    assert [(await get_task(t)).status.value for t in (first, second, third, fourth, fifth)] == ["done", "done", "pending", "done", "pending"]
    assert git("show", "main:other.py", cwd=shop.remote) == "X = 2" and await together.overview() == []


async def test_only_what_was_tested_is_merged(shop, tmp_path):
    await shop({"a.py": "A = 1\n"}), await shop({"b.py": "B = 1\n"})
    with pytest.raises(ValueError, match="Test them together first"):
        await together.merge(URL)
    assert len((await shop.test())["fits"]) == 2
    push_files(tmp_path, shop.remote, {"c.py": "C = 1\n"}, "a colleague")
    with pytest.raises(ValueError, match="Something changed"):
        await together.merge(URL)
    assert not any(p["merged"] for p in LocalGitHub.pulls.values())


async def test_when_the_default_branch_is_broken_nobody_is_blamed(shop, tmp_path):
    await shop({"a.py": "A = 1\n"}), await shop({"b.py": "B = 1\n"})
    push_files(tmp_path, shop.remote, {"calc.py": CALC.replace("+", "-")}, "broken")
    found = await shop.test()
    assert found["state"] == "failed" and "already fail without these changes" in found["error"] and found["breaks"] == {}


async def test_one_change_alone_is_nothing_to_test(shop):
    await shop({"a.py": "A = 1\n"})
    assert "no two finished changes" in (await shop.test())["error"]


async def test_over_the_network(shop, monkeypatch):
    from app import app
    monkeypatch.setenv("MCP_AUTH_TOKEN", "token")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", headers={"Authorization": "Bearer token"}) as c:
        new = {"project_id": "p", "repo_url": URL, "title": "x", "days": 7, "first_at": NOW(hours=3).isoformat()}
        number = (await c.post("/api/repeats", json=new)).json()["id"]
        assert (await c.post("/api/repeats", json=new | {"days": 2})).status_code == 422
        assert (await c.post("/api/repeats", json=new | {"repo_url": "https://evil.example/a/b"})).status_code == 400
        board = (await c.get("/api/board")).json()
        assert [r["id"] for r in board["repeats"]] == [number] and board["together"] == []
        assert (await c.delete(f"/api/repeats/{number}")).status_code == 200
        assert (await c.delete(f"/api/repeats/{number}")).status_code == 404
        assert (await c.post("/api/together/merge", json={"repo_url": URL})).status_code == 409

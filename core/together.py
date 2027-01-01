"""Do several finished changes also work together?

Every pull request was tested alone. Two of them can fit as text and still break each other, for example when one renames what the
other one calls. So all that wait for a person are put together and tested once. If that fails, halving the list again and again
finds the one that breaks it, with far fewer test runs than trying each one. No model is asked.
"""
import asyncio
import re
import shutil
import tempfile
from typing import Optional

from core import events, issues
from core.git_agent import Conflict, GitAgent, MergeRefused, Moved, normalize_repo_url
from core.isolation import work_folder
from core.models import Task, TaskStatus
from core.qa_runner import check_default_branch
from core.swarm import merging
from core.task_manager import get_task, update_task_status
from db.connection import get_connection

MOST = 12
_found: dict[str, dict] = {}            # repository -> what came out. Not saved: after a restart it takes one click to test again
_jobs: dict[str, asyncio.Task] = {}


def _number(task: Task) -> int:
    return int(re.search(r"/pull/(\d+)$", task.pr_url).group(1))


async def _waiting(repo_url: str) -> list[Task]:
    async with get_connection() as c:
        rows = await c.fetch("SELECT id FROM tasks WHERE status = 'pending' AND lower(repo_url) = lower($1) AND pr_url ~ '/pull/[0-9]+$' ORDER BY id LIMIT $2", repo_url, MOST)
    return [t for r in rows if (t := await get_task(r["id"]))]


async def overview() -> list[dict]:
    """What the board shows. A result counts only as long as everything in it still waits."""
    async with get_connection() as c:
        pending = {r["id"] for r in await c.fetch("SELECT id FROM tasks WHERE status = 'pending'")}
    for repo in [repo for repo, r in _found.items() if r["state"] == "done" and not set(r["fits"]) <= pending]:
        del _found[repo]
    return [{"repo_url": repo} | {k: r[k] for k in ("state", "tasks", "fits", "breaks", "error")} for repo, r in _found.items()]


async def start(repo_url: str) -> None:
    repo_url = normalize_repo_url(repo_url)
    if repo_url in _jobs:
        raise ValueError("They are being tested already.")
    job = _jobs[repo_url] = asyncio.create_task(_run(repo_url))
    job.add_done_callback(lambda _: _jobs.pop(repo_url, None))


async def _run(repo_url: str) -> None:
    result = _found[repo_url] = {"state": "testing", "tasks": [], "fits": [], "breaks": {}, "heads": {}, "base": "", "error": ""}
    folder = tempfile.mkdtemp(prefix="orchestrator_together_", dir=work_folder())
    try:
        tasks = await _waiting(repo_url)
        result["tasks"] = [t.id for t in tasks]
        events.changed()
        if len(tasks) < 2:
            raise ValueError("There are no two finished changes that wait for you.")
        await _find(GitAgent(repo_url, folder), tasks, result)
        result["state"] = "done"
    except asyncio.CancelledError:
        _found.pop(repo_url, None)
        raise
    except Exception as e:
        result |= {"state": "failed", "error": str(e)[:600]}
    finally:
        await asyncio.to_thread(shutil.rmtree, folder, True)
        events.changed()


async def _find(git: GitAgent, tasks: list[Task], result: dict) -> None:
    await git.clone_repo()
    base = result["base"] = await git.head()
    passed, output = await check_default_branch(git.working_dir, base)
    if not passed:
        raise ValueError(f"The tests of the default branch already fail without these changes. {output[-300:]}")
    left: list[Task] = []
    for task in tasks:
        pr = await git.get_pr(_number(task))
        if pr["state"] != "open" or not await _has(git, task, pr["sha"]):
            result["breaks"][task.id] = "Its pull request is not open any more."
            continue
        result["heads"][task.id] = pr["sha"]
        left.append(task)

    async def works(some: list[Task]) -> bool:
        await git.start_branch("together", base)
        for task in some:
            await git._git("merge", "--no-ff", "--no-edit", result["heads"][task.id])
        return (await check_default_branch(git.working_dir, await git.head()))[0]

    await git.start_branch("together", base)
    for task in list(left):
        try:
            await git._git("merge", "--no-ff", "--no-edit", result["heads"][task.id])
        except RuntimeError:
            await git._git("merge", "--abort")
            left.remove(task)
            result["breaks"][task.id] = "It changes the same lines as another one or as newer work."
    while left and not await works(left):
        low, high = 0, len(left)                 # the first `low` of them work, the first `high` do not
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if await works(left[:middle]) else (low, middle)
        broken = left.pop(high - 1)
        result["breaks"][broken.id] = f"The tests fail together with {', '.join(f'#{t.id}' for t in left[:high - 1])}." if high > 1 else "Its tests fail on the newest code."
    result["fits"] = [t.id for t in left]


async def _has(git: GitAgent, task: Task, sha: str) -> bool:
    return await git.fetch_branch(f"pull/{_number(task)}/head") == sha


async def merge(repo_url: str) -> str:
    """Merge those that were tested together, and nothing else. Returns what happened."""
    repo_url = normalize_repo_url(repo_url)
    found, done = _found.get(repo_url), []
    if not found or found["state"] != "done" or not found["fits"]:
        raise ValueError("Test them together first.")
    git = GitAgent(repo_url, work_folder())
    async with merging.setdefault(git.repo_url.lower(), asyncio.Lock()):
        tasks: list[Optional[Task]] = [await get_task(number) for number in found["fits"]]
        same = (await git._git("ls-remote", git.repo_url, "HEAD")).split()[:1] == [found["base"]]
        for task in tasks:
            same = same and task and task.status == TaskStatus.PENDING and (await git.get_pr(_number(task)))["sha"] == found["heads"][task.id]
        if not same:
            _found.pop(repo_url, None)
            events.changed()
            raise ValueError("Something changed since the test. Test them together again.")
        problem = ""
        for task in tasks:
            try:
                issue = await issues.of_task(task)
                await git.merge_pr(_number(task), f"Task #{task.id}: {task.title}", found["heads"][task.id], issue[0] if issue else "")
            except (Conflict, MergeRefused, Moved) as e:
                problem = f" Stopped at #{task.id}: {e}"
                break
            await update_task_status(task.id, TaskStatus.DONE, note="Merged by you, after a test together with the others")
            done.append(f"#{task.id}")
        _found.pop(repo_url, None)
        events.changed()
    return (f"Merged {', '.join(done)}." if done else "Nothing was merged.") + problem


async def stop() -> None:
    jobs = list(_jobs.values())
    for job in jobs:
        job.cancel()
    await asyncio.gather(*jobs, return_exceptions=True)

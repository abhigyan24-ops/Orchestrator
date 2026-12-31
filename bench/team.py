"""The whole team on one task of the scoreboard. Started by `python bench/run.py team` in a container, never by hand.

It reads one line of JSON from its input: the task, without its hidden tests, and the keys. Keys come that way, and not as variables
of the container, because the team also runs the tests that its models wrote, and those could read the variables of every program there.
The last line of the output is the answer. GitHub is played by a repository on the disk. Everything else is the real team.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

LONGEST_PAUSE = 10 * 60      # seconds. A longer one is a limit per day, and then the measurement stops
DIFFICULTY = {"easy": 2, "medium": 3, "hard": 4}       # what a person would choose in the form


def files_between(repo: Path, old: str, new: str) -> dict:
    """What changed, with the complete new text. None is a deleted file."""
    def git(*args) -> str:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True).stdout.decode("utf-8", "replace")

    there = set(git("ls-tree", "-r", "-z", "--name-only", new).split("\0"))
    return {name: git("show", f"{new}:{name}") if name in there else None
            for name in git("diff", "-z", "--name-only", "--no-renames", old, new).split("\0") if name}


async def rested(task) -> bool:
    """The control room puts a task that waits for a model back in the queue when one is free again. Nobody else does that here."""
    from core.router import router
    from core.task_manager import retry_waiting_tasks

    pause = router.free_in(*router.waiting.get(task.id, (0,)))
    if pause is None or pause > LONGEST_PAUSE:
        return False
    await asyncio.sleep(pause + 1 if pause else 0)
    return bool(await retry_waiting_tasks(task.project_id))


async def work_on(task, folder: Path) -> dict:
    """The files that the team changed, and whether it merged them itself. A task that waits for a person counts with its open pull request."""
    from core import events, swarm, task_manager, workers
    from core.models import TaskStatus
    from db.connection import get_connection
    from tests.local_github import URL, LocalGitHub, git, make_remote

    remote = make_remote(folder, task.start)
    os.environ["GIT_CONFIG_GLOBAL"] = str(folder / "gitconfig")
    swarm.GitAgent = workers.GitAgent = LocalGitHub
    LocalGitHub.pulls, LocalGitHub.checks, LocalGitHub.feedback = {}, [], []
    swarm.CHECKS_PAUSE, swarm.FIRST_CHECK_SECONDS = 0, (0, 0)      # nobody else tests this repository

    started = time.monotonic()
    added = await task_manager.add_task(task.name, task.title, "backend", task.text, complexity_score=DIFFICULTY[task.level], repo_url=URL)
    while True:
        await swarm.execute_task_with_swarm(*await task_manager.claim_for_swarm())
        seconds, done = time.monotonic() - started, await task_manager.get_task(added.id)
        if done.status != TaskStatus.WAITING_QUOTA or not await rested(done):
            break
    story = [(e["message"], e["detail"] or "") for e in await events.history(added.id)]
    async with get_connection() as c:
        calls = [dict(r) for r in await c.fetch("SELECT role, provider, model, ok, prompt_tokens + completion_tokens AS tokens FROM llm_calls WHERE task_id = $1 ORDER BY id", added.id)]
    facts = {"seconds": seconds, "status": done.status.value, "summary": done.result_summary or "", "story": story, "calls": calls}

    if done.status == TaskStatus.WAITING_QUOTA or not any(c["ok"] for c in calls):
        return facts | {"problem": "quota"}
    pull = LocalGitHub.pulls.get(len(LocalGitHub.pulls))
    if done.status not in (TaskStatus.DONE, TaskStatus.PENDING) or not pull:
        return facts | {"problem": "gave up"}
    first = git("rev-list", "--max-parents=0", "main", cwd=remote)
    return facts | {"files": files_between(remote, first, pull["sha"]), "merged": done.status == TaskStatus.DONE}


async def main(job: dict) -> dict:
    from bench.board import Task
    from core.router import router
    from db.connection import apply_schema, close_pool, init_pool

    await init_pool(os.environ["DATABASE_URL"])
    try:
        await apply_schema()
        await router.ready()
        if not router.candidates():
            return {"problem": "quota", "summary": "No provider gave a model. Are the keys right?", "seconds": 0}
        with tempfile.TemporaryDirectory(prefix="team_", ignore_cleanup_errors=True) as folder:
            answer = await work_on(Task(**job["task"]), Path(folder))
        return answer | {"uses": ", ".join(p.label for p in router.providers.values() if p.models)}
    finally:
        await close_pool()


if __name__ == "__main__":
    from core import isolation
    isolation.close_server()
    job = json.loads(sys.stdin.readline())
    os.environ.update(job["keys"])
    print("\n" + json.dumps(asyncio.run(main(job))))

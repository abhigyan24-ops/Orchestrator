"""The background jobs of the server: the swarm workers and the watchdog."""
import asyncio
import os

from core import events, sentinel, settings
from core.git_agent import GitAgent
from core.swarm import execute_task_with_swarm
from core.task_manager import TaskStatus, claim_for_swarm, recover_lost_tasks, retry_waiting_tasks, update_task_status
from db.connection import get_connection

IDLE_SECONDS = 60


class Workers:
    def __init__(self):
        self.enabled = False
        self._tasks: set[asyncio.Task] = set()
        self._watchdog: asyncio.Task | None = None

    # ---- Swarm ----

    def start_swarm(self) -> None:
        self.enabled = True
        count = max(1, int(os.environ.get("SWARM_WORKERS", "2")))
        for _ in range(count - len(self._tasks)):
            task = asyncio.create_task(self._work())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        events.changed()

    def stop_swarm(self) -> None:
        """Take no new tasks. Tasks that are being worked on are finished."""
        self.enabled = False
        events.changed()

    async def _work(self) -> None:
        with events.listen() as signal:
            while self.enabled:
                signal.clear()
                try:
                    claimed = await claim_for_swarm()
                    if claimed:
                        await execute_task_with_swarm(*claimed)
                        continue
                except Exception as e:
                    print(f"Swarm worker: {e!r}")
                try:
                    await asyncio.wait_for(signal.wait(), IDLE_SECONDS)
                except asyncio.TimeoutError:
                    pass
                await asyncio.sleep(0.5)   # several changes often come together

    # ---- Watchdog ----

    def start_watchdog(self) -> None:
        if self._watchdog is None or self._watchdog.done():
            self._watchdog = asyncio.create_task(self._watch())

    @property
    def watching(self) -> bool:
        return self._watchdog is not None and not self._watchdog.done()

    async def _watch(self) -> None:
        minutes = float(os.environ.get("SENTINEL_POLL_INTERVAL_MINUTES", "5"))
        while True:
            for check in (recover_lost_tasks, sentinel.check_stalled_tasks, sync_pull_requests, self._check_projects):
                try:
                    await check()
                except Exception as e:
                    print(f"Watchdog: {check.__name__}: {e!r}")
            await asyncio.sleep(minutes * 60)

    async def _check_projects(self) -> None:
        async with get_connection() as c:
            projects = [r["project_id"] for r in await c.fetch(
                "SELECT DISTINCT project_id FROM tasks WHERE status IN ('waiting_quota', 'failed', 'tests_failed')")]
        for project in projects:
            await retry_waiting_tasks(project)
            await sentinel.detect_repeating_failures(project)

    async def stop(self) -> None:
        """For the shutdown of the server: running tasks go back into the queue."""
        self.enabled = False
        jobs = [*self._tasks, *([self._watchdog] if self._watchdog else [])]
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self._watchdog = None


async def sync_pull_requests() -> None:
    """Notice what a person did on GitHub with the pull requests that waited for them."""
    async with get_connection() as c:
        rows = await c.fetch(
            "SELECT id, repo_url, pr_url FROM tasks WHERE status IN ('pending', 'tests_failed') AND pr_url LIKE 'https://github.com/%' AND repo_url IS NOT NULL")
    for row in rows:
        try:
            pr = await GitAgent(row["repo_url"], "").get_pr(int(row["pr_url"].rstrip("/").rsplit("/", 1)[-1]))
        except (RuntimeError, ValueError) as e:
            print(f"Watchdog: task #{row['id']}: {e}")
            continue
        if pr["merged"]:
            await update_task_status(row["id"], TaskStatus.DONE, note="Merged on GitHub")
        elif pr["state"] == "closed":
            await update_task_status(row["id"], TaskStatus.CANCELLED, note="The pull request was closed on GitHub")


async def restore_swarm() -> None:
    """Continue after a restart if the swarm was on before it."""
    if await settings.get("swarm_enabled"):
        workers.start_swarm()


workers = Workers()

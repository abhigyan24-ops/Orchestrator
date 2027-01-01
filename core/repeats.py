"""Jobs that come back every night or every week, such as "write a test for the code that has the fewest".

Nobody reads the task again before it starts, so a person always sees the result before it is merged. And a job does not
come back while its last result is still open: otherwise pull requests and used up quota would pile up without anybody looking.
"""
from datetime import datetime, timedelta, timezone

from asyncpg import Connection

from core import events
from core.git_agent import normalize_repo_url
from core.task_manager import add_task
from db.connection import after_commit, transaction

MOST = 10
AWAKE_HOURS = 12        # a free server stays awake this long for the next job. Without any visitor it sleeps, and the job waits until it wakes up


async def add(project_id: str, repo_url: str, title: str, category: str, days: int, first_at: datetime, description: str = "",
              acceptance_criteria: str = "", complexity_score: int = 2) -> int:
    now = datetime.now(timezone.utc)
    if not now - timedelta(minutes=5) <= first_at <= now + timedelta(days=days + 1):
        raise ValueError("The first time has to be within the next days.")
    async with transaction() as c:
        await c.execute("SELECT pg_advisory_xact_lock(730503)")
        if await c.fetchval("SELECT COUNT(*) FROM repeats") >= MOST:
            raise ValueError(f"There can be at most {MOST} jobs that repeat.")
        number = await c.fetchval(
            "INSERT INTO repeats (project_id, repo_url, title, category, description, acceptance_criteria, complexity_score, days, next_at) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id",
            project_id, normalize_repo_url(repo_url), title, category, description, acceptance_criteria, complexity_score, days, first_at)
        after_commit(events.changed)
    return number


async def remove(number: int) -> None:
    async with transaction() as c:
        if not await c.fetchval("DELETE FROM repeats WHERE id = $1 RETURNING id", number):
            raise LookupError(f"Job {number} not found.")
        after_commit(events.changed)


async def overview() -> list[dict]:
    async with transaction() as c:
        return [dict(r) for r in await c.fetch("SELECT id, project_id, title, days, next_at FROM repeats ORDER BY next_at, id")]


async def create_due() -> int:
    """Create the tasks whose time has come. Missed times are not made up for, one task is enough. Returns how many there are."""
    created = 0
    async with transaction() as c:
        due = await c.fetch("SELECT id, project_id, repo_url, title, category, description, acceptance_criteria, complexity_score, days, next_at "
                            "FROM repeats WHERE next_at <= NOW() ORDER BY id FOR UPDATE SKIP LOCKED")
        for job in due:
            created += await _create(job, c)
        if due:
            after_commit(events.changed)
    return created


async def _create(job, c: Connection) -> bool:
    late = (datetime.now(timezone.utc) - job["next_at"]) // timedelta(days=job["days"])
    await c.execute("UPDATE repeats SET next_at = $2 WHERE id = $1", job["id"], job["next_at"] + timedelta(days=job["days"]) * (late + 1))
    if await c.fetchval("SELECT EXISTS (SELECT 1 FROM tasks WHERE repeat_id = $1 AND status NOT IN ('done', 'cancelled'))", job["id"]):
        return False
    task = await add_task(job["project_id"], job["title"], job["category"], description=job["description"], acceptance_criteria=job["acceptance_criteria"],
                          complexity_score=job["complexity_score"], repo_url=job["repo_url"], conn=c)
    await c.execute("UPDATE tasks SET repeat_id = $2 WHERE id = $1", task.id, job["id"])
    return True

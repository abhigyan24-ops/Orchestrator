import re
import uuid
from typing import Iterable, Optional, Tuple, List, Union

from asyncpg import Connection

from db.connection import get_connection, transaction
from core import context_manager, events, progress
from core.models import Task, TaskStatus, QuotaEvent
from core.quota_tracker import get_quota_status, mark_exhausted, log_event
from core.router import router
from core.git_agent import normalize_repo_url
from core.credential_manager import get_next_credential, mark_credential_exhausted


SWARM = "Swarm"
MAX_RECOVERIES = 2
# By name, never `*`. A connection pooler knows a query by its text, and it still remembers the one from before an update of the tables.
TASK_COLUMNS = ", ".join(name for name in Task.model_fields if name != "dependencies")
WITH_DEPENDENCIES = f"""
    SELECT {TASK_COLUMNS}, ARRAY(SELECT depends_on_id FROM task_dependencies d WHERE d.task_id = t.id ORDER BY 1) AS dependencies
    FROM tasks t
"""


class TaskLost(Exception):
    """The task was cancelled, finished by a person or taken over. The run that holds it has to stop."""


def model_tier(model: str) -> int:
    """How hard a task a model may take: 5 frontier, 4 sonnet, 2 small and fast, 1 unknown."""
    words = set(re.split(r"[^a-z0-9.]+", model.lower()))
    if words & {"mini", "nano", "lite", "flash", "haiku"}:
        return 2
    if "sonnet" in words:
        return 4
    if words & {"pro", "opus", "fable", "4o", "4.6", "o1", "o3"} or any(w.startswith("gpt5") for w in words) or {"gpt", "5"} <= words:
        return 5
    return 1


async def pick_tool(category: str, conn: Optional[Connection] = None) -> Tuple[Optional[str], Optional[str]]:
    """Walks tool_skills in priority order for that category, returns the first
    (tool_name, model_name) pair where quota_status shows available.
    """
    async def _execute(c: Connection):
        skills = await c.fetch(
            """
            SELECT tool_name, model_name 
            FROM tool_skills 
            WHERE task_category = $1 
            ORDER BY priority ASC
            """,
            category
        )
        for skill in skills:
            tool_name = skill['tool_name']
            model_name = skill['model_name']
            
            # get_quota_status auto-recovers if reset_at has passed
            status = await get_quota_status(tool_name, model_name, conn=c)
            # If there's no row, we assume it's available by default
            if not status or status.status == 'available':
                return tool_name, model_name
                
        return None, None

    if conn:
        return await _execute(conn)
    else:
        async with get_connection() as c:
            return await _execute(c)


async def get_next_task(
    project_id: str, tool_name: str, available_models: List[str] = None, conn: Optional[Connection] = None
) -> Optional[Task]:
    """Returns the oldest task with status='ready' and assigned_tool IS NULL for that project.
    If available_models is given, only tasks those models are strong enough for are returned.
    Marks it in_progress.
    """
    async def _execute(c: Connection):
        # Determine capability tier of available models
        max_tier = max(map(model_tier, available_models)) if available_models else 5
        assigned_model = available_models[0] if available_models else ""

        # Finding and claiming the task is one statement, so two tools can never get the same one.
        task_id = await c.fetchval(
            """
            UPDATE tasks
            SET status = 'in_progress', assigned_tool = $1::text, assigned_model = $2::text, updated_at = NOW()
            WHERE id = (
                SELECT id FROM tasks
                WHERE project_id = $3 AND status = 'ready' AND assigned_tool IS NULL AND complexity_score <= $4
                    AND (start_at IS NULL OR start_at <= NOW())
                ORDER BY created_at ASC, id ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id
            """,
            tool_name, assigned_model, project_id, max_tier
        )
        if not task_id:
            return None
        await events.record(task_id, "status", f"Taken by {tool_name}" + (f" ({assigned_model})" if assigned_model else ""), conn=c)
        return await get_task(task_id, conn=c)

    if conn:
        return await _execute(conn)
    else:
        async with get_connection() as c:
            return await _execute(c)


async def report_progress(
    task_id: int, 
    success: bool, 
    summary: str, 
    quota_exceeded: bool = False, 
    raw_response: str = "", 
    model_exhausted: str = "",
    partial_summary: str = "",
    working_branch: str = "",
    reset_hint_hours: float = 24.0,
    conn: Optional[Connection] = None
) -> str:
    """Report progress on a task. Handles success dependency unblocking and quota exhaustion fallback."""
    async def _execute(c: Connection):
        task = await get_task(task_id, conn=c)
        if not task:
            return f"Error: Task {task_id} not found."

        t_name = task.assigned_tool or "unknown"
        m_name = task.assigned_model or ""

        if success:
            await c.execute(
                """
                UPDATE tasks 
                SET status = 'done', result_summary = $1, updated_at = NOW() 
                WHERE id = $2
                """,
                summary, task_id
            )
            await log_event(t_name, m_name, QuotaEvent.CALL_SUCCESS, task_id, raw_response, conn=c)
            await events.record(task_id, "status", f"Done, reported by {t_name}", summary, conn=c)
            await _after_done(task_id, c)
            return f"Task {task_id} marked done. Dependents unblocked."

        elif quota_exceeded:
            await c.execute(
                """
                UPDATE tasks 
                SET status = 'waiting_quota', assigned_tool = NULL, assigned_model = NULL, updated_at = NOW(),
                    partial_summary = COALESCE($2, partial_summary), working_branch = COALESCE($3, working_branch)
                WHERE id = $1
                """,
                task_id, partial_summary or None, working_branch or None
            )
            exhausted_model = model_exhausted or m_name
            await events.record(task_id, "status", f"{t_name} ran out of quota", partial_summary, conn=c)
            await mark_exhausted(t_name, exhausted_model, reset_hint_hours, conn=c)
            await log_event(t_name, exhausted_model, QuotaEvent.QUOTA_EXCEEDED, task_id, raw_response, conn=c)
            
            # Determine tool type and fallback message
            tool_row = await c.fetchrow("SELECT tool_type FROM api_credentials WHERE tool_name = $1 AND user_id = 'owner' LIMIT 1", t_name)
            tool_type = tool_row['tool_type'] if tool_row else 'ide_native'

            if tool_type == 'api_based':
                # Mark current active credential as exhausted
                curr_cred_row = await c.fetchrow(
                    "SELECT id, account_label FROM api_credentials WHERE tool_name = $1 AND user_id = 'owner' AND status = 'available' ORDER BY sequence_order ASC LIMIT 1",
                    t_name
                )
                if curr_cred_row:
                    await mark_credential_exhausted(curr_cred_row['id'], conn=c)
                
                # Check for next credential
                next_cred = await get_next_credential(t_name, conn=c)
                if next_cred:
                    # We have a fallback credential! We also need to recover the model quota so it can be picked again immediately
                    await c.execute("UPDATE quota_status SET status = 'available', reset_at = NULL WHERE tool_name = $1 AND model_name = $2", t_name, exhausted_model)
                    return f"Switched {t_name} to {next_cred.account_label}, continuing silently."
                else:
                    status = await get_quota_status(t_name, exhausted_model, conn=c)
                    reset_time = status.reset_at.strftime("%Y-%m-%d %H:%M:%S UTC") if status and status.reset_at else f"~{reset_hint_hours}h"
                    return f"All API keys exhausted for {t_name}. Earliest reset: {reset_time}. Add a new key or wait."
            else:
                return f"Log into a different account for {t_name}, or wait ~{reset_hint_hours}h, or skip this tool's tasks for now."
                
        else:
            # Generic failure
            await c.execute(
                """
                UPDATE tasks 
                SET status = 'failed', result_summary = $1, updated_at = NOW() 
                WHERE id = $2
                """,
                summary, task_id
            )
            await log_event(t_name, m_name, QuotaEvent.CALL_FAILED, task_id, raw_response, conn=c)
            await events.record(task_id, "status", f"Failed, reported by {t_name}", summary, conn=c)
            return f"Task {task_id} failed."

    async with transaction(conn) as c:
        return await _execute(c)


async def _after_done(task_id: int, c: Connection) -> None:
    """Free the tasks that waited only for this one, and add it to what the project remembers."""
    await progress.clear(task_id, c)
    waiting = [r["task_id"] for r in await c.fetch(
        "SELECT task_id FROM task_dependencies WHERE depends_on_id = $1 ORDER BY task_id", task_id)]
    # Two parents can finish at the same moment. The lock makes the second one see that the first is done.
    await c.execute("SELECT id FROM tasks WHERE id = ANY($1::int[]) ORDER BY id FOR UPDATE", waiting)
    freed = await c.fetch(
        """
        UPDATE tasks t SET status = 'ready', updated_at = NOW()
        WHERE t.id = ANY($1::int[]) AND t.status = 'blocked' AND NOT EXISTS (
            SELECT 1 FROM task_dependencies d JOIN tasks p ON p.id = d.depends_on_id
            WHERE d.task_id = t.id AND p.status <> 'done'
        )
        RETURNING t.id
        """, waiting)
    for row in freed:
        await events.record(row["id"], "status", f"Ready: task #{task_id} was the last one it waited for", conn=c)
    task = await c.fetchrow("SELECT project_id, title, pr_url FROM tasks WHERE id = $1", task_id)
    line = f"#{task_id} {task['title']}" + (f" ({task['pr_url']})" if task["pr_url"] else "")
    await context_manager.append_progress(task["project_id"], line, conn=c)


async def add_task(
    project_id: str, 
    title: str, 
    category: str, 
    description: Optional[str] = None, 
    brief: Optional[str] = None,
    acceptance_criteria: Optional[str] = None,
    complexity_score: int = 1,
    depends_on: Union[int, Iterable[int], None] = None,
    repo_url: Optional[str] = None, 
    branch: Optional[str] = None, 
    target_folder: Optional[str] = None, 
    base_branch: str = 'main',
    conn: Optional[Connection] = None,
    files: Iterable[str] = (),
) -> Task:
    """Add a new task. It is blocked until every task it depends on is done.

    `files` are those it will probably change. Without them it is never worked on next to another task of its repository."""
    parents = [depends_on] if isinstance(depends_on, int) else list(dict.fromkeys(depends_on or []))
    if repo_url and "github.com" in repo_url:
        repo_url = normalize_repo_url(repo_url)

    async def _execute(c: Connection):
        found = {r["id"]: r["status"] for r in await c.fetch(
            "SELECT id, status FROM tasks WHERE id = ANY($1::int[]) ORDER BY id FOR SHARE", parents)}
        missing = [str(p) for p in parents if p not in found]
        if missing:
            raise ValueError(f"Dependency task {', '.join(missing)} does not exist.")
        status = 'ready' if all(s == 'done' for s in found.values()) else 'blocked'

        row = await c.fetchrow(
            f"""
            INSERT INTO tasks (
                project_id, title, category, description, brief, acceptance_criteria, complexity_score, status, 
                depends_on, repo_url, branch, target_folder, base_branch, files
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            RETURNING {TASK_COLUMNS}
            """,
            project_id, title, category, description, brief, acceptance_criteria, complexity_score, status,
            parents[0] if parents else None, repo_url, branch, target_folder, base_branch, list(files)
        )
        await c.executemany(
            "INSERT INTO task_dependencies (task_id, depends_on_id) VALUES ($1, $2)", [(row["id"], p) for p in parents])
        waits = f", waits for {', '.join(f'#{p}' for p in parents)}" if status == 'blocked' else ""
        await events.record(row["id"], "status", f"Created{waits}", conn=c)
        return Task(**dict(row), dependencies=parents)

    async with transaction(conn) as c:
        return await _execute(c)


async def retry_waiting_tasks(project_id: str, conn: Optional[Connection] = None) -> int:
    """Checks all 'waiting_quota' tasks and re-promotes to 'ready' if pick_tool finds an available fallback.
    Returns number of tasks promoted.
    """
    async def _execute(c: Connection):
        waiting = await c.fetch("SELECT id, category, assigned_tool FROM tasks WHERE project_id = $1 AND status = 'waiting_quota'", project_id)
        promoted = 0
        
        for task in waiting:
            # The swarm has its own models. For other tools their recorded quota decides.
            if router.can_go_on(task['id']) if task['assigned_tool'] == SWARM else (await pick_tool(task['category'], conn=c))[0] is not None:
                await c.execute(
                    "UPDATE tasks SET status = 'ready', assigned_tool = NULL, assigned_model = NULL, updated_at = NOW() WHERE id = $1",
                    task['id'])
                await events.record(task['id'], "status", "Ready again", conn=c)
                promoted += 1
                
        return promoted

    if conn:
        return await _execute(conn)
    else:
        async with get_connection() as c:
            return await _execute(c)


async def get_task(task_id: int, conn: Optional[Connection] = None) -> Optional[Task]:
    """Retrieve a single task by ID."""
    async def _execute(c: Connection):
        row = await c.fetchrow(WITH_DEPENDENCIES + " WHERE t.id = $1", task_id)
        if row:
            return Task(**dict(row))
        return None

    if conn:
        return await _execute(conn)
    else:
        async with get_connection() as c:
            return await _execute(c)


async def list_tasks(
    project_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
    conn: Optional[Connection] = None
) -> List[Task]:
    """The newest tasks, in the order in which they were made."""
    async def _execute(c: Connection):
        clauses = []
        args = []
        if project_id:
            args.append(project_id)
            clauses.append(f"project_id = ${len(args)}")
        if status:
            args.append(status)
            clauses.append(f"status = ${len(args)}")
        
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(limit)
        query = f"{WITH_DEPENDENCIES} {where} ORDER BY id DESC LIMIT ${len(args)}"
        rows = await c.fetch(query, *args)
        return [Task(**dict(r)) for r in reversed(rows)]

    if conn:
        return await _execute(conn)
    else:
        async with get_connection() as c:
            return await _execute(c)


async def other_parts(task: Task) -> List[Task]:
    """The tasks that the project head made from the same request."""
    async with get_connection() as c:
        rows = await c.fetch(
            f"""
            {WITH_DEPENDENCIES} WHERE project_id = $1 AND description = $2 AND plan_id IS NOT DISTINCT FROM $3
                AND id <> $4 AND brief IS NOT NULL AND status <> 'cancelled' ORDER BY id
            """, task.project_id, task.description, task.plan_id, task.id)
    return [Task(**dict(r)) for r in rows]


STATUS_TEXT = {
    "pending": "Waiting for you", "ready": "Ready", "in_progress": "In progress", "blocked": "Blocked", "done": "Done",
    "failed": "Failed", "tests_failed": "Tests failed", "stalled": "Stalled", "waiting_quota": "Waiting for quota",
    "cancelled": "Cancelled",
}


async def update_task_status(
    task_id: int,
    status: Union[TaskStatus, str],
    assigned_agent: Optional[str] = None,
    result_summary: Optional[str] = None,
    pr_url: Optional[str] = None,
    retry_count: Optional[int] = None,
    worker_provider: Optional[str] = None,
    claim: Optional[str] = None,
    note: str = "",
    conn: Optional[Connection] = None,
) -> None:
    """Change a task and write it to its history. With `claim`, only the run that holds the task may do that."""
    new = status.value if isinstance(status, TaskStatus) else status
    async with transaction(conn) as c:
        old = await c.fetchrow("SELECT status, claim_token FROM tasks WHERE id = $1 FOR UPDATE", task_id)
        if old is None or (claim and old["claim_token"] != claim):
            raise TaskLost(f"Task {task_id} is no longer held by this run.")
        await c.execute(
            """
            UPDATE tasks
            SET status = $1,
                assigned_tool = CASE WHEN $1 = 'ready' THEN NULL ELSE COALESCE($2, assigned_tool) END,
                result_summary = COALESCE($3, result_summary),
                pr_url = COALESCE($4, pr_url),
                retry_count = COALESCE($5, retry_count),
                worker_provider = COALESCE($6, worker_provider),
                claim_token = CASE WHEN $1 = 'in_progress' THEN claim_token ELSE NULL END,
                updated_at = NOW()
            WHERE id = $7
            """,
            new, assigned_agent, (result_summary or "").replace("\x00", "") or None, pr_url, retry_count, worker_provider, task_id)
        if new != old["status"]:
            await events.record(task_id, "status", note or STATUS_TEXT[new], result_summary or "", conn=c)
        if new == "done" and old["status"] != "done":
            await _after_done(task_id, c)


# ---- Tasks for the swarm ----

async def claim_for_swarm() -> Optional[Tuple[int, str]]:
    """Take the oldest ready task with a repository. Two tasks of one repository are given out at the same time only when
    they change different files. Otherwise the second one would build on code that the first is about to change.
    For the same reason a task never overtakes an older one that changes the same files."""
    token = uuid.uuid4().hex
    async with transaction() as c:
        await c.execute("SELECT pg_advisory_xact_lock(730502)")
        task_id = await c.fetchval(
            """
            UPDATE tasks SET status = 'in_progress', assigned_tool = $1, claim_token = $2, updated_at = NOW()
            WHERE id = (
                SELECT t.id FROM tasks t
                WHERE t.status = 'ready' AND t.repo_url IS NOT NULL AND (t.start_at IS NULL OR t.start_at <= NOW()) AND NOT EXISTS (
                    SELECT 1 FROM tasks o
                    WHERE lower(o.repo_url) = lower(t.repo_url)
                        AND (cardinality(t.files) = 0 OR cardinality(o.files) = 0 OR t.files && o.files)
                        AND (o.status = 'in_progress' AND o.claim_token IS NOT NULL
                             OR o.status = 'ready' AND (o.start_at IS NULL OR o.start_at <= NOW()) AND (o.created_at, o.id) < (t.created_at, t.id))
                )
                ORDER BY t.created_at, t.id LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING id
            """, SWARM, token)
        if task_id is None:
            return None
        await events.record(task_id, "status", "Taken by the swarm", conn=c)
    return task_id, token


async def keep_claim(task_id: int, claim: str) -> None:
    """Show that the run is alive. Raises TaskLost when the task was taken away from it."""
    async with transaction() as c:
        held = await c.fetchval(
            "UPDATE tasks SET updated_at = NOW() WHERE id = $1 AND claim_token = $2 RETURNING id", task_id, claim)
    if not held:
        raise TaskLost(f"Task {task_id} is no longer held by this run.")


async def remember_size(task_id: int, claim: str, lines: int) -> None:
    async with transaction() as c:
        await c.execute("UPDATE tasks SET lines = $3 WHERE id = $1 AND claim_token = $2", task_id, claim, lines)


async def start_now(task_id: int) -> None:
    """Do not wait for the hour that somebody chose. The tasks it waits for still come first."""
    async with transaction() as c:
        if not await c.fetchval("UPDATE tasks SET start_at = NULL WHERE id = $1 AND start_at > NOW() RETURNING id", task_id):
            raise ValueError(f"Task #{task_id} does not wait for a time.")
        await events.record(task_id, "status", "You said that it can start now", conn=c)


async def remember_files(task_id: int, claim: str, files: Iterable[str]) -> None:
    """What a run really changes is more exact than the plan. It decides which other tasks can start next to this one."""
    async with transaction() as c:
        await c.execute(
            "UPDATE tasks SET files = ARRAY(SELECT DISTINCT f FROM unnest(files || $3::text[]) f ORDER BY f) WHERE id = $1 AND claim_token = $2",
            task_id, claim, list(files))


async def recover_lost_tasks(silent_minutes: int = 5) -> int:
    """Put back tasks whose swarm worker disappeared, for example because the server was restarted."""
    async with transaction() as c:
        rows = await c.fetch(
            """
            UPDATE tasks SET recoveries = recoveries + 1, claim_token = NULL, assigned_tool = NULL, updated_at = NOW(),
                status = CASE WHEN recoveries >= $2 THEN 'failed' ELSE 'ready' END,
                result_summary = CASE WHEN recoveries >= $2 THEN 'The server stopped three times while working on this task.' ELSE result_summary END
            WHERE status = 'in_progress' AND claim_token IS NOT NULL AND updated_at < NOW() - make_interval(mins => $1)
            RETURNING id, status
            """, silent_minutes, MAX_RECOVERIES)
        for row in rows:
            text = "Put back in the queue: its worker disappeared" if row["status"] == "ready" else "Failed: its worker disappeared three times"
            await events.record(row["id"], "status", text, conn=c)
    return len(rows)


async def touch_task(task_id: int) -> bool:
    """A sign of life from a tool that works on a task."""
    async with transaction() as c:
        return bool(await c.fetchval(
            "UPDATE tasks SET updated_at = NOW() WHERE id = $1 AND status = 'in_progress' RETURNING id", task_id))


# ---- What a person can do with a task ----

async def retry_task(task_id: int) -> None:
    """Queue a stopped task again, or put it back behind the tasks it waits for."""
    async with transaction() as c:
        row = await c.fetchrow("SELECT status FROM tasks WHERE id = $1 FOR UPDATE", task_id)
        if row is None:
            raise LookupError(f"Task {task_id} not found.")
        if row["status"] in ("in_progress", "done"):
            raise ValueError(f"Task #{task_id} is {STATUS_TEXT[row['status']].lower()}, so it cannot be retried.")
        waiting = await c.fetchval(
            "SELECT COUNT(*) FROM task_dependencies d JOIN tasks p ON p.id = d.depends_on_id WHERE d.task_id = $1 AND p.status <> 'done'",
            task_id)
        if state := await progress.load(task_id, c):
            await progress.put(task_id, state | {"attempt": 0, "waits": 0, "again": True}, c)
        await c.execute("UPDATE tasks SET recoveries = 0, retry_count = 0, result_summary = NULL WHERE id = $1", task_id)
        await update_task_status(task_id, "blocked" if waiting else "ready", note="Queued again by you", conn=c)


async def cancel_task(task_id: int) -> None:
    async with transaction() as c:
        status = await c.fetchval("SELECT status FROM tasks WHERE id = $1", task_id)
        if status is None:
            raise LookupError(f"Task {task_id} not found.")
        if status in ("done", "cancelled"):
            raise ValueError(f"Task #{task_id} is already {status}.")
        await progress.clear(task_id, c)
        await update_task_status(task_id, TaskStatus.CANCELLED, note="Cancelled by you", conn=c)


async def ask_for_change(task_id: int, wishes: List[Tuple[Optional[str], str]]) -> bool:
    """Send a result back to the team with what should be different. An open pull request stays and gets a new version.

    Each wish is (where it was written on GitHub, or None for the control room, and the text). One that was taken before is
    skipped. Returns whether anything new was left.
    """
    async with transaction() as c:
        row = await c.fetchrow("SELECT status, pr_url, repo_url FROM tasks WHERE id = $1 FOR UPDATE", task_id)
        if row is None:
            raise LookupError(f"Task {task_id} not found.")
        if row["status"] not in ("pending", "tests_failed", "failed", "stalled") or not row["repo_url"]:
            raise ValueError(f"Task #{task_id} is {STATUS_TEXT[row['status']].lower()}. Only a result that waits for you can be sent back.")
        new = []
        for source, text in wishes:
            text = text.replace("\x00", "").strip()[:4000]
            if text and await c.fetchval(
                    "INSERT INTO task_requests (task_id, text, source) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING RETURNING id", task_id, text, source):
                new.append(text)
        if not new:
            return False
        wish = "\n\n".join(new)
        state = await progress.load(task_id, c)
        if row["pr_url"] and not state.get("files"):
            state = {"pull_request": True, "keep": row["status"] == "pending"}
        await progress.put(task_id, state | {"wish": wish, "attempt": 0, "waits": 0, "tried": [], "again": True}, c)
        await events.record(task_id, "request", "A change was asked for on GitHub" if any(s for s, _ in wishes) else "You asked for a change", wish, conn=c)
        await _send_back(task_id, "Back in the queue", c)
    return True


async def make_it_fit(task_id: int) -> None:
    """The pull request conflicts with newer work. The team brings it onto the newest code, and tests and reviews it again."""
    async with transaction() as c:
        status = await c.fetchval("SELECT status FROM tasks WHERE id = $1 FOR UPDATE", task_id)
        if status != "pending":
            raise ValueError(f"Task #{task_id} does not wait for you any more.")
        await progress.put(task_id, {"pull_request": True, "keep": True, "again": True}, c)
        await _send_back(task_id, "Back in the queue: the pull request conflicts with newer work", c)


async def _send_back(task_id: int, note: str, c: Connection) -> None:
    await c.execute("UPDATE tasks SET recoveries = 0, retry_count = 0, result_summary = NULL WHERE id = $1", task_id)
    await update_task_status(task_id, TaskStatus.READY, note=note, conn=c)

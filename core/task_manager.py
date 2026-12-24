import asyncio
import os
import re
from typing import Optional, Tuple, List

from asyncpg import Connection

from db.connection import get_connection
from core.models import Task, TaskStatus, QuotaEvent
from core.quota_tracker import get_quota_status, mark_exhausted, log_event
from core.credential_manager import get_next_credential, mark_credential_exhausted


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
        updated = await c.fetchrow(
            """
            UPDATE tasks
            SET status = 'in_progress', assigned_tool = $1::text, assigned_model = $2::text, updated_at = NOW()
            WHERE id = (
                SELECT id FROM tasks
                WHERE project_id = $3 AND status = 'ready' AND assigned_tool IS NULL AND complexity_score <= $4
                ORDER BY created_at ASC, id ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING *
            """,
            tool_name, assigned_model, project_id, max_tier
        )
        if not updated:
            return None
        return Task(**dict(updated))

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
        task_row = await c.fetchrow("SELECT * FROM tasks WHERE id = $1", task_id)
        if not task_row:
            return f"Error: Task {task_id} not found."
            
        task = Task(**dict(task_row))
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
            
            # Unblock dependents
            await c.execute(
                """
                UPDATE tasks 
                SET status = 'ready', updated_at = NOW() 
                WHERE depends_on = $1 AND status = 'blocked'
                """,
                task_id
            )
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
            return f"Task {task_id} failed."

    if conn:
        return await _execute(conn)
    async with get_connection() as c, c.transaction():
        return await _execute(c)


async def add_task(
    project_id: str, 
    title: str, 
    category: str, 
    description: Optional[str] = None, 
    brief: Optional[str] = None,
    acceptance_criteria: Optional[str] = None,
    complexity_score: int = 1,
    depends_on: Optional[int] = None, 
    repo_url: Optional[str] = None, 
    branch: Optional[str] = None, 
    target_folder: Optional[str] = None, 
    base_branch: str = 'main',
    conn: Optional[Connection] = None
) -> Task:
    """Add a new task. It is blocked while the task it depends on is not done, else ready."""
    async def _execute(c: Connection):
        status = 'ready'
        if depends_on:
            parent_status = await c.fetchval("SELECT status FROM tasks WHERE id = $1", depends_on)
            if parent_status is None:
                raise ValueError(f"Dependency task {depends_on} does not exist.")
            if parent_status != 'done':
                status = 'blocked'

        row = await c.fetchrow(
            """
            INSERT INTO tasks (
                project_id, title, category, description, brief, acceptance_criteria, complexity_score, status, 
                depends_on, repo_url, branch, target_folder, base_branch
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
            RETURNING *
            """,
            project_id, title, category, description, brief, acceptance_criteria, complexity_score, status,
            depends_on, repo_url, branch, target_folder, base_branch
        )
        return Task(**dict(row))

    if conn:
        return await _execute(conn)
    else:
        async with get_connection() as c:
            return await _execute(c)


async def retry_waiting_tasks(project_id: str, conn: Optional[Connection] = None) -> int:
    """Checks all 'waiting_quota' tasks and re-promotes to 'ready' if pick_tool finds an available fallback.
    Returns number of tasks promoted.
    """
    async def _execute(c: Connection):
        waiting = await c.fetch("SELECT id, category FROM tasks WHERE project_id = $1 AND status = 'waiting_quota'", project_id)
        promoted = 0
        
        for task in waiting:
            t, m = await pick_tool(task['category'], conn=c)
            if t is not None:
                await c.execute("UPDATE tasks SET status = 'ready', updated_at = NOW() WHERE id = $1", task['id'])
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
        row = await c.fetchrow("SELECT * FROM tasks WHERE id = $1", task_id)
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
    """Retrieve tasks with optional filtering by project_id and status."""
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
        query = f"SELECT * FROM tasks {where} ORDER BY id ASC LIMIT ${len(args)}"
        rows = await c.fetch(query, *args)
        return [Task(**dict(r)) for r in rows]

    if conn:
        return await _execute(conn)
    else:
        async with get_connection() as c:
            return await _execute(c)

async def update_task_status(
    task_id: int, 
    status: str, 
    assigned_agent: Optional[str] = None,
    result_summary: Optional[str] = None,
    pr_url: Optional[str] = None,
    retry_count: Optional[int] = None,
    worker_provider: Optional[str] = None
):
    """Helper to update a task's status for the Swarm, record outputs, and unblock dependent tasks."""
    async with get_connection() as c, c.transaction():
        query = """
            UPDATE tasks 
            SET status = $1, 
                assigned_tool = COALESCE($2, assigned_tool),
                result_summary = COALESCE($3, result_summary),
                pr_url = COALESCE($4, pr_url),
                retry_count = COALESCE($5, retry_count),
                worker_provider = COALESCE($6, worker_provider),
                updated_at = NOW() 
            WHERE id = $7
        """
        status_str = status.value if hasattr(status, 'value') else str(status)
        await c.execute(query, status_str, assigned_agent, result_summary, pr_url, retry_count, worker_provider, task_id)
            
        if status in (TaskStatus.DONE, "done"):
            await c.execute(
                """
                UPDATE tasks 
                SET status = 'ready', updated_at = NOW() 
                WHERE depends_on = $1 AND status = 'blocked'
                """,
                task_id
            )

_swarm_running = False
_swarm_task = None

async def _swarm_worker_loop():
    global _swarm_running
    from core.swarm import execute_task_with_swarm
    while _swarm_running:
        try:
            async with get_connection() as c:
                task_id = await c.fetchval(
                    """
                    UPDATE tasks SET status = 'in_progress', assigned_tool = 'Worker Agent', updated_at = NOW()
                    WHERE id = (
                        SELECT id FROM tasks
                        WHERE status = 'ready' AND repo_url IS NOT NULL
                        ORDER BY created_at ASC, id ASC
                        LIMIT 1
                        FOR UPDATE SKIP LOCKED
                    )
                    RETURNING id
                    """
                )
            if task_id:
                await execute_task_with_swarm(task_id)
        except Exception as e:
            print(f"Swarm loop exception: {e}")
            
        await asyncio.sleep(10)

def set_swarm_status(enabled: bool):
    """Start or stop the background Swarm polling loop."""
    global _swarm_running, _swarm_task
    _swarm_running = enabled
    if enabled and (_swarm_task is None or _swarm_task.done()):
        _swarm_task = asyncio.create_task(_swarm_worker_loop())
        print("Swarm loop started.")
    elif not enabled:
        print("Swarm loop stopped.")

def get_swarm_status() -> bool:
    return _swarm_running


# ---- Sentinel Watchdog Monitor Loop ----

_sentinel_running = False
_sentinel_task = None

async def _sentinel_monitor_loop():
    """Background loop that wakes every SENTINEL_POLL_INTERVAL_MINUTES to
    check for stalled tasks and repeating failure patterns across all projects."""
    global _sentinel_running
    from core.sentinel import check_stalled_tasks, detect_repeating_failures

    poll_interval_minutes = int(os.environ.get("SENTINEL_POLL_INTERVAL_MINUTES", "5"))
    poll_interval_seconds = poll_interval_minutes * 60

    print(f"Sentinel monitor loop started (polling every {poll_interval_minutes}m).")
    while _sentinel_running:
        try:
            # 1. Check for stalled in_progress tasks
            await check_stalled_tasks()

            # 2. Check for repeating failure patterns per project
            async with get_connection() as c:
                project_rows = await c.fetch(
                    "SELECT DISTINCT project_id FROM tasks"
                )
            for row in project_rows:
                if not _sentinel_running:
                    break
                # 3. Put tasks back in the queue when a tool has quota again
                await retry_waiting_tasks(row["project_id"])
                await detect_repeating_failures(row["project_id"])

        except Exception as e:
            print(f"Sentinel monitor loop exception: {e}")

        await asyncio.sleep(poll_interval_seconds)


def set_sentinel_status(enabled: bool):
    """Start or stop the background Sentinel Watchdog polling loop."""
    global _sentinel_running, _sentinel_task
    _sentinel_running = enabled
    if enabled and (_sentinel_task is None or _sentinel_task.done()):
        _sentinel_task = asyncio.create_task(_sentinel_monitor_loop())
        print("Sentinel monitor loop started.")
    elif not enabled and _sentinel_task:
        _sentinel_task.cancel()
        _sentinel_task = None
        print("Sentinel monitor loop stopped.")


def get_sentinel_status() -> bool:
    return _sentinel_running

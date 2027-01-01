import re
from typing import Annotated, Literal, Optional
from fastapi import APIRouter, HTTPException, Depends
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from bench import board as scoreboard
from db.connection import get_connection
from core import agents, context_manager, events, issues, key_check, planner, plans, pm_llm, recording, repeats, results, security, settings, team, together
from core.git_agent import Conflict, GitAgent, _get_github_pat, extract_owner_repo
from core.models import TaskStatus
from core.encryption import decrypt_key, encrypt_key
from core.router import router as model_router
from core.task_manager import TASK_COLUMNS, TaskLost, WITH_DEPENDENCIES, add_task, ask_for_change, cancel_task, get_task, make_it_fit, retry_task, start_now, update_task_status
from core.workers import sync_pull_requests, workers
from mcp_server.auth import verify_token

# Secure all endpoints in this router
router = APIRouter(
    prefix="/api",
    tags=["dashboard"],
    dependencies=[Depends(verify_token)]
)


class CredentialCreate(BaseModel):
    tool_name: str
    account_label: str
    api_key: str
    sequence_order: int = 1
    tool_type: str = "api_based"


class TaskCreate(BaseModel):
    project_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    category: str = "backend"
    description: Optional[str] = None
    acceptance_criteria: Optional[str] = None
    complexity_score: int = Field(default=2, ge=1, le=5)
    depends_on: list[int] = []
    repo_url: Optional[str] = None
    branch: Optional[str] = None
    target_folder: Optional[str] = None


Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=plans.MAX_MESSAGE)]


class PlanMessage(BaseModel):
    text: Message


class PlanStart(PlanMessage):
    project_id: str = Field(min_length=1, max_length=200)
    repo_url: Optional[str] = None


class DraftTask(BaseModel):
    key: str = ""
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    category: Literal[team.CATEGORIES] = "general"
    brief: str = Field(default="", max_length=4000)
    acceptance_criteria: str = Field(default="", max_length=2000)
    complexity_score: int = Field(default=2, ge=1, le=5)
    depends_on: list[str] = []


class DraftEdit(BaseModel):
    version: int
    tasks: list[DraftTask] = Field(max_length=planner.MAX_TASKS)


class PlanApproval(BaseModel):
    version: int
    start_at: Optional[AwareDatetime] = None


DEFAULT_USER_ID = "owner"

@router.get("/credentials")
async def get_credentials():
    """Get all configured credentials for current user (of each key only its last four characters)."""
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT id, tool_name, account_label, sequence_order, status, tool_type, user_id, api_key FROM api_credentials WHERE user_id = $1 ORDER BY tool_name, sequence_order",
            DEFAULT_USER_ID
        )
        return [{k: v for k, v in r.items() if k != "api_key"} | {"ends": _end_of(r["api_key"])} for r in rows]


@router.post("/credentials")
async def add_credential(cred: CredentialCreate):
    """Add a new API credential. Its provider is asked first, and a key that it refuses is not saved."""
    try:
        key, said = await key_check.check(cred.tool_name, cred.api_key)
    except key_check.Refused as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        encrypted_key = encrypt_key(key)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))       # the server has no ENCRYPTION_KEY, or not a valid one
    async with get_connection() as conn:
        try:
            await conn.execute(
                """
                INSERT INTO api_credentials (tool_name, account_label, api_key, sequence_order, status, tool_type, user_id)
                VALUES ($1, $2, $3, $4, 'available', $5, $6)
                ON CONFLICT (tool_name, account_label) DO UPDATE
                SET api_key = EXCLUDED.api_key, status = 'available', tool_type = EXCLUDED.tool_type, sequence_order = EXCLUDED.sequence_order
                """,
                cred.tool_name, cred.account_label, encrypted_key, cred.sequence_order, cred.tool_type, DEFAULT_USER_ID
            )
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))
    await model_router.ready(force=True)
    return {"status": "success", "message": said or "Key saved."}


def _end_of(encrypted: str) -> str:
    """The last four characters, to recognise a key. Nothing of a short one."""
    try:
        key = decrypt_key(encrypted)
    except Exception:
        return ""
    return key[-4:] if len(key) >= 20 else ""


async def _github_token() -> str:
    try:
        return await _get_github_pat()
    except RuntimeError:
        return ""


@router.get("/security")
async def get_security():
    """What protects this server, and what its owner can still do. No key is part of the answer."""
    return await security.overview(await _github_token())


class ToolName(BaseModel):
    tool_name: str


@router.post("/credentials/test")
async def test_credential(req: ToolName):
    """Ask the provider about the key that is in use now, whether it was saved here or comes from the server settings."""
    name = req.tool_name.strip().lower()
    if name == "github pat":
        key = await _github_token()
    else:
        await model_router.ready()
        key = model_router.providers[name].key if name in model_router.providers else ""
    if not key or name not in key_check.ASK:
        raise HTTPException(status_code=404, detail="There is no key to test.")
    kind, said = await key_check.ask(name, key)
    model_router.key_was_tested(name, kind)
    return {"kind": kind, "message": said}


@router.delete("/credentials/{cred_id}")
async def delete_credential(cred_id: int):
    """Delete a credential by ID."""
    async with get_connection() as conn:
        await conn.execute("DELETE FROM api_credentials WHERE id = $1 AND user_id = $2", cred_id, DEFAULT_USER_ID)
    await model_router.ready(force=True)
    return {"status": "success"}


def _check_repo(repo_url: Optional[str]) -> None:
    if repo_url:
        try:
            extract_owner_repo(repo_url)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))


@router.get("/board")
async def get_board():
    """Everything the control room shows on its main page."""
    # Read before the data. A change in between then makes the page ask again, and never leaves it with old data.
    version = events.version()
    async with get_connection() as conn:
        tasks = await conn.fetch(f"""
            {WITH_DEPENDENCIES} WHERE status NOT IN ('done', 'cancelled') OR updated_at > NOW() - INTERVAL '30 days'
            ORDER BY id LIMIT 500
        """)
        latest = await conn.fetch("""
            SELECT DISTINCT ON (e.task_id) e.task_id, e.message, e.created_at
            FROM task_events e JOIN tasks t ON t.id = e.task_id WHERE t.status = 'in_progress' ORDER BY e.task_id, e.id DESC
        """)
    hidden = ("result_summary", "description", "brief", "acceptance_criteria", "partial_summary")
    return {
        "version": version,
        "tasks": [{k: v for k, v in dict(t).items() if k not in hidden} for t in tasks],
        "latest": {r["task_id"]: {"message": r["message"], "at": r["created_at"]} for r in latest},
        "plans": await plans.open_plans(),
        "at_work": list(pm_llm.at_work.values()),
        "swarm_enabled": workers.enabled,
        "auto_merge": await settings.get("auto_merge"),
        "repeats": await repeats.overview(),
        "together": await together.overview(),
    }


@router.get("/changes")
async def wait_for_changes(since: int = -1):
    """Answers as soon as something changed after `since`, or after 15 seconds. Longer would hold up a shutdown."""
    return {"version": await events.wait_for_change(since, 15)}


@router.get("/tasks")
async def get_tasks():
    """Get all tasks for the dashboard."""
    async with get_connection() as conn:
        return [dict(r) for r in await conn.fetch(f"SELECT {TASK_COLUMNS} FROM tasks ORDER BY created_at DESC LIMIT 100")]


@router.get("/tasks/{task_id}")
async def get_task_details(task_id: int):
    """One task with its history, the tasks around it and the model calls it needed."""
    task = await get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task {task_id} not found.")
    async with get_connection() as conn:
        around = "SELECT t.id, t.title, t.status FROM task_dependencies d JOIN tasks t ON t.id = d.{} WHERE d.{} = $1 ORDER BY t.id"
        parents = await conn.fetch(around.format("depends_on_id", "task_id"), task_id)
        children = await conn.fetch(around.format("task_id", "depends_on_id"), task_id)
        calls = await conn.fetch(
            "SELECT role, provider, model, ok, outcome, prompt_tokens, completion_tokens, duration_ms, error, created_at "
            "FROM llm_calls WHERE task_id = $1 ORDER BY id", task_id)
    return {
        "task": task.model_dump(), "events": await events.history(task_id),
        "parents": [dict(r) for r in parents], "children": [dict(r) for r in children], "calls": [dict(r) for r in calls],
    }


@router.post("/tasks")
async def create_new_task(task: TaskCreate):
    """Manually create a new task (e.g., from the dashboard)."""
    _check_repo(task.repo_url)
    try:
        new_task = await add_task(**task.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "success", "task": new_task.model_dump()}


class RepeatCreate(BaseModel):
    project_id: str = Field(min_length=1)
    repo_url: str = Field(min_length=1)
    title: str = Field(min_length=1, max_length=200)
    category: str = "general"
    description: str = Field(default="", max_length=4000)
    acceptance_criteria: str = Field(default="", max_length=2000)
    complexity_score: int = Field(default=2, ge=1, le=5)
    days: Literal[1, 7]
    first_at: AwareDatetime


class Repository(BaseModel):
    repo_url: str


@router.post("/repeats")
async def create_repeat(req: RepeatCreate):
    """A job that comes back every night or every week. Its results always wait for a person."""
    _check_repo(req.repo_url)
    return {"id": await _act_on(repeats.add(**req.model_dump()))}


@router.delete("/repeats/{number}")
async def delete_repeat(number: int):
    await _act_on(repeats.remove(number))
    return {"status": "success"}


@router.post("/together")
async def test_together(req: Repository):
    """Test all pull requests of a repository that wait for a person, as if they were merged. Runs in the background."""
    _check_repo(req.repo_url)
    await _act_on(together.start(req.repo_url))
    return {"status": "success"}


@router.post("/together/merge")
async def merge_together(req: Repository):
    _check_repo(req.repo_url)
    return {"message": await _act_on(together.merge(req.repo_url))}


async def _act_on(action):
    try:
        return await action
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))


# ---- Conversations with the project head ----

async def _plan(action):
    """Run one step of a conversation, and answer with the status code that fits what went wrong."""
    try:
        return await action
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except plans.Conflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/plans")
async def start_plan(req: PlanStart):
    """Begin a conversation. The head answers in the background."""
    _check_repo(req.repo_url)
    return await plans.get(await plans.start(req.project_id, req.repo_url, req.text, await _issue(req.text, req.repo_url)))


async def _issue(text: str, repo_url: Optional[str], first: bool = True) -> Optional[issues.Issue]:
    try:
        return await issues.mentioned(text, repo_url, first)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=f"The issue could not be read. {e}")


@router.get("/issues")
async def get_open_issues(repo_url: str):
    """What a plan can begin with."""
    _check_repo(repo_url)
    try:
        return {"issues": await issues.open_ones(repo_url)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=f"GitHub did not answer. {e}")


@router.get("/plans/{plan_id}")
async def get_plan(plan_id: int):
    return await _plan(plans.get(plan_id))


@router.post("/plans/{plan_id}/messages")
async def say_to_head(plan_id: int, req: PlanMessage):
    plan = await _plan(plans.get(plan_id))
    await _plan(plans.say(plan_id, req.text, await _issue(req.text, plan["repo_url"], first=False)))
    return await _plan(plans.get(plan_id))


@router.post("/plans/{plan_id}/again")
async def ask_head_again(plan_id: int):
    await _plan(plans.ask_again(plan_id))
    return await _plan(plans.get(plan_id))


@router.post("/plans/{plan_id}/stop")
async def stop_head(plan_id: int):
    await plans.stop(plan_id)
    return await _plan(plans.get(plan_id))


@router.put("/plans/{plan_id}/tasks")
async def edit_draft(plan_id: int, req: DraftEdit):
    await _plan(plans.save_tasks(plan_id, [t.model_dump() for t in req.tasks], req.version))
    return await _plan(plans.get(plan_id))


@router.post("/plans/{plan_id}/approve")
async def approve_plan(plan_id: int, req: PlanApproval):
    """Create the tasks. The version makes sure that the person approves the draft they are looking at."""
    return {"tasks": [t.id for t in await _plan(plans.approve(plan_id, req.version, req.start_at))]}


@router.get("/plans/{plan_id}/recording")
async def record_plan(plan_id: int):
    """Everything that happened in a finished plan, without private data, as a file for the public replay page."""
    return await _plan(recording.record(plan_id))


@router.delete("/plans/{plan_id}")
async def delete_plan(plan_id: int):
    await _plan(plans.delete(plan_id))
    return {"status": "success"}


class SwarmToggle(BaseModel):
    enabled: bool


@router.post("/swarm/toggle")
async def toggle_swarm(req: SwarmToggle):
    """Start or stop the swarm. The choice survives a restart."""
    await settings.put("swarm_enabled", req.enabled)
    if req.enabled:
        workers.start_swarm()
    else:
        workers.stop_swarm()
    return {"status": "success", "swarm_enabled": workers.enabled}


@router.get("/swarm/status")
async def get_swarm_status():
    """Get the current state of the Swarm."""
    return {"swarm_enabled": workers.enabled}


@router.post("/swarm/auto_merge")
async def toggle_auto_merge(req: SwarmToggle):
    """Merge what passed the tests and the review, or leave every pull request for a person."""
    await settings.put("auto_merge", req.enabled)
    events.changed()
    return {"status": "success", "auto_merge": req.enabled}


@router.post("/tasks/retry_failed")
async def retry_failed_tasks():
    """Put all stopped swarm tasks back in the queue. Tasks that still wait for another task stay blocked."""
    async with get_connection() as conn:
        ids = [r["id"] for r in await conn.fetch(
            "SELECT id FROM tasks WHERE repo_url IS NOT NULL AND status IN ('failed', 'tests_failed', 'stalled', 'blocked') ORDER BY id")]
    for task_id in ids:
        await retry_task(task_id)
    return {"status": "success", "message": f"Checked {len(ids)} tasks."}


async def _act(action, task_id: int, *args, **kwargs):
    try:
        await action(task_id, *args, **kwargs)
    except (LookupError, TaskLost) as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"status": "success"}


@router.post("/tasks/{task_id}/retry")
async def retry_one_task(task_id: int):
    return await _act(retry_task, task_id)


@router.post("/tasks/{task_id}/now")
async def start_task_now(task_id: int):
    return await _act(start_now, task_id)


@router.post("/tasks/{task_id}/change")
async def change_result(task_id: int, req: PlanMessage):
    """Send a result back to the team with what should be different. It goes on with the same pull request."""
    return await _act(ask_for_change, task_id, [(None, req.text)])


@router.post("/tasks/{task_id}/cancel")
async def cancel_one_task(task_id: int):
    return await _act(cancel_task, task_id)


@router.post("/tasks/{task_id}/done")
async def mark_task_done(task_id: int):
    """Mark a task done and unblock its dependents."""
    return await _act(update_task_status, task_id, TaskStatus.DONE, note="Marked as done by you")


@router.post("/tasks/{task_id}/merge")
async def merge_task(task_id: int):
    """Merge the pull request of a task that waits for a person."""
    task = await get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task {task_id} not found.")
    number = re.search(r"/pull/(\d+)$", task.pr_url or "")
    if task.status != TaskStatus.PENDING or not number or not task.repo_url:
        raise HTTPException(status_code=409, detail="Only a task that waits for you and has a pull request can be merged here.")
    git = GitAgent(task.repo_url, "")
    try:
        pr = await git.get_pr(int(number.group(1)))
        if not pr["merged"]:
            issue = await issues.of_task(task)
            await git.merge_pr(int(number.group(1)), f"Task #{task.id}: {task.title}", pr["sha"], issue[0] if issue else "")
    except Conflict:
        return await _act(make_it_fit, task_id) | {"message": "It conflicts with newer work. The team makes it fit first, and then it is merged or comes back to you."}
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return await _act(update_task_status, task_id, TaskStatus.DONE, note="Merged by you")


@router.post("/sync")
async def sync_now():
    """Look at the open pull requests on GitHub right away."""
    await sync_pull_requests()
    return {"status": "success"}


# ---- Models and projects ----

@router.get("/models")
async def get_models():
    """Which models the router can use, and how they have done so far."""
    await model_router.ready()
    async with get_connection() as conn:
        usage = await conn.fetch("""
            SELECT role, provider, model, COUNT(*) AS calls, COUNT(*) FILTER (WHERE NOT ok) AS errors,
                   SUM(prompt_tokens + completion_tokens) AS tokens, ROUND(AVG(duration_ms) FILTER (WHERE ok)) AS ms
            FROM llm_calls WHERE created_at > NOW() - INTERVAL '7 days' GROUP BY 1, 2, 3 ORDER BY calls DESC LIMIT 100
        """)
    return {"providers": model_router.overview(), "usage": [dict(r) for r in usage]}


@router.get("/team")
async def get_team():
    """Who is on the team, and which models each role would get right now, best first."""
    await model_router.ready()
    roles = []
    for key, role in team.ROLES.items():
        best = model_router.candidates(role=key, light=role.light, tiny=role.light, answer=pm_llm.answer_room(key))[:3]
        roles.append({"key": key, "title": role.title, "job": role.job, "small_models": role.light, "next": [m.id for m in best]})
    return {"roles": roles}


@router.post("/models/refresh")
async def refresh_models():
    await model_router.ready(force=True)
    return {"providers": model_router.overview()}


# ---- Computers whose coding tools work for the team ----

class RunnerCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


@router.get("/runners")
async def get_runners():
    return {"runners": await agents.overview(), "easy": await settings.get("agents_easy")}


@router.post("/runners")
async def connect_runner(req: RunnerCreate):
    """The key is part of this answer only. Afterwards the server knows just its hash."""
    try:
        return {"key": await agents.add_runner(req.name)}
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.delete("/runners/{runner_id}")
async def disconnect_runner(runner_id: int):
    try:
        await agents.remove_runner(runner_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"status": "success"}


@router.post("/runners/easy")
async def toggle_easy_tasks(req: SwarmToggle):
    """Give easy tasks to the coding tools as well, or keep their quota for the hard ones."""
    await settings.put("agents_easy", req.enabled)
    events.changed()
    return {"status": "success", "easy": req.enabled}


@router.get("/scoreboard")
def get_scoreboard():
    """How the coding tools and models did on the same tasks. Saved results only: nothing is measured here."""
    return scoreboard.overview()


@router.get("/results")
async def get_results():
    """How the team's own work ended, by kind and by size."""
    return await results.overview()


class ProjectContextUpdate(BaseModel):
    architecture: Optional[str] = None
    progress_log: Optional[str] = None
    handoff_notes: Optional[str] = None


@router.get("/projects/{project_id}/context")
async def get_project_context(project_id: str):
    context = await context_manager.get_context(project_id)
    return context.model_dump() if context else {"project_id": project_id, "architecture": "", "progress_log": "", "handoff_notes": ""}


@router.put("/projects/{project_id}/context")
async def put_project_context(project_id: str, update: ProjectContextUpdate):
    return (await context_manager.upsert_context(project_id, **update.model_dump())).model_dump()

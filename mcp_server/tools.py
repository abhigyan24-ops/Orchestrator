import json
from typing import Annotated

from mcp_server.server import mcp
from core import task_manager
from core import context_manager
from core import events
from core import planner
from core.team import CATEGORIES

# What a model reads about the values that several tools share.
Project = Annotated[str, "Name of the project, for example shop"]
TaskId = Annotated[int, "Number of the task"]
Repository = Annotated[str, "Address of the repository, such as https://github.com/you/shop. Only with it can the team work on the task by itself"]


async def _handoff(task) -> dict:
    """The task, and what the tasks before it left behind. Saves the next tool from asking around."""
    before = [await task_manager.get_task(i) for i in task.dependencies]
    return task.model_dump() | {"finished_before_this": [
        {"id": t.id, "title": t.title, "pr_url": t.pr_url, "result": (t.result_summary or "")[:1500]} for t in before if t
    ]}


@mcp.tool()
async def get_task_details(task_id: TaskId) -> str:
    """
    One task in full: description, acceptance criteria, results of the tasks it depended on, and its history.
    """
    task = await task_manager.get_task(task_id)
    if not task:
        return json.dumps({"error": f"Task {task_id} not found."})
    history = [{"at": e["created_at"], "what": e["message"]} for e in await events.history(task_id)]
    return json.dumps(await _handoff(task) | {"history": history[-40:]}, default=str)


@mcp.tool()
async def report_status(task_id: TaskId, message: Annotated[str, "One sentence, for example: The tests pass, I write the README now"]) -> str:
    """
    Say what you are doing on a task you hold. Call this every few minutes during long work:
    a task without a sign of life for 25 minutes is marked as stalled.
    """
    if not await task_manager.touch_task(task_id):
        return json.dumps({"error": f"Task {task_id} is not in progress."})
    await events.record(task_id, "note", message)
    return json.dumps({"status": "ok"})


@mcp.tool()
async def get_next_task(
    project_id: Project,
    tool_name: Annotated[str, "Your own name, for example claude-code or cursor"],
    available_models: Annotated[list[str], "Names of the models you can still use, the one that will do the work first"] = None
) -> str:
    """
    Fetch the next available task for this project that matches your tool's model capabilities.
    Provide available_models (list of strings) to ensure you only get tasks you have quota to handle.
    Returns a JSON string of the task details, or a message indicating no tasks are ready.
    """
    task = await task_manager.get_next_task(project_id, tool_name, available_models)
    if not task:
        return json.dumps({"message": f"No ready tasks found for {tool_name} on project {project_id} matching capability."})
    return json.dumps(await _handoff(task), default=str)


@mcp.tool()
async def report_task_progress(
    task_id: TaskId,
    success: Annotated[bool, "True only when the work is finished and its tests pass"],
    summary: Annotated[str, "What you changed, or why it did not work"],
    quota_exceeded: Annotated[bool, "True when your model has no quota left. The task then waits for another one"] = False,
    raw_response: Annotated[str, "The error message of the provider, word for word"] = "",
    model_exhausted: Annotated[str, "Name of the model without quota"] = "",
    partial_summary: Annotated[str, "What is done and what is missing, for whoever goes on"] = "",
    working_branch: Annotated[str, "Branch with the unfinished work"] = "",
    reset_hint_hours: Annotated[float, "Hours until the quota is back, as far as you know"] = 24.0
) -> str:
    """
    Report the completion, failure, or quota exhaustion for a specific task.
    If success=True, dependent tasks will be unblocked.
    If quota_exceeded=True, provide model_exhausted, partial_summary, and working_branch to allow seamless handoff to the next available model/agent.
    """
    result_msg = await task_manager.report_progress(
        task_id, success, summary, quota_exceeded, raw_response, 
        model_exhausted, partial_summary, working_branch, reset_hint_hours
    )
    return result_msg


@mcp.tool()
async def create_task(
    project_id: Project,
    title: Annotated[str, "A few words that say what will be different"],
    category: Annotated[str, f"Who should do it: {', '.join(CATEGORIES)}"],
    description: Annotated[str, "Everything that somebody needs to know who has not read this conversation"] = "",
    depends_on: Annotated[int | list[int], "Numbers of the tasks that have to be finished before"] = None,
    repo_url: Repository = None,
    branch: Annotated[str, "Branch for the change. Without it, the team chooses a name"] = None,
    target_folder: Annotated[str, "Folder inside the repository, when the work belongs into one"] = None,
    base_branch: Annotated[str, "Branch that the work starts from and goes back to"] = "main",
    acceptance_criteria: Annotated[str, "How to tell that it is done, as things that can be checked"] = None,
    complexity_score: Annotated[int, "From 1 (simple) to 5 (hard)"] = 2
) -> str:
    """
    Add a new task to the orchestrator queue.
    depends_on takes one task id or a list. The task stays BLOCKED until all of them are done.
    complexity_score goes from 1 (simple) to 5 (hard) and decides how strong a model has to be.
    """
    task = await task_manager.add_task(
        project_id, title, category, description=description, depends_on=depends_on, repo_url=repo_url,
        branch=branch, target_folder=target_folder, base_branch=base_branch,
        acceptance_criteria=acceptance_criteria, complexity_score=min(5, max(1, complexity_score))
    )
    return task.model_dump_json()


@mcp.tool()
async def get_project_context(project_id: Project) -> str:
    """
    Retrieve the shared project context, including architecture, progress logs, and handoff notes.
    """
    ctx = await context_manager.get_context(project_id)
    if not ctx:
        return json.dumps({"message": "No context found for this project."})
    return ctx.model_dump_json()


@mcp.tool()
async def update_project_context(
    project_id: Project,
    architecture: Annotated[str, "How the project is built. Replaces the old text"] = None,
    progress_log: Annotated[str, "What was done so far. Replaces the old text"] = None,
    handoff_notes: Annotated[str, "What the next one should know. Replaces the old text"] = None
) -> str:
    """
    Update specific fields in the shared project context. Only fields provided will be updated.
    """
    ctx = await context_manager.upsert_context(project_id, architecture, progress_log, handoff_notes)
    return ctx.model_dump_json()


@mcp.tool()
async def retry_waiting_tasks(project_id: Project) -> str:
    """
    Checks all 'waiting_quota' tasks for a project and re-promotes them to 'ready'
    if quota or fallback tools have become available.
    """
    promoted = await task_manager.retry_waiting_tasks(project_id)
    return json.dumps({"promoted_count": promoted, "message": f"Promoted {promoted} task(s) back to ready."})


@mcp.tool()
async def list_tasks(
    project_id: Annotated[str, "Only tasks of this project. Without it: of all projects"] = "",
    status: Annotated[str, "Only tasks with this status, for example ready, in_progress, blocked, pending (waits for a person), done or failed"] = "",
    limit: Annotated[int, "At most so many. When there are more, the oldest ones are left out"] = 50
) -> str:
    """
    List tasks in the orchestrator board, optionally filtered by project_id and/or status.
    Returns a JSON list of tasks.
    """
    tasks = await task_manager.list_tasks(project_id=project_id or None, status=status or None, limit=limit)
    return json.dumps([t.model_dump() for t in tasks], default=str)


@mcp.tool()
async def plan_feature(
    project_id: Project,
    feature_description: Annotated[str, "What should be built and why, in your own words"],
    repo_url: Repository = None
) -> str:
    """
    Use the AI Project Manager to decompose a vague feature request into a dependency-ordered task graph.
    The tasks are automatically added to the queue and returned as JSON.
    Give repo_url if the autonomous Swarm should be able to work on them.
    """
    try:
        tasks = await planner.plan_feature(project_id, feature_description, repo_url)
    except Exception as e:
        return json.dumps({"error": f"Failed to generate task plan: {e}"})
    return json.dumps({"tasks_created": len(tasks), "tasks": [t.model_dump() for t in tasks]}, default=str)


@mcp.tool()
async def escalate_to_pm(
    task_id: TaskId,
    current_state: Annotated[str, "What you have done and tried so far"],
    blocker_description: Annotated[str, "What exactly does not work, with the error message"]
) -> str:
    """
    Escalate a blocked or confusing task to the AI Project Manager for a strategy pivot.
    Do this BEFORE asking the human user for help. The PM will provide a concrete unblocking strategy.
    """
    from core import pm_llm
    task = await task_manager.get_task(task_id)
    if not task:
        return json.dumps({"error": f"Task {task_id} not found."})
        
    ctx = await context_manager.get_context(task.project_id)
    ctx_str = ctx.model_dump_json() if ctx else ""
    
    strategy = await pm_llm.resolve_escalation(
        task_id=task.id, 
        task_brief=task.brief or task.title, 
        current_state=current_state, 
        blocker_description=blocker_description, 
        project_context=ctx_str
    )
    
    return json.dumps({
        "status": "escalation_resolved",
        "strategy_pivot": strategy
    })


@mcp.tool()
async def request_change(task_id: TaskId, what: Annotated[str, "What should be different, in plain words"]) -> str:
    """
    Send a result back to the team and say what should be different. Works while a task waits for a person, and after it failed.
    The team goes on with the same pull request.
    """
    try:
        await task_manager.ask_for_change(task_id, [(None, what)])
    except (LookupError, ValueError) as e:
        return json.dumps({"error": str(e)})
    return json.dumps({"status": "ok"})

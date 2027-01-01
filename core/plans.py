"""Conversations with the project head. They end with a draft that a person approves, and only then are tasks created.

Everything lives in PostgreSQL. While the head thinks, the plan holds a random token (`turn`). Only an answer with that
token is saved, so a stopped, repeated or restarted turn can never overwrite a newer one.
"""
import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from asyncpg import Connection

from core import context_manager, events, planner, pm_llm
from core.issues import Issue
from core.models import Task
from db.connection import after_commit, transaction

MAX_MESSAGE = 4000
COLUMNS = "id, project_id, repo_url, issue, outline, outline_at, tasks, version, turn, error, approved_at, updated_at"
OUTLINE_CHARS = 6000             # with this the first turn still fits into Groq's 8,000 tokens per request
OUTLINE_AGE = timedelta(hours=1)
BLIND = ("I could not read the repository, so the project head plans without seeing it. "
         "Check the address, and the GitHub token on the Keys page.")

_jobs: dict[int, asyncio.Task] = {}


class Conflict(Exception):
    """The plan is not in a state that allows this right now."""


def _clean(text: str) -> str:
    return text.replace("\x00", "").strip()   # PostgreSQL text cannot hold the null character


def _plan(row) -> dict:
    return dict(row) | {"tasks": json.loads(row["tasks"])}


async def _say(c: Connection, plan_id: int, author: str, text: str, asks: bool = False) -> None:
    await c.execute("INSERT INTO plan_messages (plan_id, author, text, asks) VALUES ($1, $2, $3, $4)", plan_id, author, _clean(text), asks)


async def _load(plan_id: int, conn: Optional[Connection] = None) -> tuple[dict, list[dict]]:
    async with transaction(conn) as c:
        row = await c.fetchrow(f"SELECT {COLUMNS} FROM plans WHERE id = $1", plan_id)
        if not row:
            raise LookupError(f"Plan {plan_id} not found.")
        messages = await c.fetch("SELECT id, author, text, asks, created_at FROM plan_messages WHERE plan_id = $1 ORDER BY id", plan_id)
    return _plan(row), [dict(m) for m in messages]


async def _lock(c: Connection, plan_id: int, version: Optional[int] = None) -> dict:
    """The plan, locked for a change by a person."""
    row = await c.fetchrow(f"SELECT {COLUMNS} FROM plans WHERE id = $1 FOR UPDATE", plan_id)
    if not row:
        raise LookupError(f"Plan {plan_id} not found.")
    if row["approved_at"]:
        raise Conflict("This plan is already approved. Its tasks are on the board.")
    if row["turn"]:
        raise Conflict("The project head is still thinking. Wait for the answer, or stop it first.")
    if version is not None and version != row["version"]:
        raise Conflict("The draft changed in the meantime. Look at it again first.")
    return _plan(row)


# ---- Reading ----

async def get(plan_id: int) -> dict:
    plan, messages = await _load(plan_id)
    return {k: plan[k] for k in ("id", "project_id", "repo_url", "issue", "tasks", "version", "error", "approved_at", "updated_at")} | {
        "thinking": bool(plan["turn"]), "messages": messages}


async def open_plans() -> list[dict]:
    """What the board shows: conversations that are not approved yet."""
    async with transaction() as c:
        rows = await c.fetch("""
            SELECT p.id, p.project_id, p.turn IS NOT NULL AS thinking, p.error IS NOT NULL AS stuck, p.updated_at,
                   jsonb_array_length(p.tasks) AS tasks,
                   (SELECT left(text, 200) FROM plan_messages m WHERE m.plan_id = p.id ORDER BY m.id LIMIT 1) AS request
            FROM plans p WHERE p.approved_at IS NULL ORDER BY p.updated_at DESC LIMIT 50
        """)
    return [dict(r) for r in rows]


# ---- What a person does ----

async def start(project_id: str, repo_url: Optional[str], text: str, issue: Optional[Issue] = None) -> int:
    async with transaction() as c:
        plan_id = await c.fetchval("INSERT INTO plans (project_id, repo_url) VALUES ($1, $2) RETURNING id", project_id, repo_url or None)
        await _ask(c, plan_id, text, issue)
    return plan_id


async def say(plan_id: int, text: str, issue: Optional[Issue] = None) -> None:
    async with transaction() as c:
        await _lock(c, plan_id)
        await _ask(c, plan_id, text, issue)


async def _ask(c: Connection, plan_id: int, text: str, issue: Optional[Issue]) -> None:
    """A message to the head. An issue that it names becomes part of it, so everybody sees what the head reads."""
    if issue:
        text = f"{text}\n\n{issue.text}"
        await c.execute("UPDATE plans SET issue = COALESCE(issue, $2), issue_by = COALESCE(issue_by, $3) WHERE id = $1", plan_id, issue.number, issue.stranger or None)
    await _say(c, plan_id, "you", text)
    await _think(c, plan_id)


async def ask_again(plan_id: int) -> None:
    """Repeat the last turn after an error."""
    async with transaction() as c:
        if not (await _lock(c, plan_id))["error"]:
            raise Conflict("The project head has already answered.")
        await _think(c, plan_id)


async def stop(plan_id: int) -> None:
    """Do not wait for the head any longer. The message stays, so it can be sent again."""
    async with transaction() as c:
        await c.execute("UPDATE plans SET turn = NULL, error = 'You stopped the project head.', updated_at = NOW() WHERE id = $1 AND turn IS NOT NULL", plan_id)
        after_commit(events.changed)
    if job := _jobs.pop(plan_id, None):
        job.cancel()


async def save_tasks(plan_id: int, tasks: list[dict], version: int) -> None:
    async with transaction() as c:
        plan = await _lock(c, plan_id, version)
        await _store_tasks(c, plan_id, planner.edit(plan["tasks"], tasks))


MAX_WAIT = timedelta(days=2)     # the server stays awake for waiting tasks, and a free one has a limited number of hours a month


async def approve(plan_id: int, version: int, start_at: Optional[datetime] = None) -> list[Task]:
    """Turn the draft into tasks. Everything is created, or nothing. With a time the team does not begin before it."""
    if start_at and start_at > datetime.now(timezone.utc) + MAX_WAIT:
        raise ValueError("The team can start at most two days later.")
    async with transaction() as c:
        plan = await _lock(c, plan_id, version)
        if not plan["tasks"]:
            raise Conflict("The draft has no tasks yet.")
        _, messages = await _load(plan_id, c)
        created = await planner.create_tasks(plan["project_id"], plan["repo_url"], full_request(messages), plan["tasks"], c)
        await c.execute("UPDATE tasks SET plan_id = $1, start_at = $3 WHERE id = ANY($2::int[])", plan_id, [t.id for t in created], start_at)
        await c.execute("UPDATE plans SET approved_at = NOW(), error = NULL, updated_at = NOW() WHERE id = $1", plan_id)
        after_commit(events.changed)
    return created


async def delete(plan_id: int) -> None:
    async with transaction() as c:
        if not await c.fetchval("DELETE FROM plans WHERE id = $1 RETURNING id", plan_id):
            raise LookupError(f"Plan {plan_id} not found.")
        after_commit(events.changed)
    if job := _jobs.pop(plan_id, None):
        job.cancel()


# ---- What the head reads ----

def full_request(messages: list[dict], limit: int = 6000) -> str:
    """Everything the person asked for. It travels with each task, because a plan can forget a condition.

    The first message always stays. When there are too many answers, the oldest of them drop out.
    """
    first, parts, question = "", [], ""
    for m in messages:
        if m["author"] == "head":
            question = m["text"] if m["asks"] else ""
        elif m["author"] == "you":
            if not first:
                first = m["text"]
            else:
                parts.append((f"Question: {question[:300]}\nAnswer: " if question else "Later: ") + m["text"])
            question = ""
    left = limit - len(first)
    kept = []
    for part in reversed(parts):
        if len(part) + 2 > left:
            break
        left -= len(part) + 2
        kept.insert(0, part)
    return "\n\n".join([first, *kept])


def history(messages: list[dict], limit: int = 4000) -> str:
    """A compact record for the head: the first request, then as much of the newest exchange as fits.

    What the head said is cut short. The draft already contains what came out of it.
    """
    talk = [m for m in messages if m["author"] != "note"]
    lines, left = [], limit
    for m in reversed(talk[1:]):
        line = f"{'User' if m['author'] == 'you' else 'You'}: {m['text'] if m['author'] == 'you' else m['text'][:400]}"
        if lines and len(line) > left:
            lines.append(f"({len(talk) - 1 - len(lines)} older messages are left out)")
            break
        left -= len(line)
        lines.append(line)
    return "\n\n".join([f"User: {talk[0]['text']}", *reversed(lines)])


async def _known(project_id: str) -> str:
    """The project notes, cut to what helps with planning."""
    ctx = await context_manager.get_context(project_id)
    if not ctx:
        return ""
    parts = [("Architecture", (ctx.architecture or "")[:1500]), ("Notes", (ctx.handoff_notes or "")[:500]),
             ("Finished lately", "\n".join((ctx.progress_log or "").splitlines()[-10:])[:1000])]
    return "\n".join(f"{name}: {text}" for name, text in parts if text)


# ---- One turn of the head ----

async def _think(c: Connection, plan_id: int) -> None:
    """Start a turn as soon as the open transaction is saved."""
    token = uuid.uuid4().hex
    await c.execute("UPDATE plans SET turn = $2, error = NULL, updated_at = NOW() WHERE id = $1", plan_id, token)

    def begin():
        job = asyncio.create_task(_turn(plan_id, token))
        _jobs[plan_id] = job   # asyncio only keeps weak references to tasks
        job.add_done_callback(lambda done: _jobs.pop(plan_id) if _jobs.get(plan_id) is done else None)
        events.changed()
    after_commit(begin)


async def _turn(plan_id: int, token: str) -> None:
    try:
        plan, messages = await _load(plan_id)
        outline = await _fresh_outline(plan, messages, token)
        known, failed = await _known(plan["project_id"]), ()
        for attempt in range(2):
            reply = await pm_llm.talk_to_head(plan["project_id"], known, outline, history(messages), plan["tasks"],
                                              questions=sum(m["asks"] for m in messages), last=failed)
            try:
                text, asks, tasks, note = planner.read_answer(plan["tasks"], pm_llm.parse_json_reply(reply.text))
                break
            except ValueError:
                if attempt:
                    raise ValueError("The project head gave an answer that cannot be used, twice.")
                failed = (reply.model.id,)
        async with transaction() as c:
            if await c.fetchval("SELECT 1 FROM plans WHERE id = $1 AND turn = $2 FOR UPDATE", plan_id, token):
                if text:
                    await _say(c, plan_id, "head", text, asks)
                if note:
                    await _say(c, plan_id, "note", note)
                await _store_tasks(c, plan_id, tasks)
    except Exception as e:
        print(f"Plan {plan_id}: {e!r}")
        await _fail(plan_id, token, _explain(e))


def _explain(e: Exception) -> str:
    if isinstance(e, pm_llm.NoModelAvailable) and e.temporary:
        return f"All free models are busy or resting right now. Your message is saved, so ask again in a few minutes. {str(e)[:400]}"
    return str(e)[:600] or type(e).__name__


async def _fail(plan_id: int, token: str, reason: str) -> None:
    try:
        async with transaction() as c:
            await c.execute("UPDATE plans SET turn = NULL, error = $3, updated_at = NOW() WHERE id = $1 AND turn = $2", plan_id, token, _clean(reason))
            after_commit(events.changed)
    except Exception as e:   # without a database the turn stays open. A restart repeats it, and a person can stop it
        print(f"Plan {plan_id}: could not save the error: {e!r}")


async def _store_tasks(c: Connection, plan_id: int, tasks: list[dict]) -> None:
    """Save the draft and end the turn, if one is open."""
    await c.execute(
        "UPDATE plans SET tasks = $2::jsonb, version = version + 1, turn = NULL, error = NULL, updated_at = NOW() WHERE id = $1",
        plan_id, json.dumps(tasks))
    after_commit(events.changed)


async def _fresh_outline(plan: dict, messages: list[dict], token: str) -> str:
    """The outline is kept with the plan, so the repository is not cloned again for every message."""
    if not plan["repo_url"]:
        return ""
    if plan["outline"] and datetime.now(timezone.utc) - plan["outline_at"] < OUTLINE_AGE:
        return plan["outline"]
    outline = _clean(await planner._outline(plan["repo_url"], full_request(messages), OUTLINE_CHARS))
    async with transaction() as c:
        if not await c.fetchval("SELECT 1 FROM plans WHERE id = $1 AND turn = $2 FOR UPDATE", plan["id"], token):
            return outline
        if outline:
            await c.execute("UPDATE plans SET outline = $2, outline_at = NOW() WHERE id = $1", plan["id"], outline)
        elif not any(m["text"] == BLIND for m in messages):
            await _say(c, plan["id"], "note", BLIND)
            after_commit(events.changed)
    return outline or plan["outline"]


# ---- Start and end of the server ----

async def resume() -> None:
    """Repeat the turns that a restart interrupted. They get a new token, so a server that is still closing down cannot answer as well."""
    async with transaction() as c:
        for row in await c.fetch("SELECT id FROM plans WHERE turn IS NOT NULL AND approved_at IS NULL ORDER BY id FOR UPDATE"):
            await _think(c, row["id"])


async def shutdown() -> None:
    """The open turns keep their token in the database, and resume() finds them."""
    jobs = list(_jobs.values())
    for job in jobs:
        job.cancel()
    await asyncio.gather(*jobs, return_exceptions=True)

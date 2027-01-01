"""Coding tools on somebody's own computer, such as OpenCode, that write code for the team.

A small program on that computer (runner/run.py) asks for jobs. It gets a task and a copy of the repository, lets a tool
work on it, and sends back the changed files. Those files are treated like the answer of any other model: same rules,
same tests, same review. The GitHub token never leaves the server.

Jobs live in memory, because the run they belong to does, too. After a restart the task itself goes back to the queue.
"""
import asyncio
import hashlib
import io
import os
import secrets
import subprocess
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

from core import events, settings
from core.edits import Change, safe_path
from core.isolation import GIT_ENV, visible_env
from db.connection import transaction

TAKE_SECONDS = 25                # a runner that is online asks all the time, so a free one answers at once
SILENT_SECONDS = 60              # without a sign of life for so long, the computer counts as gone
JOB_SECONDS = 12 * 60            # the runner stops its tool a little earlier
POLL_SECONDS = 20
MAX_TURNS = 2                    # per task. After that the free models try, which see the problem with fresh eyes
MAX_COPY_BYTES = 20_000_000
REST_SECONDS = {"quota": 3600, "login": 3600, "failed": 300, "timeout": 900}

RULES = """You are a careful software developer. You work alone in a copy of a repository, and nobody can answer questions.
- Do only what the task asks. Keep the project's language, structure, style and existing behaviour.
- Add or update tests that check the new behaviour. Python: tests/test_*.py for pytest. JavaScript: *.test.js that `node --test` can run.
- Never weaken or remove an existing test. Run the tests before you finish.
- Do not commit, push, or change anything under .git. Leave no temporary files behind.
- Finish with two or three sentences about what you changed."""


class AgentProblem(Exception):
    """The tool delivered nothing. Another writer takes over, and the task loses no attempt."""


@dataclass
class Runner:
    id: int
    name: str
    tools: dict[str, str] = field(default_factory=dict)          # tool -> the model it uses
    seen: float = 0.0
    resting: dict[str, tuple[float, str]] = field(default_factory=dict)   # tool -> (until, reason)

    def usable(self) -> list[str]:
        now = time.monotonic()
        return [t for t in self.tools if self.resting.get(t, (0, ""))[0] <= now]

    @property
    def online(self) -> bool:
        return time.monotonic() - self.seen < SILENT_SECONDS


@dataclass
class Answer:
    runner: str
    tool: str
    model: str
    files: dict[str, Optional[str]]
    summary: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def changes(self) -> list[Change]:
        return [Change(safe_path(p), content=text, delete=text is None) for p, text in self.files.items()]


@dataclass
class Job:
    task_id: int
    title: str
    prompt: str
    folder: str
    tried: tuple[str, ...]
    result: asyncio.Future
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    runner: Optional[Runner] = None
    tool: str = ""
    beat: float = 0.0
    taken: asyncio.Event = field(default_factory=asyncio.Event)


_runners: Optional[dict[str, Runner]] = None      # hash of the key -> runner
_jobs: dict[str, Job] = {}
_news: set[asyncio.Event] = set()


# ---- Runners and their keys ----

def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()   # the keys are long and random, so a slow hash adds nothing


async def _known() -> dict[str, Runner]:
    """Kept in memory, so that a runner which asks every few seconds does not keep the database awake."""
    global _runners
    if _runners is None:
        async with transaction() as c:
            rows = await c.fetch("SELECT id, name, key_hash FROM runners")
        if _runners is None:
            _runners = {r["key_hash"]: Runner(r["id"], r["name"]) for r in rows}
    return _runners


async def add_runner(name: str) -> str:
    """Returns the key. It is shown once and cannot be read again."""
    known, key = await _known(), "run_" + secrets.token_urlsafe(32)
    async with transaction() as c:
        runner_id = await c.fetchval(
            "INSERT INTO runners (name, key_hash) VALUES ($1, $2) ON CONFLICT (name) DO NOTHING RETURNING id", name, _hash(key))
    if runner_id is None:
        raise ValueError("There is already a computer with this name.")
    known[_hash(key)] = Runner(runner_id, name)
    events.changed()
    return key


async def remove_runner(runner_id: int) -> None:
    known = await _known()
    async with transaction() as c:
        if not await c.fetchval("DELETE FROM runners WHERE id = $1 RETURNING id", runner_id):
            raise LookupError("This computer is not connected any more.")
    for key, runner in list(known.items()):
        if runner.id == runner_id:
            del known[key]
            runner.seen = 0.0
            for job in list(_jobs.values()):
                if job.runner is runner:
                    _fail(job, "The computer was disconnected.")
    events.changed()


async def runner_for(key: str) -> Optional[Runner]:
    return (await _known()).get(_hash(key))


async def overview() -> list[dict]:
    now = time.monotonic()
    busy = {job.runner.id: job for job in _jobs.values() if job.runner}
    return [{
        "id": r.id, "name": r.name, "online": r.online,
        "tools": [{"name": t, "model": m, "rests_for": max(0, round(r.resting.get(t, (0, ""))[0] - now)),
                   "reason": r.resting.get(t, (0, ""))[1] if r.resting.get(t, (0, ""))[0] > now else ""} for t, m in r.tools.items()],
        "task_id": busy[r.id].task_id if r.id in busy else None, "tool": busy[r.id].tool if r.id in busy else None,
    } for r in sorted((await _known()).values(), key=lambda r: r.name.lower())]


# ---- For the swarm ----

async def can_help(complexity: int, attempt: int = 1) -> bool:
    """Is a tool there, and is this worth its quota? Easy work goes to small free models unless they failed."""
    if not any(r.online and r.usable() for r in (await _known()).values()):
        return False
    return complexity >= 3 or attempt > 1 or await settings.get("agents_easy")


def _copy_of(folder: str) -> bytes:
    """The files as they are now, without the history. Links are left out: they could lead to files of the server."""
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=folder, env=visible_env(GIT_ENV), capture_output=True, check=True).stdout
    root, total, buffer = os.path.realpath(folder), 0, io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(set(listed.decode("utf-8", "surrogateescape").split("\0")) - {""}):
            path = os.path.join(root, name)
            if not os.path.isfile(path) or os.path.realpath(path) != os.path.normpath(path):
                continue
            total += os.path.getsize(path)
            if total > MAX_COPY_BYTES:
                raise AgentProblem("The repository is too large to send to another computer.")
            with open(path, "rb") as f:
                z.writestr(zipfile.ZipInfo(name), f.read(), zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def _fail(job: Job, reason: str) -> None:
    if not job.result.done():
        job.result.set_exception(AgentProblem(reason))


async def write(task_id: int, title: str, prompt: str, folder: str, tried: tuple[str, ...] = (),
                on_taken: Callable[[Runner, str], Awaitable[None]] = None) -> Answer:
    """Offer the job to the connected computers and wait for the files. AgentProblem when nothing comes of it."""
    job = Job(task_id, title, f"{RULES}\n\n{prompt}", folder, tried, asyncio.get_running_loop().create_future())
    _jobs[job.id] = job
    for waiting in list(_news):
        waiting.set()
    try:
        try:
            await asyncio.wait_for(job.taken.wait(), TAKE_SECONDS)
        except asyncio.TimeoutError:
            if not job.runner:
                raise AgentProblem("No connected computer was free.")
        events.changed()
        if on_taken:
            await on_taken(job.runner, job.tool)
        started = time.monotonic()
        while not job.result.done():
            await asyncio.wait({job.result}, timeout=min(5.0, SILENT_SECONDS / 4))
            now = time.monotonic()
            if job.result.done():
                break
            if now - job.beat > SILENT_SECONDS:
                raise AgentProblem(f"{job.runner.name} does not answer any more.")
            if now - started > JOB_SECONDS:
                raise AgentProblem(f"{job.tool} took too long.")
        return job.result.result()
    finally:
        # The runner notices at its next sign of life, and stops the tool.
        _jobs.pop(job.id, None)
        if job.result.done() and not job.result.cancelled():
            job.result.exception()
        events.changed()


# ---- For the runner ----

async def next_job(runner: Runner, tools: dict[str, str]) -> Optional[Job]:
    """The oldest open job this computer can do. Waits a while when there is none."""
    was = (runner.online, runner.tools)
    runner.tools, runner.seen = tools, time.monotonic()
    if was != (True, tools):
        events.changed()
    news, until = asyncio.Event(), time.monotonic() + POLL_SECONDS
    _news.add(news)
    try:
        while True:
            news.clear()
            for job in _jobs.values():
                usable = sorted(runner.usable(), key=lambda t: t in job.tried)   # another tool than the last time, if there is one
                if job.runner is None and not job.result.done() and usable:
                    job.runner, job.tool, job.beat = runner, usable[0], time.monotonic()
                    job.taken.set()
                    return job
            try:
                await asyncio.wait_for(news.wait(), until - time.monotonic())
            except asyncio.TimeoutError:
                return None
    finally:
        _news.discard(news)
        runner.seen = time.monotonic()


def job_of(runner: Runner, job_id: str) -> Job:
    job = _jobs.get(job_id)
    if job is None or job.runner is not runner:
        raise LookupError("This job is over.")
    return job


async def copy_for(runner: Runner, job_id: str) -> bytes:
    job = job_of(runner, job_id)
    try:
        return await asyncio.to_thread(_copy_of, job.folder)
    except AgentProblem as e:
        _fail(job, str(e))
        raise LookupError(str(e))


def alive(runner: Runner, job_id: str) -> None:
    runner.seen = time.monotonic()
    job_of(runner, job_id).beat = time.monotonic()


def finish(runner: Runner, job_id: str, files: dict[str, Optional[str]], problem: str = "", **more) -> None:
    job = job_of(runner, job_id)
    runner.seen = time.monotonic()
    if not files and not problem:
        problem, more["summary"] = "failed", f"It changed nothing. {more.get('summary', '')}"
    if problem:
        reason = {"quota": "It has no quota left", "login": "It is not signed in", "timeout": "It took too long"}.get(problem, "The last job failed")
        runner.resting[job.tool] = (time.monotonic() + REST_SECONDS.get(problem, 300), reason)
        _fail(job, f"{job.tool}: {reason.lower()}. {more.get('summary', '')}".strip())
    elif not job.result.done():
        runner.resting.pop(job.tool, None)
        job.result.set_result(Answer(runner.name, job.tool, more.pop("model", "") or runner.tools.get(job.tool, job.tool), files, **more))

"""One swarm run: understand the repository, write the change, test it, have it reviewed, merge it.

The models only ever propose text. This file decides what happens with it, and every rule that protects the
repository is enforced here or in edits.py, not in a prompt.
"""
import asyncio
import os
import re
import shutil
import stat
import tempfile
import time
from typing import Optional

from core import agents, context_manager, events, pm_llm, settings, team
from core.edits import EditError, apply_changes, make_diff, parse_changes, read_text
from core.git_agent import GitAgent, NothingChanged, slugify
from core.models import Task, TaskStatus
from core.pm_llm import NoModelAvailable, Reply, call_llm, current_task, parse_json_reply
from core.qa_runner import check_default_branch, is_test_file, verify_and_run_task_tests
from core.repo_map import RepoMap
from core.router import Model, router
from core.sentinel import review_change, send_sentinel_alert
from core.task_manager import TaskLost, get_task, keep_claim, update_task_status

HEARTBEAT_SECONDS = 60
MAX_ATTEMPTS = int(os.environ.get("SWARM_MAX_ATTEMPTS", "4"))
TASK_MINUTES = int(os.environ.get("SWARM_TASK_TIMEOUT_MINUTES", "45"))
CONTEXT_CHARS = int(os.environ.get("SWARM_CONTEXT_CHARS", "90000"))

WORKER_PROMPT = """You are a careful software developer. You change an existing repository to complete one task.

How to answer:
- First one or two sentences about your approach. Then the changes, each in its own code block that names the file.
- To change part of a file, copy the current lines exactly and give the new ones:
```python path/to/file.py
<<<<<<< SEARCH
current lines
=======
new lines
>>>>>>> REPLACE
```
- To create a file, or when most of a small file changes, write the complete file in the block:
```python path/to/new_file.py
complete file
```
- To delete a file: ```delete path/to/file.py``` with an empty block.

Rules:
- Do only what the task asks. Keep the project's language, structure, style and existing behaviour.
- Use only packages the project already has, unless the task needs a new one. Then add it to requirements.txt or package.json.
- Add or update tests that check the new behaviour with real assertions. Python: tests/test_*.py for pytest. JavaScript: *.test.js that `node --test` can run, unless the project has its own test script.
- Never weaken or remove an existing test to make it pass.
- No placeholders, no TODO, no shell commands."""

EXPLORE_PROMPT = """You prepare a code change. You see the task and an outline of the repository.
Name the files you need to read to do the task well: the ones to change, the ones they use, and one existing test as an example.
Answer with JSON only: {"files": ["path", ...], "plan": "two or three sentences"}. At most 8 files, only paths from the outline."""


DOCUMENTS = (".md", ".mdx", ".rst", ".txt", ".adoc", "license")

ANALYST_PROMPT = """You are the bug analyst. A colleague's change failed its tests or was rejected in review. Find the cause.
Answer in at most 150 words: the cause, the file and the lines, and what exactly has to change. Say so if the test is wrong rather than
the code. Do not write the complete code."""

SENSITIVE = re.compile(r"password|passwd|secret|token|session|cookie|auth|login|crypt|payment|\b(select|insert|update|delete)\b.+\b(from|into|set|where)\b", re.I)


def _remove_workspace(path: str):
    def make_writable_and_retry(func, p, _):
        # Git marks its object files read-only, and Windows refuses to delete those.
        os.chmod(p, stat.S_IWRITE)
        func(p)

    try:
        shutil.rmtree(path, onerror=make_writable_and_retry)
    except OSError as e:
        print(f"Swarm: Could not remove {path}: {e}")


class Run:
    """One attempt of the swarm to finish one task, tied to the claim it holds."""

    def __init__(self, task: Task, claim: str, folder: str):
        self.task, self.claim, self.folder = task, claim, folder
        self.git = GitAgent(repo_url=task.repo_url, working_dir=folder)
        self.shown: set[str] = set()                    # files the writer has seen
        self.before: dict[str, Optional[str]] = {}      # original text of every file that was changed
        self.after: dict[str, Optional[str]] = {}
        self.pr: Optional[tuple[int, str]] = None
        self.writer = ""                                # who wrote the last change, for the pull request

    async def step(self, kind: str, message: str, detail: str = ""):
        await keep_claim(self.task.id, self.claim)
        await events.record(self.task.id, kind, message, detail)

    async def finish(self, status: TaskStatus, summary: str, note: str = ""):
        await update_task_status(
            self.task.id, status, result_summary=summary, pr_url=self.pr[1] if self.pr else None, claim=self.claim, note=note)

    # ---- Text for the models ----

    async def describe_task(self) -> str:
        t = self.task
        parts = [f"Task: {t.title}", f"Description:\n{t.brief or t.description or t.title}"]
        if t.brief and t.description:
            parts.append(
                "The complete request this task belongs to. Other tasks cover the other parts, so do only this task. "
                f"But for this part, every number and condition in the request counts, even if the description forgot it:\n{t.description}")
        if t.acceptance_criteria:
            parts.append(f"Acceptance criteria:\n{t.acceptance_criteria}")
        if t.target_folder:
            parts.append(f"Work in this folder: {t.target_folder}")
        if t.partial_summary:
            parts.append(f"Notes from an earlier, unfinished attempt:\n{t.partial_summary}")
        context = await context_manager.get_context(t.project_id)
        if context and context.architecture:
            parts.append(f"About the project:\n{context.architecture[:4000]}")
        if context and context.handoff_notes:
            parts.append(f"Notes from other tools:\n{context.handoff_notes[:2000]}")
        return "\n\n".join(parts)

    def show_files(self, paths: list[str]) -> str:
        blocks = []
        for path in paths:
            text = read_text(self.folder, path)
            if text is not None:
                self.shown.add(path)
                blocks.append(f"=== {path} ===\n{text}")
        return "\n\n".join(blocks) or "(none)"

    # ---- Steps ----

    async def explore(self, task_text: str, repo: RepoMap, limit: int) -> list[str]:
        if not repo.texts:
            return []
        if sum(map(len, repo.texts.values())) <= min(limit, 24_000):
            return list(repo.texts)   # small enough to show all of it
        asked: list[str] = []
        try:
            reply = await call_llm([
                {"role": "system", "content": EXPLORE_PROMPT},
                {"role": "user", "content": f"{task_text}\n\nRepository:\n{repo.overview(12_000, task_text)}"},
            ], role="scout", require_json=True, light=True)
            data = parse_json_reply(reply.text)
            asked = [f for f in data.get("files", []) if isinstance(f, str)][:8]
            await self.step("plan", f"Scout ({reply.model.id}) looked around", str(data.get("plan") or ""))
        except (NoModelAvailable, ValueError, AttributeError) as e:
            await self.step("plan", "Chose the files by keywords", str(e))
        return repo.choose(asked, task_text, limit)

    def human_reasons(self) -> list[str]:
        """Changes that are never merged without a person, however good the review was."""
        reasons = []
        if any(p.startswith(".github/") for p in self.after):
            reasons.append("it changes GitHub workflows, which can use the repository's secrets")
        gone = [p for p, text in self.after.items() if text is None and is_test_file(p)]
        if gone:
            reasons.append(f"it deletes tests: {', '.join(gone)}")
        return reasons

    async def publish(self, diff_note: str) -> None:
        t = self.task
        branch = f"swarm/task-{t.id}-{slugify(t.title)}"
        await keep_claim(t.id, self.claim)
        await self.git.push_branch(branch)
        self.pr = await self.git.create_pull_request(
            branch_name=branch, title=f"{t.title} (task #{t.id})",
            body=f"Written by the Orchestrator swarm{self.writer and ', with ' + self.writer}. {diff_note}\n\n**Task**\n{t.brief or t.description or t.title}"
                 + (f"\n\n**Acceptance criteria**\n{t.acceptance_criteria}" if t.acceptance_criteria else ""),
        )
        await self.step("pr", f"Pull request #{self.pr[0]}", self.pr[1])


async def execute_task_with_swarm(task_id: int, claim: str) -> None:
    """Work on one claimed task. Whatever goes wrong, the task ends in a state that a person can act on."""
    folder = tempfile.mkdtemp(prefix=f"orchestrator_task_{task_id}_")
    current_task.set(task_id)

    async def heartbeat():
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            await keep_claim(task_id, claim)

    beat = asyncio.create_task(heartbeat())
    work = asyncio.create_task(_run_task(task_id, claim, folder))
    try:
        done, _ = await asyncio.wait({beat, work}, timeout=TASK_MINUTES * 60, return_when=asyncio.FIRST_COMPLETED)
        if not done:
            raise RuntimeError(f"Stopped after {TASK_MINUTES} minutes.")
        for finished in done:
            finished.result()
    except TaskLost:
        print(f"Swarm: task #{task_id} was taken away from this run.")
    except asyncio.CancelledError:
        # The server is stopping. The next start continues with this task right away.
        await _set_quietly(task_id, claim, TaskStatus.READY, None, "Put back in the queue: the server is restarting")
        raise
    except NoModelAvailable as e:
        status = TaskStatus.WAITING_QUOTA if e.temporary else TaskStatus.FAILED
        await _set_quietly(task_id, claim, status, str(e), "Waiting until a model has quota again" if e.temporary else "")
    except Exception as e:
        print(f"Swarm: task #{task_id} failed: {e!r}")
        await _set_quietly(task_id, claim, TaskStatus.FAILED, f"The swarm stopped: {e}", "")
    finally:
        for job in (beat, work):
            job.cancel()
        await asyncio.gather(beat, work, return_exceptions=True)
        _remove_workspace(folder)


async def _set_quietly(task_id: int, claim: str, status: TaskStatus, summary: Optional[str], note: str) -> None:
    try:
        await update_task_status(task_id, status, result_summary=summary, claim=claim, note=note)
    except TaskLost:
        pass


async def _run_task(task_id: int, claim: str, folder: str) -> None:
    task = await get_task(task_id)
    if not task or not task.repo_url:
        raise ValueError("The task has no repository.")
    run = Run(task, claim, folder)
    await router.ready()

    await run.git.clone_repo()
    await run.git.check_write_access()
    healthy, base_output = await check_default_branch(folder)
    await run.step("tests", "The default branch passes its tests" if healthy else "The default branch fails its tests", base_output)
    if not healthy and task.dependencies:
        # One broken merge must not spread into everything that builds on it.
        await run.finish(TaskStatus.BLOCKED, f"Not started: the default branch fails its tests.\nFix it, then retry this task.\n\n{base_output}")
        return
    await run.git.create_branch(f"swarm/task-{task.id}-{slugify(task.title)}")

    # What the models get to see
    task_text = await run.describe_task()
    budget = min(CONTEXT_CHARS, router.prompt_budget() * 3)
    repo = RepoMap(folder)
    files: list[str] = []
    explored = False
    outline = repo.overview(6000, task_text)
    note = "" if healthy else f"\n\nThe tests already fail before your change:\n{base_output[-3000:]}"

    specialist = team.developer_for(task.category)
    feedback, usable, tried, tools = "", False, [], []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        await update_task_status(task_id, TaskStatus.IN_PROGRESS, retry_count=attempt - 1, claim=claim)
        # Every attempt sees the files as they are now, so a retry repairs the last version instead of starting over.
        fixing = bool(feedback) and usable
        problem = feedback and f"\n\nThe last attempt had a problem. The files already contain it, except for changes that could not be applied.\n{feedback}\n\nFix this."
        role = "fixer" if fixing else specialist
        # Easy tasks start with a junior, which means a small model. When that fails, the strong models take over.
        junior = attempt == 1 and team.is_junior_work(specialist, task.complexity_score)
        answer = None
        if len(tools) < agents.MAX_TURNS and await agents.can_help(task.complexity_score, attempt):
            answer, reply = await _ask_tool(run, role, f"{team.ROLES[role].advice}\n\n{task_text}{note}{problem}", tuple(tools))
        if answer:
            tools.append(answer.tool)
        else:
            if not explored:
                explored = True
                found = await run.explore(task_text, repo, max(4000, budget - len(task_text) - 8000))
                files = list(dict.fromkeys([*found, *files]))
                await run.step("read", f"Read {len(files)} of {len(repo.texts)} files", "\n".join(files))
            prompt = f"{task_text}\n\nRepository outline:\n{outline}\n\nFiles:\n{run.show_files(files)}{note}{problem}"
            reply = await call_llm(
                [{"role": "system", "content": f"{WORKER_PROMPT}\n\n{team.ROLES[role].advice}"}, {"role": "user", "content": prompt}],
                role=role, light=junior, last=tuple(tried))
        writer = reply.model
        who = f"{answer.tool} on {answer.runner} ({writer.name})" if answer else f"{team.title(role, junior)} ({writer.id})"

        async def rejected(outcome: str):
            # Another model gets the next try: it is less likely to be stuck on the same mistake.
            tried.append(writer.id)
            await router.rate(reply.call_id, writer.id, outcome)

        # 1. Apply
        changes = []
        try:
            changes = answer.changes() if answer else parse_changes(reply.text)
            if answer:
                run.shown |= {c.path for c in changes}   # the tool had the whole repository in front of it
            for path in (c.path for c in changes):
                run.before.setdefault(path, read_text(folder, path))
            code = [c.path for c in changes if not c.path.lower().endswith(DOCUMENTS)]
            if specialist == "docs" and code:
                raise EditError(f"This task is about documentation only. Do not change {', '.join(code)}.")
            run.after |= apply_changes(folder, changes, run.shown, run.before)
        except ValueError as e:
            feedback = f"The answer could not be used: {e}"
            # Show the files it wanted to change, so the next attempt does not have to guess what is in them.
            files = list(dict.fromkeys(files + [c.path for c in changes if c.path in repo.texts]))
            await run.step("problem", f"{who} gave an unusable answer", f"{e}\n\n{reply.text}")
            await rejected("unusable")
            continue
        files = list(dict.fromkeys(files + [p for p, text in run.after.items() if text is not None]))
        run.shown |= {p for p, text in run.after.items() if text is not None}
        diff = make_diff(run.before, run.after)
        run.writer = f"{answer.tool} ({writer.name})" if answer else writer.id     # not the computer: a pull request can be public
        await run.step("code", f"{who} changed {len(changes)} file{'s' if len(changes) != 1 else ''}", diff)
        await update_task_status(task_id, TaskStatus.IN_PROGRESS, worker_provider=writer.id, claim=claim)
        if specialist != "docs" and not any(is_test_file(p) for p in run.after):
            files = await _add_tests(run, task_text, diff, files, writer.family)
            diff = make_diff(run.before, run.after)
        try:
            sha = await run.git.commit_changes(f"Task #{task.id}: {task.title}")
        except NothingChanged:
            feedback = "Your answer changed nothing."
            await rejected("unusable")
            continue
        usable = True

        # 2. Test exactly that commit
        passed, output = await verify_and_run_task_tests(folder, run.after)
        await run.step("tests", f"Tests {'passed' if passed else 'failed'}", output)
        if not passed:
            await rejected("tests_failed")
            feedback = f"The tests failed:\n{output[-6000:]}"
            if attempt < MAX_ATTEMPTS:
                feedback += await _analyse(run, task_text, diff, feedback, writer.family)
            continue

        # 3. Review by another family of models
        # A diff hides what is just outside of it, such as an import. Small files are shown in full as well.
        whole = run.show_files([p for p, text in run.after.items() if text is not None])
        change = f"{diff}\n\nThe changed files as they are now:\n{whole}" if len(diff) + len(whole) <= 12_000 else diff
        if len(change) <= budget:
            approved, review, reviewer = await review_change(task_text, change, writer.family)
        else:
            approved, review, reviewer = None, "The change is too long for a review by the available models.", ""
        await run.step("review", {True: f"Code reviewer ({reviewer}) approved", False: f"Code reviewer ({reviewer}) rejected it", None: "Not reviewed"}[approved], review)
        if approved and SENSITIVE.search("\n".join(line for line in diff.splitlines() if line.startswith("+"))):
            safe, note_, by = await review_change(task_text, change, writer.family, role="security")
            await run.step("review", {True: f"Security reviewer ({by}) approved", False: f"Security reviewer ({by}) rejected it", None: "No security review"}[safe], note_)
            if safe is not True:
                approved, review = safe, note_
        if approved is False:
            feedback = f"The tests pass, but the review rejected the change:\n{review}"
            await rejected("rejected")
            continue
        await router.rate(reply.call_id, writer.id, "passed")

        # 4. Merge, or ask a person
        await _deliver(run, sha, approved, review, output)
        return

    await _give_up(run, usable, feedback)


async def _ask_tool(run: Run, role: str, prompt: str, tried: tuple[str, ...]) -> tuple[Optional[agents.Answer], Optional[Reply]]:
    """Let a coding tool on a connected computer write the change. Nothing is lost when that does not work out."""
    started, seat = time.monotonic(), object()

    async def taken(runner: agents.Runner, tool: str):
        pm_llm.at_work[seat] = {"role": role, "model": f"{tool}/{runner.tools[tool]}", "task_id": run.task.id}
        await run.step("plan", f"{tool} on {runner.name} started to work")

    try:
        answer = await agents.write(run.task.id, run.task.title, prompt, run.folder, tried, taken)
    except agents.AgentProblem as e:
        await run.step("problem", "No coding tool delivered, so the free models take over", str(e))
        return None, None
    finally:
        pm_llm.at_work.pop(seat, None)
    writer = Model(answer.tool, answer.model)
    return answer, Reply(answer.summary, writer, await pm_llm._log(role, writer, started, answer))


async def _analyse(run: Run, task_text: str, diff: str, problem: str, writer_family: str) -> str:
    """A second pair of eyes on a failure. Without one the fixer works from the test output alone."""
    try:
        reply = await call_llm([
            {"role": "system", "content": ANALYST_PROMPT},
            {"role": "user", "content": f"{task_text}\n\nThe change:\n{diff[:20_000]}\n\n{problem}"},
        ], role="analyst", avoid_family=writer_family)
    except NoModelAvailable:
        return ""
    await run.step("analysis", f"Bug analyst ({reply.model.id}) looked for the cause", reply.text)
    return f"\n\nAnalysis by a colleague:\n{reply.text}"


async def _add_tests(run: Run, task_text: str, diff: str, files: list[str], writer_family: str) -> list[str]:
    """The test engineer steps in when the developer delivered no tests. A failure here does not stop the task."""
    try:
        reply = await call_llm([
            {"role": "system", "content": f"{WORKER_PROMPT}\n\n{team.ROLES['tester'].advice}"},
            {"role": "user", "content": f"{task_text}\n\nThe change:\n{diff[:20_000]}\n\nFiles:\n{run.show_files(files)}"},
        ], role="tester", avoid_family=writer_family)
        changes = [c for c in parse_changes(reply.text) if is_test_file(c.path) and not c.delete]
        if not changes:
            raise ValueError("The answer contains no test file.")
        for change in changes:
            run.before.setdefault(change.path, read_text(run.folder, change.path))
        written = apply_changes(run.folder, changes, run.shown, run.before)
    except (NoModelAvailable, ValueError) as e:
        await run.step("problem", "The test engineer delivered nothing usable", str(e))
        return files
    run.after |= written
    run.shown |= set(written)
    await run.step("code", f"Test engineer ({reply.model.id}) added tests", make_diff(run.before, written))
    return list(dict.fromkeys([*files, *written]))


async def _deliver(run: Run, sha: str, approved: Optional[bool], review: str, output: str) -> None:
    ask = run.human_reasons()
    if approved is None:
        ask.append(f"no second model reviewed it ({review})")
    if not await settings.get("auto_merge"):
        ask.append("automatic merging is off")
    try:
        # Somebody may have pushed in the meantime. What gets merged has to be what was tested.
        for _ in range(3):
            newer = await run.git.rebase_on_base()
            if newer is None:
                break
            sha = newer
            passed, output = await verify_and_run_task_tests(run.folder, run.after)
            await run.step("tests", f"Tests {'passed' if passed else 'failed'} on top of newer changes", output)
            if not passed:
                ask.append("its tests fail together with newer changes on the default branch")
                break
        else:
            ask.append("the default branch keeps changing")
    except RuntimeError as e:
        ask.append(str(e))
    await run.publish("The tests passed." if not ask else f"Please look at it first: {'; '.join(ask)}.")
    if not ask:
        await keep_claim(run.task.id, run.claim)
        await run.git.merge_pr(run.pr[0], f"Task #{run.task.id}: {run.task.title}", sha)
        await run.finish(TaskStatus.DONE, f"Merged as PR #{run.pr[0]}: tested and reviewed.\n\n{output}", "Merged")
        return
    await run.finish(TaskStatus.PENDING, f"PR #{run.pr[0]} is ready for you, because {'; '.join(ask)}.", "Waiting for you")
    await send_sentinel_alert("review", f"Task #{run.task.id} needs you", f"{run.pr[1]}\n\n{'; '.join(ask)}")


async def _give_up(run: Run, usable: bool, feedback: str) -> None:
    if usable:
        await run.publish("**Not ready:** the swarm could not finish this. The last version is here as a starting point.")
        await run.finish(TaskStatus.TESTS_FAILED, f"Not merged after {MAX_ATTEMPTS} attempts. PR #{run.pr[0]} has the last version.\n\n{feedback}")
    else:
        await run.finish(TaskStatus.FAILED, f"No usable change after {MAX_ATTEMPTS} attempts.\n\n{feedback}")
    await send_sentinel_alert("critical", f"Task #{run.task.id} was not finished", feedback)

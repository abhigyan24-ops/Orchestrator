"""One swarm run: understand the repository, write the change, test it, have it reviewed, merge it.

The models only ever propose text. This file decides what happens with it, and every rule that protects the
repository is enforced here or in edits.py, not in a prompt.
"""
import asyncio
import json
import os
import re
import shutil
import stat
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from typing import Optional
from weakref import WeakValueDictionary

from core import agents, context_manager, conventions, events, evidence, examiner, issues, packages, pm_llm, progress, reached, settings, team
from core.edits import LOOK_PROMPT, WORKER_PROMPT, EditError, apply_changes, make_diff, parse_changes, parse_looks, read_text, write_files
from core.git_agent import Checks, Conflict, GitAgent, GitHubError, MergeRefused, Moved, NothingChanged, PushedMeanwhile, Unreachable, slugify
from core.isolation import work_folder
from core.models import Task, TaskStatus
from core.pm_llm import NoModelAvailable, Reply, call_llm, current_task, parse_json_reply
from core.qa_runner import PROVES_NOTHING, UNSTEADY_OLD, failed_tests, check_default_branch, inspect_test_content, is_test_file, run_checks, verify_and_run_task_tests
from core.repo_map import RepoMap, excerpt, share
from core.router import Model, router
from core.sentinel import review_change, send_sentinel_alert
from core.task_manager import TaskLost, get_task, keep_claim, other_parts, remember_files, remember_size, update_task_status
from db.connection import transaction

HEARTBEAT_SECONDS = 60
MAX_ATTEMPTS = int(os.environ.get("SWARM_MAX_ATTEMPTS", "4"))
FRESH_START = 4              # the attempt that starts from the original files, when the repairs did not work. Models go in circles after a few of them
MAX_SLIPS = 2                # answers that could not be used and do not count as an attempt
TASK_MINUTES = int(os.environ.get("SWARM_TASK_TIMEOUT_MINUTES", "45"))
CONTEXT_CHARS = int(os.environ.get("SWARM_CONTEXT_CHARS", "90000"))
EXAMINER = os.environ.get("SWARM_EXAMINER", "1") == "1"      # see core/examiner.py
# Errors that no task demands. Code that ends in one of them broke, even when the check that found it asks for too much.
CRASH = re.compile(r"\b(?:TypeError|AttributeError|NameError|UnboundLocalError|IndexError|KeyError|RecursionError|ReferenceError)\b: .{3,200}|"
                   r"\b(?:too many|not enough) values to unpack.{0,60}")
NOT_LOADED = "(the file with the checks could not run)"
MAX_LOOKS = 2                    # how often a developer may ask to see more before it has to write
MAX_WAITS = 5                    # how often a finished change waits for a reviewer with free quota before a person decides
MAX_MOVES = 5                    # how often the default branch may change under a finished change before a person decides
CHECKS_MINUTES = int(os.environ.get("SWARM_CHECKS_MINUTES", "20"))
CHECKS_PAUSE = 15                # seconds between two looks at GitHub's checks
MAX_OUTAGES = 30                 # how often in a row a task waits because GitHub cannot be reached. The watchdog tries it every 5 minutes
FIRST_CHECK_SECONDS = (10, 90)   # how long the first check may take to appear, without and with a workflow for pull requests

PARTS_NOTE = """Some files are too long to be shown completely. A line like [... lines 40-95 are not shown: names ...] marks a gap and is not part of
the file. Change such a file only with SEARCH/REPLACE, on lines that you see."""

EXPLORE_PROMPT = """You prepare a code change. You see the task and an outline of the repository.
Name the files you need to read to do the task well: the ones to change, the ones they use, and one existing test as an example.
Answer with JSON only: {"files": ["path", ...], "plan": "two or three sentences"}. At most 8 files, only paths from the outline."""


DOCUMENTS = (".md", ".mdx", ".rst", ".txt", ".adoc", "license")

ANALYST_PROMPT = """You are the bug analyst. A colleague's change failed its tests or was rejected in review. Find the cause.
Answer in at most 150 words: the cause, the file and the lines, and what exactly has to change. Do not write the complete code.
A test of the colleague can be wrong, too. So first look for the words of the task that demand what the failed test expects, and quote them.
When the task does not say it, the test is wrong: then the test has to change, and the code stays as it is."""

SENSITIVE = re.compile(r"password|passwd|secret|token|session|cookie|auth|login|crypt|payment|\b(select|insert|update|delete)\b.+\b(from|into|set|where)\b", re.I)


def _remove_workspace(path: str):
    def make_writable_and_retry(func, p, _):
        # Git marks its object files read-only, and Windows refuses to delete those.
        os.chmod(p, stat.S_IWRITE)
        func(p)

    try:
        shutil.rmtree(path, onexc=make_writable_and_retry)
    except OSError as e:
        print(f"Swarm: Could not remove {path}: {e}")


class Overtaken(Exception):
    """A person did something with the pull request while the team was working on it. That counts more than what the team has."""

    def __init__(self, status: TaskStatus, note: str, summary: str):
        super().__init__(summary)
        self.status, self.note, self.summary = status, note, summary


@dataclass
class Writer:
    """Who wrote a version."""
    model: Model
    call_id: Optional[int]
    label: str                   # for the pull request, which can be public. So it never names a connected computer
    judged: bool = False         # its result counts once


class Run:
    """One run of the swarm to finish one task, tied to the claim it holds."""

    def __init__(self, task: Task, claim: str, folder: str):
        self.task, self.claim, self.folder = task, claim, folder
        self.git = GitAgent(repo_url=task.repo_url, working_dir=folder)
        self.branch = f"swarm/task-{task.id}-{slugify(task.title)}"
        self.specialist = team.developer_for(task.category)
        self.ends = time.monotonic() + TASK_MINUTES * 60
        self.before: dict[str, Optional[str]] = {}      # original text of every file that was changed
        self.after: dict[str, Optional[str]] = {}
        self.pr: Optional[tuple[int, str]] = None
        self.pushed = ""                                # the commit that is on GitHub
        self.ours: set[str] = set()                     # all commits of the pull request that this run knows about
        self.requests: list[str] = []                   # what people wanted to be different after they saw a result
        self.issue = self.stranger = ""                 # the line for the issue on GitHub, and its author if nobody here knows that person

        # What the models get to see
        self.text = self.hints = self.note = self.outline = ""
        self.repo: Optional[RepoMap] = None
        self.budget = min(CONTEXT_CHARS, router.prompt_budget() * 3)       # characters in one prompt
        self.files: list[str] = []                      # the most important first
        self.ranges: dict[str, list[tuple[int, int]]] = {}
        self.explored = False
        self.found: list[str] = []                      # what a developer searched for
        self.dropped: tuple[dict, dict] = ({}, {})      # the version that a fresh start left behind, before and after
        self.missed = ""                                # lines that a developer could not find
        self.shown: set[str] = set()                    # files the writer sees completely
        self.partly: set[str] = set()

        # What survives an interruption, see core/progress.py
        self.attempt = 0
        self.wish = ""                                  # what a person wants to be different now
        self.feedback = ""                              # what is wrong with the version in the folder
        self.failing = False                            # that version fails tests, which is worse than a doubt of the reviewer
        self.slip = ""                                  # why the last answer could not be used
        self.slips = 0                                  # how many of them did not count as an attempt
        self.usable = False                             # the folder holds a version of the change
        self.judged = True                              # False while that version waits for its tests and its review
        self.writer: Optional[Writer] = None
        self.tried: list[str] = []
        self.tools: list[str] = []
        self.waits = 0
        self.checks: dict = {}                          # what the examiner wrote, and which of it turned out to be wrong
        self.failed: set[str] = set()                   # versions that failed their tests, so that nobody has the same one tested again
        self.helped = False                             # the test engineer was asked for a test that needs the change
        self.seen: dict = {}                            # what was checked of the version in the folder, for the pull request
        self.watch: Optional[reached.Reached] = None    # which of its lines ran in the tests
        self.on_github = ""                             # the commit of the pull request that this run started from
        self.keep = False                               # that commit passed everything, so only something better may replace it

    async def step(self, kind: str, message: str, detail: str = ""):
        await keep_claim(self.task.id, self.claim)
        await events.record(self.task.id, kind, message, detail)

    async def finish(self, status: TaskStatus, summary: str, note: str = "", go_on: bool = False):
        """The run is over. `go_on`: when the task is sent back, the next run takes the pull request as it is then."""
        commit = self.pushed or self.on_github
        async with transaction() as c:
            await update_task_status(
                self.task.id, status, result_summary=summary, pr_url=self.pr[1] if self.pr else None, claim=self.claim, note=note, conn=c)
            if go_on:
                await progress.put(self.task.id, {"pull_request": True, "keep": True, "wish": self.wish}, c)
            elif commit and status not in (TaskStatus.DONE, TaskStatus.CANCELLED):
                await progress.put(self.task.id, {"left": commit}, c)
            else:
                await progress.clear(self.task.id, c)

    async def rate(self, outcome: str, writer: Optional[Writer] = None):
        writer = writer or self.writer
        if not writer.judged and writer.model.name:
            writer.judged = True
            await router.rate(writer.call_id, writer.model.id, outcome)

    async def rejected(self, outcome: str, writer: Optional[Writer] = None):
        # Another model gets the next try: it is less likely to be stuck on the same mistake.
        self.tried.append((writer or self.writer).model.id)
        await self.rate(outcome, writer)

    # ---- Work that survives an interruption ----

    async def save(self) -> None:
        base, names = await self.git.changed_files()
        files = {p: read_text(self.folder, p) for p in names}
        if any(text is None and os.path.exists(os.path.join(self.folder, p)) for p, text in files.items()):
            return   # somebody added something that is not text. The pull request keeps it
        w = self.writer
        await progress.save(self.task.id, self.claim, {
            "base": base, "files": files, "pull_request": self.pushed or self.on_github, "keep": self.keep and not self.pushed,
            "attempt": self.attempt, "wish": self.wish, "feedback": self.feedback, "slip": self.slip, "slips": self.slips, "judged": self.judged, "failing": self.failing,
            "tried": self.tried, "tools": self.tools, "waits": self.waits, "checks": self.checks,
            "writer": w and {"provider": w.model.provider, "name": w.model.name, "call_id": w.call_id, "label": w.label}})

    async def pick_up(self) -> None:
        """Go on with what is there already: the unfinished work of an earlier run, or a pull request that should be different."""
        state = await progress.load(self.task.id)
        if left := state.get("left"):
            # That run was over, so a new one starts from the beginning. Unless somebody worked on its pull request since then.
            self.on_github = await self.git.fetch_branch(self.branch) or ""
            if self.on_github in ("", left):
                return
            state = {"pull_request": True, "keep": True, "again": True}
        if not state:
            return
        self.wish, self.tried, self.tools = state.get("wish", ""), state.get("tried", []), state.get("tools", [])
        files, conflict, gone = state.get("files"), "", ""
        if known := state.get("pull_request"):
            # An error in here says nothing about the work. It stops the run, and everything stays saved for the next one.
            self.ours.add(known)
            gone = await self._find_pull_request(state.get("again", False))
            if not gone:
                self.on_github = await self.git.fetch_branch(self.branch) or ""
                gone = "" if self.on_github else "The branch of the pull request is gone."
        try:
            if gone:
                raise RuntimeError(gone)
            if known:
                self.keep = state.get("keep", False)
                if known != self.on_github:
                    files = None         # nothing is saved yet, or somebody pushed to the pull request since then. That counts more
                self.ours.add(self.on_github)
            if files is not None:
                await self.git.start_branch(self.branch, state["base"])
                write_files(self.folder, files)
                if files:
                    await self.git.commit_changes(f"Task #{self.task.id}: {self.task.title}")
            elif self.on_github:
                await self.git.start_branch(self.branch, self.on_github)
            try:
                await self.git.rebase_on_base()
            except Conflict as e:
                conflict = str(e)
            await self.look_at_changes()
        except Unreachable:
            raise
        except Exception as e:           # whatever is wrong with old work, the task can always be done from the beginning
            await self.git.create_branch(self.branch)
            self.before, self.after, self.usable, self.pr = {}, {}, False, None
            await self.step("problem", "The earlier work does not fit any more, so the team starts from the beginning", str(e))
            return
        if files is not None or not self.on_github:
            self.attempt, self.waits, self.slips = state.get("attempt", 0), state.get("waits", 0), state.get("slips", 0)
            self.feedback, self.slip, self.checks = state.get("feedback", ""), state.get("slip", ""), state.get("checks", {})
            self.failing = state.get("failing", False)
            if (w := state.get("writer")) and self.usable:
                self.writer = Writer(Model(w["provider"], w["name"]), w["call_id"], w["label"])
                self.judged = state.get("judged", True)
        if not self.usable:
            if (files or files is None and self.on_github) and not (self.wish or conflict):
                raise self.nothing_left()
            return
        await self.step("plan", "Went on with the pull request" if self.on_github and files is None else "Went on with the work of the last run", "\n".join(self.after))
        if self.writer is None:
            provider, _, name = (self.task.worker_provider or "").partition("/")
            self.writer = Writer(Model(provider, name), None, self.task.worker_provider or "")
        if conflict:
            self.attempt = min(self.attempt, MAX_ATTEMPTS - 1)
            await _write_again_on_newer_code(self, conflict)
        elif self.judged and not (self.wish or self.feedback or self.slip):
            self.judged = False          # nothing is known to be wrong with it, so it is tested and reviewed as it is

    async def _find_pull_request(self, again: bool) -> str:
        """What became of the pull request since the last run? Returns why the team cannot go on with it, or nothing.

        `again`: a person sent the task back, and knows about it."""
        number = re.search(r"/pull/(\d+)$", self.task.pr_url or "")
        if not number:
            return ""
        self.pr = (int(number.group(1)), self.task.pr_url)
        now = await self.git.get_pr(self.pr[0])
        if not again or (now["merged"] and not self.wish):
            self.check(now)
        elif now["state"] != "open":
            if not self.wish:
                return "Its pull request was closed."
            self.pr = None               # the new version gets a new one
        return ""

    def check(self, now: dict) -> None:
        """Did a person do something with the pull request that the team does not know about?"""
        name = f"PR #{self.pr[0]}"
        if now["merged"]:
            missing = f"\n\nThis was asked for later and is not part of it:\n{self.wish}" if self.wish else ""
            raise Overtaken(TaskStatus.DONE, "Merged on GitHub", f"{name} was merged on GitHub before the team was finished.{missing}")
        if now["state"] != "open":
            raise Overtaken(TaskStatus.CANCELLED, "The pull request was closed on GitHub", f"{name} was closed on GitHub before the team was finished.")
        if now["sha"] not in self.ours:
            raise self.taken_over()

    def taken_over(self) -> Overtaken:
        return Overtaken(TaskStatus.PENDING, "Waiting for you", (
            "Somebody pushed to the pull request while the team was working on it, so the team stopped and left it as it is. "
            "Merge it, or say what should be different. The team goes on from there."))

    @staticmethod
    def nothing_left() -> Overtaken:
        return Overtaken(TaskStatus.DONE, "Done already", "The default branch contains this change already, so there is nothing left to merge.")

    async def look_at_changes(self) -> None:
        """Compare the folder with the default branch. Needed whenever git has moved the files."""
        base, names = await self.git.changed_files()
        self.before, self.after = {}, {}
        for path in names:
            text = read_text(self.folder, path)
            if text is not None or not os.path.exists(os.path.join(self.folder, path)):
                self.before[path], self.after[path] = await self.git.text_at(base, path), text
        self.usable = bool(names)

    # ---- Text for the models ----

    async def describe(self) -> None:
        """Everything about the task that stays the same during the run."""
        t = self.task
        parts = [f"Task: {t.title}", f"Description:\n{t.brief or t.description or t.title}"]
        if t.brief and t.description:
            parts.append(f"The complete request this task belongs to, so that no number or condition of your part gets lost:\n{t.description}")
            if others := await other_parts(t):
                # Small models do the whole request when they only read that there are other tasks. With the names they leave them alone.
                parts.append("Colleagues do the other parts of it at the same time. Leave all of this to them:\n" + "\n".join(
                    f"- {o.title}" + (f" ({', '.join(files[:6])})" if (files := [f for f in o.files if f not in t.files]) else "") for o in others[:12]))
        if t.acceptance_criteria:
            parts.append(f"Acceptance criteria:\n{t.acceptance_criteria}")
        self.issue, self.stranger = await issues.of_task(t) or ("", "")
        self.requests = await progress.requests(t.id)
        if self.requests:
            parts.append("Somebody looked at an earlier result and asked for this. Where it differs from the text above, this counts:\n"
                         + "\n".join(f"- {r}" for r in self.requests))
        if t.target_folder:
            parts.append(f"Work in this folder: {t.target_folder}")
        if t.partial_summary:
            parts.append(f"Notes from an earlier, unfinished attempt:\n{t.partial_summary}")
        context = await context_manager.get_context(t.project_id)
        if context and context.architecture:
            parts.append(f"About the project:\n{context.architecture[:4000]}")
        if context and context.handoff_notes:
            parts.append(f"Notes from other tools:\n{context.handoff_notes[:2000]}")
        self.text = "\n\n".join(parts)

        self.repo = RepoMap(self.folder)
        self.outline = self.repo.overview(min(6000, max(2000, self.budget // 5)), self.text)
        hints = []
        if guide := self.repo.guide(min(3000, self.budget // 8)):
            hints.append(f"What the repository says about working in it:\n{guide}")
        if learned := await progress.corrections(t.id, t.project_id):
            hints.append(f"What people corrected in earlier tasks of this project. Keep it in mind where it fits:\n{learned}")
        self.hints = "".join(f"\n\n{h}" for h in hints)

    def problem(self) -> str:
        """What the next writer has to deal with."""
        text = ""
        if self.feedback:
            text = ("\n\nThe files already contain the last version of this change. It has a problem.\n" if self.usable else "\n\n") + f"{self.feedback}\n\nFix this."
        elif self.wish and self.usable:
            text = ("\n\nThe files already contain a finished change for this task. The person who ordered it looked at it and wants something "
                    f"to be different:\n{self.wish}\n\nChange what this needs, with its tests, and keep the rest.")
        if self.slip:
            text += f"\n\nA colleague tried before you, but the answer could not be used: {self.slip}\nDo not make the same mistake."
        return text

    def tidy(self, texts: dict[str, Optional[str]]) -> None:
        conventions.tidy(self.folder, self.text, self.before, texts)

    def version(self) -> str:
        """The changed files without their spaces, to recognise a version that was there before."""
        return json.dumps({p: text if text is None else "".join(text.split()) for p, text in sorted(self.after.items())})

    def own_tests(self) -> str:
        """The tests that came with the change. Nobody has checked them, and the older ones hold."""
        new = [p for p, text in self.after.items() if text is not None and self.before.get(p) is None and is_test_file(p)]
        return f"\n\nThese tests are new in this change, so they can be wrong: {', '.join(new)}" if new else ""

    def reminder(self) -> str:
        """The end of the prompt. Small models forget to name the file, or copy the path of the example in their instructions."""
        name = next(iter([*self.task.files, *self.files]), "")
        return f"\n\nStart the block of every file you change with its name, for example ```{name.rsplit('.', 1)[-1]} {name}" if name else ""

    def room(self, *others: str) -> int:
        """Characters left for files, next to everything else that a writer reads."""
        return max(4000, self.budget - sum(map(len, (self.text, self.hints, self.outline, self.note, *others))) - 3000)

    def show_files(self, limit: int, query: str = "") -> str:
        """The files as they are now. When they do not fit, the long ones are cut to the parts that matter."""
        texts = {p: text for p in self.files if (text := read_text(self.folder, p)) is not None}
        given = share({p: len(text) for p, text in texts.items()}, limit)
        self.shown = {p for p, size in given.items() if size == len(texts[p])}
        self.partly = set(given) - self.shown
        blocks = [
            f"=== {p} ===\n{texts[p]}" if p in self.shown else
            f"=== {p} (parts of {texts[p].count(chr(10)) + 1} lines) ===\n{excerpt(p, texts[p], query, size, self.ranges.get(p, []))}"
            for p, size in given.items()]
        if hidden := [p for p in texts if p not in given]:
            blocks.append(f"(There is no room for {', '.join(hidden)}.)")
        if self.partly:
            blocks.append(PARTS_NOTE)
        return "\n\n".join(blocks) or "(none)"

    def open(self, wanted: list[tuple[str, Optional[tuple[int, int]]]]) -> None:
        """Get what a developer asked to see."""
        for path, lines in wanted:
            if path.startswith("search "):
                self.found.append(f"Search for \"{path[7:]}\":\n{self.repo.search(path[7:])}")
            elif read_text(self.folder, path) is None:
                self.found.append(f"{path} does not exist, or is not a text file.")
            else:
                self.files = [path, *(p for p in self.files if p != path)]
                if lines:
                    self.ranges.setdefault(path, []).append(lines)

    # ---- Steps ----

    async def explore(self) -> None:
        """Choose the files that a developer sees first."""
        repo, limit = self.repo, self.room()
        asked = [f for f in self.task.files if f in repo.texts]       # what the project head expected
        if self.usable:
            asked = list(self.after)                       # there is a version already, so its files matter most
        elif sum(map(len, repo.texts.values())) <= min(limit, 24_000):
            asked = list(repo.texts)                       # small enough to show all of it
        else:
            try:
                reply = await call_llm([
                    {"role": "system", "content": EXPLORE_PROMPT},
                    {"role": "user", "content": f"{self.text}\n\nRepository:\n{repo.overview(12_000, self.text)}"},
                ], role="scout", require_json=True, light=True)
                data = parse_json_reply(reply.text)
                asked = [f for f in data.get("files", []) if isinstance(f, str)][:8] + asked
                await self.step("plan", f"Scout ({reply.model.id}) looked around", str(data.get("plan") or ""))
            except (NoModelAvailable, ValueError, AttributeError) as e:
                await self.step("plan", "Chose the files by keywords", str(e))
        chosen = asked if len(asked) == len(repo.texts) else repo.choose(asked, f"{self.text}\n{self.wish}\n{self.feedback}", limit)
        self.files = list(dict.fromkeys([*chosen, *self.files]))
        await self.step("read", f"Read {len(self.files)} of {len(repo.texts)} files", "\n".join(self.files))

    def expects_checks(self) -> bool:
        """Does the repository have a workflow that runs for a pull request?"""
        folder = os.path.join(self.folder, ".github", "workflows")
        texts = [read_text(self.folder, f".github/workflows/{name}") or "" for name in os.listdir(folder)] if os.path.isdir(folder) else []
        return any("pull_request" in text or (re.search(r"\bpush\b", text) and "branches" not in text) for text in texts)

    def new_packages(self) -> list[packages.Package]:
        return packages.added(self.before, self.after, self.repo.texts if self.repo else {})

    def human_reasons(self) -> list[str]:
        """Changes that are never merged without a person, however good the review was."""
        reasons = []
        if any(p.startswith(".github/") for p in self.after):
            reasons.append("it changes GitHub workflows, which can use the repository's secrets")
        gone = [p for p, text in self.after.items() if text is None and is_test_file(p)]
        if gone:
            reasons.append(f"it deletes tests: {', '.join(gone)}")
        if off := evidence.switched_off(self.before, self.after):
            reasons.append(f"it skips tests in {', '.join(off)}")
        if less := evidence.fewer_checks(self.before, self.after):
            reasons.append(f"older tests check less than before in {', '.join(less)}")
        if new := self.new_packages():
            reasons.append(f"it adds packages of other people: {', '.join(p.name for p in new)}")
        if self.requests:
            reasons.append("you asked for a change and should see the result")
        if self.task.repeat_id:
            reasons.append("it comes from a job that repeats, and nobody read the task again before it started")
        if self.stranger:
            reasons.append(f"it comes from an issue by {self.stranger}, who cannot write to the repository")
        return reasons

    async def publish(self, note: str) -> None:
        """Bring the version in the folder to GitHub. The task keeps one pull request, however often this happens."""
        t, commit, new = self.task, await self.git.head(), self.pr is None
        await keep_claim(t.id, self.claim)
        await remember_size(t.id, self.claim, sum(line[:1] in "+-" and line[:3] not in ("+++", "---") for line in make_diff(self.before, self.after).splitlines() if line))
        if not new:
            self.check(await self.git.get_pr(self.pr[0]))
        if changed := commit != self.pushed:
            try:
                await self.git.push_branch(self.branch, self.pushed or self.on_github)
            except PushedMeanwhile as e:
                raise self.taken_over() from e
            self.pushed = commit
            self.ours.add(commit)
        self.issue, self.stranger = await issues.of_task(t) or ("", "")      # another task of the plan may be finished by now
        by = f", with {self.writer.label}" if self.writer and self.writer.label else ""
        self.pr = await self.git.create_pull_request(
            branch_name=self.branch, title=f"{t.title} (task #{t.id})",
            body=f"Written by the Orchestrator swarm{by}. {note}\n\n**Task**\n{t.brief or t.description or t.title}"
                 + (f"\n\n**Acceptance criteria**\n{t.acceptance_criteria}" if t.acceptance_criteria else "")
                 + (f"\n\n**Asked for later**\n{chr(10).join(f'- {r}' for r in self.requests)}" if self.requests else "")
                 + (f"\n\n{evidence.report(self.seen, self.checks, self.attempt, self.before, self.after)}" if self.seen else "")
                 + (f"\n\n{self.issue}" if self.issue else ""),
        )
        if changed:
            await update_task_status(t.id, TaskStatus.IN_PROGRESS, pr_url=self.pr[1], claim=self.claim)
            await self.save()            # the next run has to know which commit is the team's own
            await self.step("pr", f"Pull request #{self.pr[0]}{'' if new else ' has a new version'}", self.pr[1])


outages: Counter = Counter()             # task -> how often in a row GitHub could not be reached


async def execute_task_with_swarm(task_id: int, claim: str) -> None:
    """Work on one claimed task. Whatever goes wrong, the task ends in a state that a person can act on."""
    folder = tempfile.mkdtemp(prefix=f"orchestrator_task_{task_id}_", dir=work_folder())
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
        outages.pop(task_id, None)
    except TaskLost:
        print(f"Swarm: task #{task_id} was taken away from this run.")
    except asyncio.CancelledError:
        # The server is stopping. The next start continues with this task right away.
        await _set_quietly(task_id, claim, TaskStatus.READY, None, "Put back in the queue: the server is restarting")
        raise
    except NoModelAvailable as e:
        if e.temporary:
            router.waiting[task_id] = e.request
        status = TaskStatus.WAITING_QUOTA if e.temporary else TaskStatus.FAILED
        await _set_quietly(task_id, claim, status, str(e), "Waiting until a model has quota again" if e.temporary else "")
    except Unreachable as e:
        outages[task_id] += 1
        wait = outages[task_id] <= MAX_OUTAGES
        if not wait:
            del outages[task_id]         # when a person sends it back, it may wait again
        await _set_quietly(task_id, claim, TaskStatus.WAITING_QUOTA if wait else TaskStatus.FAILED, str(e), "Waiting until GitHub answers again" if wait else "")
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
    await router.ready()
    run = Run(task, claim, folder)

    await run.git.clone_repo()
    await run.git.check_write_access()
    healthy, base_output = await check_default_branch(folder, await run.git.head())
    await run.step("tests", "The default branch passes its tests" if healthy else "The default branch fails its tests", base_output)
    if not healthy and task.dependencies:
        # One broken merge must not spread into everything that builds on it.
        await update_task_status(
            task_id, TaskStatus.BLOCKED, claim=claim, result_summary=f"Not started: the default branch fails its tests.\nFix it, then retry this task.\n\n{base_output}")
        return
    await run.git.create_branch(run.branch)
    try:
        await run.pick_up()
        await run.describe()
        run.note = "" if healthy else f"\n\nThe tests already fail before your change:\n{base_output[-3000:]}"
        await _work(run)
    except Overtaken as e:
        await run.finish(e.status, e.summary, e.note, go_on=e.status == TaskStatus.PENDING)


async def _work(run: Run) -> None:
    """Write, judge and repair, until the change is delivered or the attempts are used up."""
    while run.attempt < MAX_ATTEMPTS or not run.judged:
        if run.judged:
            run.attempt += 1
            await update_task_status(run.task.id, TaskStatus.IN_PROGRESS, retry_count=run.attempt - 1, claim=run.claim)
            if run.attempt == FRESH_START and run.usable and run.failing and not (run.wish or run.pr or run.on_github):
                await _start_fresh(run)
            if not await _write(run):
                if run.slips < MAX_SLIPS:            # an answer that nobody could read says little about the task
                    run.slips, run.attempt = run.slips + 1, run.attempt - 1
                await run.save()
                continue
            run.judged = False
            await run.save()
        if await _judge(run):
            return
        run.judged = True
        await run.save()
    await _give_up(run)


async def _start_fresh(run: Run) -> None:
    """The next one writes the change from the original files, and knows only what was wrong with the last version."""
    run.dropped = (run.before, run.after)
    run.files = list(dict.fromkeys([*(p for p in run.after if run.before.get(p) is not None), *run.files]))
    await run.git.create_branch(run.branch)
    run.before, run.after, run.usable, run.failing = {}, {}, False, False
    run.repo, run.found = RepoMap(run.folder), []
    run.feedback = (f"Colleagues tried {run.attempt - 1} times and did not succeed, so you start again from the original files and in your own way. "
                    f"This was wrong with their last version, which you do not see:\n{run.feedback[:4000]}")
    await run.step("plan", "The repairs did not work, so the next one starts again from the original files")


# ---- Writing ----

async def _write(run: Run) -> bool:
    """Have the change written, or repaired. True when there is a new version to judge."""
    task, folder = run.task, run.folder
    # Every attempt sees the files as they are now, so a retry repairs the last version instead of starting over.
    role = "fixer" if run.usable else run.specialist
    # Easy tasks start with a junior, which means a small model. When that fails, the strong models take over.
    junior = run.attempt == 1 and not run.wish and not run.slip and team.is_junior_work(run.specialist, task.complexity_score)
    answer = None
    if len(run.tools) < agents.MAX_TURNS and await agents.can_help(task.complexity_score, run.attempt):
        answer, reply = await _ask_tool(run, role, f"{team.ROLES[role].advice}\n\n{run.text}{run.hints}{run.note}{run.problem()}", tuple(run.tools))
    if answer:
        run.tools.append(answer.tool)
    else:
        reply = await _ask_developer(run, role, junior)
    writer = Writer(reply.model, reply.call_id, f"{answer.tool} ({reply.model.name})" if answer else reply.model.id)
    who = f"{answer.tool} on {answer.runner} ({reply.model.name})" if answer else f"{team.title(role, junior)} ({reply.model.id})"

    changes = []
    try:
        changes = answer.changes() if answer else parse_changes(reply.text, reply.finished)
        if answer:
            run.shown, run.partly = {c.path for c in changes}, set()   # the tool had the whole repository in front of it
        for path in (c.path for c in changes):
            run.before.setdefault(path, read_text(folder, path))
        code = [c.path for c in changes if not c.path.lower().endswith(DOCUMENTS)]
        if run.specialist == "docs" and code:
            raise EditError(f"This task is about documentation only. Do not change {', '.join(code)}.")
        written = apply_changes(folder, changes, run.shown, run.before, run.partly, run.tidy)
        run.after |= written
        if run.version() in run.failed:
            raise EditError("With this, the files are exactly the same as in a version that failed its tests before. Solve it in another way.")
    except ValueError as e:
        run.slip = str(e)
        # Show the files it wanted to change, so the next attempt does not have to guess what is in them.
        run.files = list(dict.fromkeys([*(c.path for c in changes if read_text(folder, c.path) is not None), *run.files]))
        run.missed = "\n".join(old for c in changes for old, _ in c.pairs)[:4000]
        await run.step("problem", f"{who} gave an unusable answer", f"{e}\n\n{reply.text}")
        await run.rejected("unusable", writer)
        return False
    run.files = list(dict.fromkeys([*(p for p, text in run.after.items() if text is not None), *run.files]))
    diff = make_diff(run.before, run.after)
    await remember_files(task.id, run.claim, run.after)
    await run.step("code", f"{who} changed {len(written)} file{'s' if len(written) != 1 else ''}", diff)
    await update_task_status(task.id, TaskStatus.IN_PROGRESS, worker_provider=writer.model.id, claim=run.claim)
    if run.specialist != "docs" and not any(is_test_file(p) for p in run.after):
        await _add_tests(run, diff, writer.model.family)
    try:
        await run.git.commit_changes(f"Task #{task.id}: {task.title}")
    except NothingChanged:
        run.slip = "It changed nothing."
        await run.rejected("unusable", writer)
        return False
    run.usable, run.writer, run.feedback, run.slip, run.missed = True, writer, "", "", ""
    run.repo, run.found = RepoMap(folder), []       # what the next one searches in, and nothing with old line numbers
    return True


async def _ask_developer(run: Run, role: str, junior: bool) -> Reply:
    """One developer answers. It may ask to see more of the repository first."""
    if not run.explored:
        run.explored = True
        await run.explore()
    problem = run.problem()
    for look in range(MAX_LOOKS + 1):
        found = "".join(f"\n\n{f}" for f in run.found)
        files = run.show_files(run.room(problem, found), f"{run.text}\n{problem}\n{run.missed}")
        # Somebody who sees everything has nothing to ask for.
        may_look = look < MAX_LOOKS and bool(run.partly or set(run.repo.texts) - run.shown)
        reply = await call_llm([
            {"role": "system", "content": "\n\n".join(filter(None, (WORKER_PROMPT, team.ROLES[role].advice, may_look and LOOK_PROMPT)))},
            {"role": "user", "content": f"{run.text}{run.hints}\n\nRepository outline:\n{run.outline}\n\nFiles:\n{files}{found}{run.note}{problem}{run.reminder()}"},
        ], role=role, light=junior, last=tuple(run.tried))
        wanted = parse_looks(reply.text) if may_look else []
        if not wanted:
            break
        await run.step("read", f"{team.title(role, junior)} ({reply.model.id}) asked to see more",
                       "\n".join(path + (f", lines {lines[0]} to {lines[1]}" if lines else "") for path, lines in wanted))
        run.open(wanted)
    return reply


# ---- Judging ----

async def _judge(run: Run) -> bool:
    """Test and review exactly what is committed, then deliver it. True when the run is over, False when something has to be repaired."""
    more = run.attempt < MAX_ATTEMPTS
    diff, writer = make_diff(run.before, run.after), run.writer
    known = await packages.look(run.new_packages())
    if wrong := [m for k in known if (m := k.mistake())]:
        await run.step("problem", "The change adds packages that are not installed here", "\n".join(wrong))
        run.feedback, run.failing = "Nothing was tested yet, because of the packages that the change adds:\n" + "\n".join(f"- {w}" for w in wrong), True
        await run.rejected("rejected")
        return False
    run.watch = reached.Reached(run.after)
    passed, output = await verify_and_run_task_tests(run.folder, run.after, run.before, run.watch)
    await run.step("tests", f"Tests {'passed' if passed else 'failed'}", output)
    run.failing, run.seen = not passed, {"tests": (passed, output), "idle": output.endswith(PROVES_NOTHING),
                                         "unsteady": passed and UNSTEADY_OLD in output[-3000:],
                                         "packages": {"good": [k.package.name for k in known if not k.doubt()], "doubt": [d for k in known if (d := k.doubt())]}}
    if not passed:
        await run.rejected("tests_failed")
        run.failed.add(run.version())
        run.feedback = f"The tests failed:\n{output[-min(6000, run.budget // 4):]}"
        if more:
            run.feedback += await _question_own_tests(run, output) or await _analyse(run, diff)
        return False

    if more and (off := evidence.switched_off(run.before, run.after)):
        await run.step("problem", "The change skips tests, so the team has to repair it", "\n".join(off))
        run.feedback, run.failing = (f"The tests pass, but the change skips tests in {', '.join(off)}. A skipped test shows nothing. "
                                     "Let every test run, and correct the code or the expected value, whichever the task says is wrong."), True
        await run.rejected("rejected")
        return False

    if EXAMINER and (problem := await _examine(run)):
        run.feedback, run.failing = problem, True
        await run.rejected("rejected")
        return False

    run.seen["examined"] = EXAMINER
    gaps, looked_at = run.seen["gaps"] = run.watch.gaps(run.before)
    not_run = sum(b - a + 1 for parts in gaps.values() for a, b in parts)
    idle = run.seen["idle"] and not run.checks.get("passed")
    if (idle or not_run > max(4, looked_at // 2)) and more and not run.helped and run.specialist != "docs":
        # Nothing shows yet that the change does what it should. One test that fails without it is enough.
        run.helped, tests = True, dict(run.after)
        await _add_tests(run, diff, writer.model.family, IDLE_TESTS if idle else UNREACHED_TESTS + reached.for_models(gaps, run.after))
        if run.after != tests:
            try:
                await run.git.commit_changes(f"Task #{run.task.id}: a test that needs the change")
            except NothingChanged:
                pass
            else:
                return await _judge(run)

    # Review by another family of models. A diff hides what is just outside of it, such as an import. Small files are shown in full as well.
    whole = "\n\n".join(f"=== {p} ===\n{text}" for p, text in run.after.items() if text is not None)
    change = f"{diff}\n\nThe changed files as they are now:\n{whole}" if len(diff) + len(whole) <= 12_000 else diff
    if gaps:
        change += (f"\n\nA program noticed that no test reached these new lines, so nobody has seen them work. Follow them step by step yourself:\n"
                   f"{reached.for_models(gaps, run.after)}")
    if quiet := evidence.swallowed_errors(run.before, run.after):
        change += (f"\n\nA program noticed that this change catches every error and ignores it, in {', '.join(quiet)}. "
                   "That can hide a mistake. It is fine when the task asks for it or nothing can be done about the error.")
    approved, review, reviewer = None, "The change is too long for a review by the available models.", ""
    if len(change) <= run.budget:
        approved, review, reviewer, proof = await _review(run, change, "reviewer")
        if approved is False and proof:
            approved, review, reviewer = await _prove(run, change, review, reviewer, proof)
    await run.step("review", {True: f"Code reviewer ({reviewer}) approved", False: f"Code reviewer ({reviewer}) rejected it", None: "Not reviewed"}[approved], review)
    said = {True: "approved", False: "**rejected**"}
    run.seen["review"] = f"{said[approved]} ({reviewer})" if approved is not None else ""
    if approved and SENSITIVE.search("\n".join(line for line in diff.splitlines() if line.startswith("+"))):
        safe, note, by, _ = await _review(run, change, "security")
        await run.step("review", {True: f"Security reviewer ({by}) approved", False: f"Security reviewer ({by}) rejected it", None: "No security review"}[safe], note)
        run.seen["security"] = f"{said[safe]} ({by})" if safe is not None else "**nobody did it**"
        if safe is not True:
            approved, review = safe, note
    if approved is False:
        run.feedback = f"The tests pass, but the review rejected the change:\n{review}"
        await run.rejected("rejected")
        return False
    return await _deliver(run, approved, review, output)


async def _question_own_tests(run: Run, output: str) -> str:
    """The writer's new tests can be wrong as well, and then every repair makes correct code worse. Returns nothing when they are right."""
    texts = {p: (text, run.before.get(p) or "") for p, text in run.after.items() if text and is_test_file(p)}
    code = "\n\n".join(f"=== {p} ===\n{text}" for p, (text, _) in texts.items())
    # Node also reports the group around a failed test.
    failed = [f for f in failed_tests(output) if not re.search(rf"describe\(\s*['\"`]{re.escape(f)}['\"`]", code)]
    is_new = lambda name: any(name in new and name not in old for new, old in texts.values())      # noqa: E731
    if not EXAMINER or not failed or not all(is_new(f.partition("[")[0].rpartition("::")[2]) for f in failed):
        return ""                                    # older tests hold, and a file that does not run is no question of the task
    right = await examiner.confirm(run.text, code, output, failed, run.writer.model.family)
    if right is None or not (wrong := [f for f in failed if f not in right]):
        return ""
    await run.step("analysis", f"{len(wrong)} of the team's own new tests may be wrong", f"The task has no sentence that demands: {', '.join(wrong)}")
    text = ("\n\nThese tests came with the change, and nobody had checked them. A colleague compared them with the task and found no sentence that "
            f"demands what they expect: {', '.join(wrong)}. Work out the expected values again from the words of the task, correct the tests, "
            "and do not bend the code to fit them.")
    return text + "".join(f"\n{name} is right: {reason}" for name, reason in right.items())


async def _try(run: Run, language: str, code: str) -> tuple[bool, str, list[str]]:
    """Run checks that do not belong to the change against it."""
    path = examiner.PATHS[language]
    return await run_checks(run.folder, path, conventions.loaded(run.folder, path, code, run.after), run.watch)


async def _examine(run: Run) -> str:
    """Try the change with checks from somebody who has not seen it. Returns what is wrong with the change, or nothing."""
    if run.specialist == "docs" or run.wish or not (language := examiner.language_of(p for p, text in run.after.items() if text is not None and not is_test_file(p))):
        return ""
    if not run.checks:
        old = {p: run.before[p] if p in run.before else read_text(run.folder, p) for p in dict.fromkeys([*run.before, *run.files])}
        old = {p: text for p, text in old.items() if text is not None}
        given = share({p: len(text) for p, text in old.items()}, run.room())
        project = "\n\n".join(f"=== {p} ===\n{old[p]}" for p, size in given.items() if size == len(old[p]))
        written = await examiner.write_checks(run.text, project or "(no files)", language, run.writer.model.family)
        run.checks = {"code": written[0], "by": written[1], "wrong": []} if written else {"code": ""}
        if not written:
            await run.step("tests", "No independent checks: nobody could write any for this task")
        await run.save()
    code = run.checks["code"]
    if not code:
        return ""
    passed, output, failed = await _try(run, language, code)
    failed = [] if passed else [f for f in failed or [NOT_LOADED] if f not in run.checks["wrong"]]
    run.checks |= {"passed": passed or not failed, "doubt": False}
    if not failed:
        await run.step("tests", "Independent checks passed", code)
        return ""
    provider, _, name = run.checks["by"].partition("/")
    right = await examiner.confirm(run.text, code, output, failed, Model(provider, name).family)
    if right is None:
        await run.step("tests", "Independent checks: nobody could decide about those that failed", f"{', '.join(failed)}\n\n{output[-3000:]}\n\n{code}")
        return ""
    crash = CRASH.search(output) if NOT_LOADED not in failed else None
    if not right and crash and not run.checks.get("crash"):
        run.checks["crash"] = crash[0]                  # once. When it stays, the person who looks at it learns about it
        await run.step("tests", "Independent checks: the change breaks with an error", f"{crash[0]}\n\n{output[-3000:]}\n\n{code}")
        return (f"Colleagues who know only the task tried the change, and it ends with an error that nobody wants: {crash[0]}\n\nThe checks, which may ask for "
                f"too much in other places:\n{code}\n\nTheir output:\n{output[-min(3000, run.budget // 6):]}\n\nFind out why it breaks and correct the code. Do not add this file.")
    run.checks["wrong"] += [f for f in failed if f not in right]
    well = re.search(r"\b(\d+) passed\b|^# pass (\d+)", output, re.M)
    run.checks["doubt"] = not right and len(failed) > max(1, int((well[1] or well[2]) if well else 0))
    if not right:
        await run.step("tests", "Independent checks: what failed is not demanded by the task", f"{', '.join(failed)}\n\n{output[-3000:]}\n\n{code}")
        return ""
    reasons = "\n".join(f"- {name}: {reason}" for name, reason in right.items())
    await run.step("tests", f"Independent checks: {len(right)} failed", f"{reasons}\n\n{output[-3000:]}\n\n{code}")
    return (f"Colleagues who know only the task wrote checks for it. These fail, and the task demands them:\n{reasons}\n\n"
            f"The checks:\n{code}\n\nTheir output:\n{output[-min(3000, run.budget // 6):]}\n\n"
            "Correct the code so that it does what the task says. Do not add this file, but correct your own tests when they expect something else.")


async def _prove(run: Run, change: str, review: str, reviewer: str, proof: str) -> tuple[Optional[bool], str, str]:
    """Run the test with which the reviewer wants to show the mistake. When the change passes it, the claim is wrong, and the reviewer decides again."""
    language = examiner.language_of(p for p, text in run.after.items() if text is not None and not is_test_file(p))
    if not language or not inspect_test_content(proof)[0]:
        return False, review, reviewer
    passed, output, failed = await _try(run, language, proof)
    if not passed and not failed:
        return False, review, reviewer               # the test could not run, which says nothing
    why = "the test that should show the mistake passes with the change"
    if failed:
        provider, _, name = reviewer.partition("/")
        right = await examiner.confirm(run.text, proof, output, failed, Model(provider, name).family)
        if right or right is None:
            reasons = "".join(f"\n- {reason}" for reason in (right or {}).values())
            return False, f"{review}\n\nThis test of the reviewer fails:\n{proof}\n{reasons}\n\nIts output:\n{output[-1500:]}", reviewer
        why = "the test that should show the mistake demands something that the task does not say"
    await run.step("review", f"Code reviewer ({reviewer}) had a doubt, but {why}", f"{review}\n\n{proof}")
    again = await _review(run, f"{change}\n\nA colleague wanted to reject this change:\n{review}\n\nBut {why}:\n{proof}\n\n"
                          "So that reason is refuted. Reject the change only for another mistake.", "reviewer")
    return again[:3]


async def _review(run: Run, change: str, role: str) -> tuple[Optional[bool], str, str, str]:
    """When every reviewer is out of quota, the finished change waits a while for one. After that a person decides."""
    try:
        return await review_change(run.text, change, run.writer.model.family, role)
    except NoModelAvailable as e:
        if e.temporary and run.waits < MAX_WAITS:
            run.waits += 1
            await run.save()
            raise
        return None, f"No independent review: {e}", "", ""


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


async def _analyse(run: Run, diff: str) -> str:
    """A second pair of eyes on a failure. Without one the fixer works from the test output alone."""
    try:
        reply = await call_llm([
            {"role": "system", "content": ANALYST_PROMPT},
            {"role": "user", "content": f"{run.text}\n\nThe change:\n{diff[:20_000]}\n\n{run.feedback}{run.own_tests()}"},
        ], role="analyst", avoid_family=run.writer.model.family)
    except NoModelAvailable:
        return ""
    await run.step("analysis", f"Bug analyst ({reply.model.id}) looked for the cause", reply.text)
    return f"\n\nAnalysis by a colleague:\n{reply.text}"


IDLE_TESTS = ("\n\nThe change already has tests, but they also pass without it, so they show nothing. Write one that fails on the old code and passes "
              "with the change: call what is new, or what was wrong before.")


UNREACHED_TESTS = ("\n\nThe change already has tests, but most of the new lines never run in them. Write tests that reach the lines below. Work out every "
                   "expected value from the words of the task, and not from the code, because the code may be wrong:\n")


async def _add_tests(run: Run, diff: str, writer_family: str, note: str = "") -> None:
    """The test engineer steps in when the developer delivered no tests. A failure here does not stop the task."""
    messages = [
        {"role": "system", "content": f"{WORKER_PROMPT}\n\n{team.ROLES['tester'].advice}"},
        {"role": "user", "content": f"{run.text}\n\nThe change:\n{diff[:20_000]}\n\nFiles:\n{run.show_files(run.room(diff[:20_000]), run.text)}{note}"},
    ]
    try:
        try:
            reply = await call_llm(messages, role="tester", avoid_family=writer_family)
        except NoModelAvailable:
            reply = await call_llm(messages, role="tester")          # tests by the same family are better than none
        changes = [c for c in parse_changes(reply.text, reply.finished) if is_test_file(c.path) and not c.delete]
        if not changes:
            raise ValueError("The answer contains no test file.")
        for change in changes:
            run.before.setdefault(change.path, read_text(run.folder, change.path))
        written = apply_changes(run.folder, changes, run.shown, run.before, run.partly, run.tidy)
    except (NoModelAvailable, ValueError) as e:
        await run.step("problem", "The test engineer delivered nothing usable", str(e))
        return
    run.after |= written
    run.files = list(dict.fromkeys([*written, *run.files]))
    await remember_files(run.task.id, run.claim, written)
    await run.step("code", f"Test engineer ({reply.model.id}) added tests", make_diff(run.before, written))


# ---- Delivering ----

async def _deliver(run: Run, approved: Optional[bool], review: str, output: str) -> bool:
    """Bring a good version to GitHub, then merge it or ask a person. False when that shows something the team can still repair."""
    more, ask = run.attempt < MAX_ATTEMPTS, run.human_reasons()
    if run.checks.get("doubt"):
        ask.append("most of the independent checks fail, although a colleague thinks that the checks are wrong")
    elif not run.checks.get("passed") and examiner.language_of(p for p, text in run.after.items() if text is not None) and \
            (run.seen.get("idle") or not any(is_test_file(p) for p in run.after)):
        ask.append("nothing tests what it does")
    if run.seen.get("unsteady"):
        ask.append("an older test passes only sometimes, so nobody can say whether the change is the reason")
    if approved is None:
        ask.append(f"no second model reviewed it ({review})")
    if not await settings.get("auto_merge"):
        ask.append("automatic merging is off")
    said = lambda: "The tests passed." if not ask else f"Please look at it first: {'; '.join(ask)}."
    told = ""

    # Somebody may push to the default branch during the tests and the checks. What gets merged has to be what was tested.
    for move in range(MAX_MOVES + 1):
        try:
            moved = await run.git.rebase_on_base()
        except Conflict as e:
            if more:
                await _write_again_on_newer_code(run, str(e))
                return False
            moved = None
            ask.append(str(e))
        if move and not moved:
            if not ask and await _merge(run, ask):
                await run.finish(TaskStatus.DONE, f"Merged as PR #{run.pr[0]}: tested and reviewed.\n\n{output}", "Merged")
                return True
            if ask:
                break
            continue                     # the default branch moved in this very moment
        if moved:
            await run.look_at_changes()
            if not run.usable:
                raise run.nothing_left()
            passed, output = await verify_and_run_task_tests(run.folder, run.after)
            await run.step("tests", f"Tests {'passed' if passed else 'failed'} on top of newer changes", output)
            run.seen["tests"] = (passed, output)
            if not passed:
                if more:
                    run.feedback = f"The default branch changed in the meantime, and together with that the tests fail:\n{output[-min(6000, run.budget // 4):]}"
                    run.feedback += await _analyse(run, make_diff(run.before, run.after))
                    return False
                ask.append("its tests fail together with newer changes on the default branch")
        told = said()
        await run.publish(told)
        if not await _look_at_checks(run, ask, more):
            return False
        await run.rate("passed")
        if ask:
            break
    else:
        ask.append("the default branch keeps changing")

    if said() != told:
        await run.publish(said())
    await run.finish(TaskStatus.PENDING, f"PR #{run.pr[0]} is ready for you, because {'; '.join(ask)}.", "Waiting for you")
    await send_sentinel_alert("review", f"Task #{run.task.id} needs you", f"{run.pr[1]}\n\n{'; '.join(ask)}")
    return True


merging: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()       # repository -> one merge at a time


async def _merge(run: Run, ask: list[str]) -> bool:
    """Merge what was tested. False when the default branch moved in this very moment, or when a person has to decide: then `ask` says why."""
    # Tests, reviews and checks take minutes. Whatever a person did in the meantime counts more.
    if not await settings.get("auto_merge"):
        ask.append("automatic merging is off")
        return False
    # Two changes that pass alone can still break each other. So one is merged after the other, and the second is tested again.
    async with merging.setdefault(run.git.repo_url.lower(), asyncio.Lock()):
        run.check(await run.git.get_pr(run.pr[0]))
        if await progress.unread(run.task.id, await run.git.get_feedback(run.pr[0])):
            ask.append("somebody reviewed it on GitHub in the meantime")
            return False
        if await run.git.is_behind():
            return False
        await keep_claim(run.task.id, run.claim)
        try:
            await run.git.merge_pr(run.pr[0], f"Task #{run.task.id}: {run.task.title}", run.pushed, run.issue)
        except (Conflict, Moved):
            return False
        except MergeRefused as e:
            ask.append(str(e))
            return False
    return True


async def _write_again_on_newer_code(run: Run, reason: str) -> None:
    """Somebody changed the same lines. The change is made again on the newest code, with the old version as a model."""
    diff, open_problem = make_diff(run.before, run.after), run.feedback
    await run.git.create_branch(run.branch)
    run.files = list(dict.fromkeys([*run.after, *run.files]))
    run.before, run.after, run.usable, run.judged = {}, {}, False, True
    run.failed.clear()                 # on newer code the same lines can work
    await run.describe()
    run.feedback = ("Somebody changed the same lines on the default branch in the meantime. The files are the newest ones now, without this change. "
                    f"Make the change again, so that both work together. This was it:\n{diff[:max(4000, run.budget // 3)]}")
    if open_problem:
        run.feedback += f"\n\nIt was not finished yet:\n{open_problem}"
    await run.step("problem", "Somebody changed the same lines, so the team makes the change again on the newest code", reason)


async def _look_at_checks(run: Run, ask: list[str], more: bool) -> bool:
    """Whatever GitHub's checks say against a merge is added to `ask`. False when the team can repair it."""
    checks = await _wait_for_checks(run)
    if checks.state == "failed":
        # A check that fails without this change as well is not something the change can repair.
        try:
            before = await run.git.get_checks((await run.git.changed_files())[0])
        except (GitHubError, Unreachable):
            before = Checks()
        mine = [f for f in checks.failed if f["name"] not in {b["name"] for b in before.failed}]
        if more and any(f["conclusion"] in ("failure", "timed_out") for f in mine):
            reason = await run.git.explain_checks(Checks("failed", mine, len(mine)))
            await run.step("checks", f"GitHub's checks failed: {checks.names}", reason)
            run.feedback = f"The tests passed here, but GitHub's own checks failed:\n{reason}"
            await run.rejected("tests_failed")
            return False
        await run.step("checks", f"GitHub's checks failed: {checks.names}")
        if mine:
            await run.rate("tests_failed")
        ask.append(f"GitHub's check failed: {checks.names}{'' if mine else '. It fails without this change as well'}")
    elif checks.state == "running":
        ask.append(f"GitHub's checks were not finished after {CHECKS_MINUTES} minutes")
    elif checks.state == "hidden":
        ask.append("the GitHub token may not see whether the checks of the repository passed. Allow it to read Actions")
    elif checks.state == "passed":
        await run.step("checks", f"GitHub's checks passed ({checks.count})")
    return True


async def _wait_for_checks(run: Run) -> Checks:
    """The word of GitHub's own checks counts as much as the tests here. They start on their own when the pull request is there."""
    expected, start, last, told = run.expects_checks(), time.monotonic(), None, False
    until = min(start + CHECKS_MINUTES * 60, run.ends - 120)
    while True:
        try:
            checks = await run.git.get_checks(run.pushed)
        except (GitHubError, Unreachable) as e:
            print(f"Swarm: task #{run.task.id}: GitHub did not say how the checks are: {e}")
            checks = Checks("running")       # it usually answers the next time
        if checks.state == "hidden" and not expected:
            return Checks()
        if checks.state in ("failed", "hidden"):
            return checks
        # The same result twice: a check that starts only after another one had the time to appear.
        if checks.state == "passed" and last == checks:
            return checks
        if checks.state == "none" and time.monotonic() - start >= FIRST_CHECK_SECONDS[expected]:
            return checks
        if time.monotonic() >= until:
            return Checks("running", [], checks.count)
        if checks.state == "running" and not told:
            told = True
            await run.step("checks", "Waiting for GitHub's checks")
        last = checks
        await asyncio.sleep(CHECKS_PAUSE)


async def _give_up(run: Run) -> None:
    if not run.usable and run.dropped[1]:       # the fresh start brought nothing, and the version before it is still a starting point
        write_files(run.folder, run.dropped[1])
        await run.git.commit_changes(f"Task #{run.task.id}: {run.task.title}")
        (run.before, run.after), run.usable = run.dropped, True
    reason = "\n\n".join(filter(None, (run.feedback, run.slip and f"The last answer could not be used: {run.slip}")))
    if run.keep and not run.pushed:
        # Asking for a change must never leave somebody with less than they had.
        await run.finish(TaskStatus.PENDING, f"The team could not do what you asked for in {MAX_ATTEMPTS} attempts, so the pull request still has the version from before.\n\n{reason}",
                         "Waiting for you", go_on=True)
    elif run.usable:
        await run.publish("**Not ready:** the swarm could not finish this. The last version is here as a starting point.")
        await run.finish(TaskStatus.TESTS_FAILED, f"Not merged after {MAX_ATTEMPTS} attempts. PR #{run.pr[0]} has the last version.\n\n{reason}")
    else:
        await run.finish(TaskStatus.FAILED, f"No usable change after {MAX_ATTEMPTS} attempts.\n\n{reason}")
    await send_sentinel_alert("critical", f"Task #{run.task.id} was not finished", reason)

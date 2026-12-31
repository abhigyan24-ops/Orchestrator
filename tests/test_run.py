"""Whole swarm runs: real git, real tests and a real database. Only the models' answers and the GitHub API are played."""
import asyncio
import json
from pathlib import Path

import pytest

from core import events, pm_llm, progress, sentinel, settings, swarm, task_manager, workers
from core.edits import apply_changes, parse_changes
from core.git_agent import Checks, GitHubError, MergeRefused, Unreachable
from core.models import TaskStatus
from core.pm_llm import NoModelAvailable, Reply
from core.router import Model, Provider, router
from tests.local_github import URL, LocalGitHub, git, make_remote, push_files

FILES = {
    "app.py": "def add(a, b):\n    return a + b\n",
    "tests/test_app.py": "from app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
}


def change(body, expected=6):
    return (
        "I add a function.\n```python app.py\n<<<<<<< SEARCH\n    return a + b\n=======\n    return a + b\n\n\n"
        f"def mul(a, b):\n    return {body}\n>>>>>>> REPLACE\n```\n"
        f"```python tests/test_mul.py\nfrom app import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == {expected}\n```"
    )


GOOD, BAD = change("a * b"), change("a + b")
FIX = "```python app.py\n<<<<<<< SEARCH\ndef mul(a, b):\n    return a + b\n=======\ndef mul(a, b):\n    return a * b\n>>>>>>> REPLACE\n```"
BRANCH = "swarm/task-1-add-mul"
YES, NO = '{"status": "APPROVED", "feedback": "fine"}', '{"status": "REJECTED", "feedback": "use a constant"}'


class Models:
    """Plays the models: developers answer in order, the reviewer too."""

    def __init__(self, developer, reviewer, tester=(), security=()):
        self.answers = {"developer": list(developer), "reviewer": list(reviewer), "tester": list(tester), "security": list(security)}
        self.prompts = {key: [] for key in (*self.answers, "analyst")}
        self.options, self.roles = [], []

    async def __call__(self, messages, role, **options):
        self.roles.append(role)
        if role in ("backend", "frontend", "docs", "fixer"):
            role = "developer"
        self.prompts[role].append(messages[-1]["content"])
        self.options.append((role, options))
        if role == "analyst":
            return Reply("It adds instead of multiplying.", Model("test", "deepseek-1"))
        reply = self.answers[role].pop(0) if self.answers[role] else None
        if reply is None:
            raise NoModelAvailable("nobody", temporary=False)
        if callable(reply):
            reply = await reply()
        return Reply(reply, Model("test", "glm-1" if role == "developer" else "gemini-1"))


@pytest.fixture
def bench(tmp_path, monkeypatch, db_pool):
    remote = make_remote(tmp_path, FILES)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setattr(swarm, "GitAgent", LocalGitHub)
    monkeypatch.setattr(workers, "GitAgent", LocalGitHub)
    monkeypatch.setattr(LocalGitHub, "pulls", {})
    monkeypatch.setattr(LocalGitHub, "bare", remote)
    monkeypatch.setattr(LocalGitHub, "checks", [])
    monkeypatch.setattr(LocalGitHub, "feedback", [])
    monkeypatch.setattr(swarm, "CHECKS_PAUSE", 0)
    monkeypatch.setattr(swarm, "FIRST_CHECK_SECONDS", (0, 0))
    monkeypatch.setattr(swarm, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr(swarm, "MAX_SLIPS", 0)
    monkeypatch.setattr(router, "_loaded_at", float("inf"))
    monkeypatch.setattr(router, "providers", {"test": Provider("test", "Test", (), (), "", models=[Model("test", "glm-1")])})
    monkeypatch.setattr(router, "_resting", {})
    monkeypatch.setattr(router, "prompt_budget", lambda: 20_000)

    async def alert(*args):
        pass

    monkeypatch.setattr(swarm, "send_sentinel_alert", alert)

    class Bench:
        folder, bare = tmp_path, remote

        def play(self, developer, reviewer=(YES, YES), **more):
            self.models = Models(developer, reviewer, **more)
            monkeypatch.setattr(swarm, "call_llm", self.models)
            monkeypatch.setattr(sentinel, "call_llm", self.models)

        async def run(self, category="backend", **fields):
            fields = {"description": "Add mul(a, b) that multiplies.", "repo_url": URL} | fields
            task = await task_manager.add_task("p", "Add mul", category, **fields)
            claimed = await task_manager.claim_for_swarm()
            assert claimed and claimed[0] == task.id
            await swarm.execute_task_with_swarm(*claimed)
            return await task_manager.get_task(task.id)

        async def go_on(self, task_id):
            """What the watchdog and the next free worker do."""
            await task_manager.retry_waiting_tasks("p")
            claimed = await task_manager.claim_for_swarm()
            assert claimed and claimed[0] == task_id
            await swarm.execute_task_with_swarm(*claimed)
            return await task_manager.get_task(task_id)

        def show(self, path, ref="main"):
            return git("show", f"{ref}:{path}", cwd=remote)

        def push_to_the_pull_request(self):
            """What a colleague would do who works on the team's branch."""
            work = tmp_path / f"colleague{len(list(tmp_path.glob('colleague*')))}"
            git("clone", "-b", BRANCH, str(remote), str(work), cwd=tmp_path)
            (work / "notes.py").write_text("n = 1\n", newline="\n")
            for args in (["add", "-A"], ["-c", "user.name=c", "-c", "user.email=c@example.com", "commit", "-m", "note"], ["push", "origin", BRANCH]):
                git(*args, cwd=work)

    return Bench()


async def no_quota():
    raise NoModelAvailable("limit", temporary=True)


async def kinds(task_id):
    from core import events
    return [e["kind"] for e in await events.history(task_id)]


@pytest.mark.asyncio
async def test_a_change_is_read_written_tested_reviewed_and_merged(bench):
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.DONE, task.result_summary
    assert "def add" in bench.show("app.py") and "return a * b" in bench.show("app.py")
    assert "def add(a, b)" in bench.models.prompts["developer"][0]          # the developer saw the code
    review = bench.models.prompts["reviewer"][0]
    assert "+def mul" in review and "Add mul(a, b)" in review               # the reviewer saw the change and the task
    assert dict(bench.models.options)["reviewer"]["avoid_family"] == "glm"
    assert task.files == ["app.py", "tests/test_mul.py"]
    assert await kinds(task.id) == ["status", "status", "tests", "read", "code", "tests", "review", "pr", "status"]


@pytest.mark.asyncio
@pytest.mark.parametrize("developer,reviewer,status,merged,retries", [
    ([BAD, FIX], [YES], "done", True, 1),
    ([BAD, "```python app.py\nx = 1\n```"], [YES], "tests_failed", False, 1),
    ([GOOD, FIX], [NO], "tests_failed", False, 1),
    ([GOOD], [None], "pending", False, 0),
    (["No code here.", "Still none."], [], "failed", False, 1),
    (["```python ../../evil.py\nx = 1\n```"] * 2, [], "failed", False, 1),
])
async def test_only_tested_and_reviewed_code_is_merged(bench, developer, reviewer, status, merged, retries):
    bench.play(developer, reviewer)
    task = await bench.run()
    assert (task.status.value, task.retry_count) == (status, retries), task.result_summary
    assert ("mul" in bench.show("app.py")) == merged
    assert bool(task.pr_url) == (status != "failed")


@pytest.mark.asyncio
async def test_a_retry_repairs_the_last_version_and_another_model_goes_first(bench):
    bench.play([BAD, FIX])
    await bench.run()
    second = bench.models.prompts["developer"][1]
    assert "def mul(a, b):\n    return a + b" in second and "assert mul(2, 3) == 6" in second
    assert "It adds instead of multiplying." in second
    assert bench.models.roles == ["backend", "analyst", "fixer", "reviewer"]
    assert [o for role, o in bench.models.options if role == "developer"][1]["last"] == ("test/glm-1",)


@pytest.mark.asyncio
async def test_easy_tasks_start_with_a_small_model(bench):
    bench.play([BAD, FIX])
    await bench.run(complexity_score=1)
    assert [o["light"] for role, o in bench.models.options if role == "developer"] == [True, False]


@pytest.mark.asyncio
async def test_work_of_other_people_is_kept_and_tested_again(bench):
    async def somebody_pushes():
        push_files(bench.folder, bench.bare, {"other.py": "x = 1\n"}, "other")
        return YES

    bench.play([GOOD], [somebody_pushes])
    task = await bench.run()
    assert task.status == TaskStatus.DONE, task.result_summary
    assert bench.show("other.py") == "x = 1" and "mul" in bench.show("app.py")
    assert (await kinds(task.id)).count("tests") == 3


@pytest.mark.asyncio
async def test_after_a_conflict_the_change_is_made_again_on_the_newest_code(bench):
    async def somebody_pushes():
        push_files(bench.folder, bench.bare, {"app.py": "def add(a, b):\n    return b + a\n"}, "other")
        return YES

    bench.play([GOOD, GOOD.replace("return a + b", "return b + a")], [somebody_pushes, YES])
    task = await bench.run()
    assert task.status == TaskStatus.DONE, task.result_summary
    assert "return b + a" in bench.show("app.py") and "return a * b" in bench.show("app.py")
    again = bench.models.prompts["developer"][1]
    assert "=== app.py ===\ndef add(a, b):\n    return b + a" in again and "+def mul(a, b):" in again      # the newest file, and the old change


@pytest.mark.asyncio
async def test_a_conflict_after_the_last_attempt_goes_to_a_person(bench, monkeypatch):
    async def somebody_pushes():
        push_files(bench.folder, bench.bare, {"app.py": "def add(a, b):\n    return b + a\n"}, "other")
        return YES

    monkeypatch.setattr(swarm, "MAX_ATTEMPTS", 1)
    bench.play([GOOD], [somebody_pushes])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and "conflicts" in task.result_summary
    assert "mul" not in bench.show("app.py")


# ---- Work that was interrupted ----

@pytest.mark.asyncio
async def test_a_repair_that_ran_out_of_quota_goes_on_with_the_last_version(bench):
    bench.play([BAD, no_quota, FIX])
    task = await bench.run()
    assert task.status == TaskStatus.WAITING_QUOTA
    push_files(bench.folder, bench.bare, {"other.py": "x = 1\n"}, "other")        # the default branch moves in the meantime
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.DONE, task.result_summary
    assert bench.models.roles == ["backend", "analyst", "fixer", "fixer", "reviewer"]        # nothing was written or analysed twice
    last = bench.models.prompts["developer"][2]
    assert "def mul(a, b):\n    return a + b" in last and "It adds instead of multiplying." in last
    assert bench.show("other.py") == "x = 1" and "return a * b" in bench.show("app.py")
    assert await progress.load(task.id) == {}


@pytest.mark.asyncio
async def test_a_waiting_task_stays_away_until_there_is_quota(bench):
    bench.play([no_quota, GOOD])
    task = await bench.run()
    router.rest("test/glm-1", 600, "limit")
    assert await task_manager.retry_waiting_tasks("p") == 0 and (await task_manager.get_task(task.id)).status == TaskStatus.WAITING_QUOTA
    router.rest("test/glm-1", 0, "")
    assert (await bench.go_on(task.id)).status == TaskStatus.DONE


@pytest.mark.asyncio
async def test_a_finished_change_that_conflicts_later_gets_one_more_attempt(bench, monkeypatch):
    monkeypatch.setattr(swarm, "MAX_ATTEMPTS", 1)
    bench.play([GOOD, GOOD.replace("return a + b", "return b + a")], [no_quota, YES])
    task = await bench.run()
    push_files(bench.folder, bench.bare, {"app.py": "def add(a, b):\n    return b + a\n"}, "other")
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.DONE, task.result_summary
    assert bench.models.roles == ["backend", "reviewer", "backend", "reviewer"]


@pytest.mark.asyncio
async def test_a_finished_change_waits_for_a_reviewer_with_quota(bench):
    bench.play([GOOD], [no_quota, YES])
    task = await bench.run()
    assert task.status == TaskStatus.WAITING_QUOTA
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.DONE, task.result_summary
    assert bench.models.roles == ["backend", "reviewer", "reviewer"]


@pytest.mark.asyncio
async def test_when_no_reviewer_ever_has_quota_a_person_decides(bench, monkeypatch):
    monkeypatch.setattr(swarm, "MAX_WAITS", 1)
    bench.play([GOOD], [no_quota, no_quota])
    task = await bench.run()
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING and "no second model reviewed it" in task.result_summary


@pytest.mark.asyncio
async def test_saved_work_that_conflicts_is_made_again(bench):
    bench.play([BAD, no_quota, GOOD.replace("return a + b", "return b + a")])
    task = await bench.run()
    push_files(bench.folder, bench.bare, {"app.py": "def add(a, b):\n    return b + a\n"}, "other")
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.DONE, task.result_summary
    assert bench.models.roles == ["backend", "analyst", "fixer", "backend", "reviewer"]
    again = bench.models.prompts["developer"][2]
    assert "return b + a" in again and "+    return a + b" in again and "It adds instead of multiplying." in again


@pytest.mark.asyncio
async def test_broken_saved_work_does_not_stop_the_task(bench):
    bench.play([no_quota, GOOD])
    task = await bench.run()
    async with task_manager.transaction() as c:
        await progress.put(task.id, {"files": {"../../evil": "x"}, "base": "none"}, c)
    assert (await bench.go_on(task.id)).status == TaskStatus.DONE


@pytest.mark.asyncio
async def test_a_failed_push_does_not_throw_the_work_away(bench, monkeypatch):
    real = LocalGitHub.push_branch

    async def broken(self, branch, known=""):
        raise RuntimeError("git push failed: the connection was reset")

    monkeypatch.setattr(LocalGitHub, "push_branch", broken)
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.FAILED
    monkeypatch.setattr(LocalGitHub, "push_branch", real)
    await task_manager.retry_task(task.id)
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.DONE, task.result_summary
    assert bench.models.roles.count("backend") == 1


@pytest.mark.asyncio
async def test_a_developer_knows_what_the_colleagues_do(bench):
    request = {"description": "Add mul and describe it.", "repo_url": URL}
    for title, status, fields in [
        ("Describe mul", "pending", {"files": ["README.md", "app.py"], "brief": "Write about it."} | request),
        ("Add div", "cancelled", {"brief": "Add div."} | request),
        ("Another request", "pending", {"brief": "Add sub.", "description": "Add sub.", "repo_url": URL}),
    ]:
        await task_manager.update_task_status((await task_manager.add_task("p", title, "docs", **fields)).id, status)
    bench.play([GOOD])
    task = await bench.run(brief="Add mul(a, b).", files=["app.py"], **request)
    assert task.status == TaskStatus.DONE, task.result_summary
    text = bench.models.prompts["developer"][0]
    assert "Add mul and describe it." in text and "Leave all of this to them:\n- Describe mul (README.md)\n" in text
    assert "Add div" not in text and "Another request" not in text
    assert text.endswith("for example ```py app.py")


@pytest.mark.asyncio
async def test_a_single_task_has_no_colleagues(bench):
    bench.play([GOOD])
    await bench.run(brief="Add mul(a, b).")
    text = bench.models.prompts["developer"][0]
    assert "Add mul(a, b) that multiplies." in text and "Colleagues" not in text


@pytest.mark.asyncio
async def test_the_reason_of_a_failure_survives_an_unusable_answer(bench, monkeypatch):
    monkeypatch.setattr(swarm, "MAX_ATTEMPTS", 3)
    bench.play([BAD, "I would multiply.", FIX])
    task = await bench.run()
    assert task.status == TaskStatus.DONE, task.result_summary
    last = bench.models.prompts["developer"][2]
    assert "It adds instead of multiplying." in last and "The answer has no code block" in last


@pytest.mark.asyncio
async def test_the_first_answers_that_nobody_can_read_are_not_attempts(bench, monkeypatch):
    monkeypatch.setattr(swarm, "MAX_SLIPS", 2)
    bench.play(["<tool_call>Read app.py</tool_call>", BAD, "I would multiply.", FIX])
    task = await bench.run()
    assert task.status == TaskStatus.DONE and task.retry_count == 1, task.result_summary
    bench.play(["Nothing."] * 9)
    task = await bench.run()
    assert task.status == TaskStatus.FAILED and len(bench.models.answers["developer"]) == 5, "2 slips and 2 attempts, and then it is over"


@pytest.mark.asyncio
async def test_after_repairs_that_do_not_work_the_last_attempt_starts_again(bench, monkeypatch):
    monkeypatch.setattr(swarm, "MAX_ATTEMPTS", 3)
    monkeypatch.setattr(swarm, "FRESH_START", 3)
    bench.play([BAD, change("a - b").replace("    return a + b\n=======\n    return a + b", "def mul(a, b):\n    return a + b\n=======", 1), GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.DONE and task.retry_count == 2, task.result_summary
    last = bench.models.prompts["developer"][2]
    assert "start again from the original files" in last and "def mul" not in last.split("Files:")[1].split("Colleagues tried")[0]
    assert "return a * b" in bench.show("app.py") and "a - b" not in bench.show("app.py")


@pytest.mark.asyncio
async def test_a_fresh_start_that_brings_nothing_keeps_the_version_before(bench, monkeypatch):
    monkeypatch.setattr(swarm, "FRESH_START", 2)
    bench.play([BAD, "I give up."])
    task = await bench.run()
    assert task.status == TaskStatus.TESTS_FAILED and task.pr_url, task.result_summary
    assert "def mul" in bench.show("app.py", BRANCH)


@pytest.mark.asyncio
async def test_a_doubt_of_the_reviewer_is_no_reason_to_start_again(bench, monkeypatch):
    monkeypatch.setattr(swarm, "FRESH_START", 2)
    bench.play([GOOD, FIX.replace("a + b", "a * b", 1).replace("return a * b\n>>>", "return b * a\n>>>")], [NO, YES])
    task = await bench.run()
    assert task.status == TaskStatus.DONE, task.result_summary
    assert "return b * a" in bench.show("app.py")


@pytest.mark.asyncio
async def test_slips_are_remembered_during_a_pause(bench, monkeypatch):
    monkeypatch.setattr(swarm, "MAX_SLIPS", 2)
    monkeypatch.setattr(router, "can_go_on", lambda number: True)
    bench.play(["Nothing.", "Nothing.", no_quota, "Nothing.", "Nothing.", GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.WAITING_QUOTA
    assert (await bench.go_on(task.id)).status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_a_repair_does_not_change_how_a_file_is_loaded(bench):
    push_files(bench.folder, bench.bare, {"lib/a.js": "module.exports = { a: 1 };\n"}, "lib")
    new = "```js lib/a.js\nexport const a = 2;\n```\n```js tests/a.test.js\nimport { a } from '../lib/a.js';\ntest('a', () => { if (a !== 2) throw 1; });\n```"
    old = "```js lib/a.js\nmodule.exports = { a: 2 };\n```\n```js tests/a.test.js\nconst assert = require('assert');\nconst { a } = require('../lib/a.js');\ntest('a', () => assert.equal(a, 2));\n```"
    bench.play([new, old])
    task = await bench.run(description="Make a two")
    assert "ES module" in bench.models.prompts["developer"][1]
    assert task.status == TaskStatus.DONE, task.result_summary
    assert bench.show("tests/a.test.js").startswith("const { test } = require('node:test');")


# ---- What a person wants to be different ----

SQUARE = ("```python app.py\n<<<<<<< SEARCH\ndef mul(a, b):\n=======\ndef square(a):\n    return mul(a, a)\n\n\ndef mul(a, b):\n>>>>>>> REPLACE\n```\n"
          "```python tests/test_square.py\nfrom app import square\n\n\ndef test_square():\n    assert square(3) == 9\n```")


@pytest.mark.asyncio
async def test_a_person_can_ask_for_a_change_and_the_pull_request_stays(bench):
    await settings.put("auto_merge", False)
    bench.play([GOOD, SQUARE])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING
    # Somebody pushes to the pull request as well. That must not get lost.
    push = BRANCH
    bench.push_to_the_pull_request()

    await settings.put("auto_merge", True)
    await task_manager.ask_for_change(task.id, [(None, "Also add square(a).")])
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING and "you asked for a change" in task.result_summary     # they want to see it, whatever the switch says
    assert list(LocalGitHub.pulls) == [1] and "Also add square(a)." in LocalGitHub.pulls[1]["body"]
    assert "def square" in bench.show("app.py", push) and "return a * b" in bench.show("app.py", push) and bench.show("notes.py", push) == "n = 1"
    asked = bench.models.prompts["developer"][1]
    assert "wants something to be different:\nAlso add square(a)." in asked and "def mul(a, b):\n    return a * b" in asked
    assert "- Also add square(a)." in bench.models.prompts["reviewer"][1] and bench.models.roles == ["backend", "reviewer", "fixer", "reviewer"]
    assert "mul" not in bench.show("app.py")


@pytest.mark.asyncio
async def test_a_wish_without_a_pull_request_starts_from_the_beginning(bench):
    bench.play(["Nothing.", "Nothing.", GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.FAILED and not task.pr_url
    await task_manager.ask_for_change(task.id, [(None, "Use the operator *.")])
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING and task.pr_url
    assert "- Use the operator *." in bench.models.prompts["developer"][2]


@pytest.mark.asyncio
async def test_a_wish_after_the_branch_was_deleted(bench):
    await settings.put("auto_merge", False)
    bench.play([GOOD, GOOD])
    task = await bench.run()
    git("branch", "-D", LocalGitHub.pulls[1]["branch"], cwd=bench.bare)
    await task_manager.ask_for_change(task.id, [(None, "Again, please.")])
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING, task.result_summary
    assert bench.models.roles == ["backend", "reviewer", "backend", "reviewer"]


@pytest.mark.asyncio
async def test_a_review_on_github_sends_the_task_back_once(bench):
    await settings.put("auto_merge", False)
    bench.play([GOOD, SQUARE])
    task = await bench.run()
    LocalGitHub.feedback.append(("review 7", "Also add square(a)."))
    await workers.sync_pull_requests()
    assert (await task_manager.get_task(task.id)).status == TaskStatus.READY
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING and "def square" in bench.show("app.py", LocalGitHub.pulls[1]["branch"])
    await workers.sync_pull_requests()        # the same review is still there
    assert (await task_manager.get_task(task.id)).status == TaskStatus.PENDING


@pytest.mark.asyncio
async def test_what_people_corrected_reaches_the_next_developer(bench):
    bench.play(["Nothing.", "Nothing."])
    task = await bench.run()
    await task_manager.ask_for_change(task.id, [(None, "Never use floats for money.")])
    await task_manager.cancel_task(task.id)
    with pytest.raises(ValueError):
        await task_manager.ask_for_change(task.id, [(None, "Too late.")])
    push_files(bench.folder, bench.bare, {"AGENTS.md": "Names of functions are short.\n"}, "guide")
    bench.play([GOOD])
    assert (await bench.run()).status == TaskStatus.DONE
    assert "Never use floats for money." in bench.models.prompts["developer"][0] and "(AGENTS.md)\nNames of functions" in bench.models.prompts["developer"][0]
    assert "floats" not in bench.models.prompts["reviewer"][0]


@pytest.mark.asyncio
async def test_a_change_that_fails_leaves_the_good_version_alone(bench):
    await settings.put("auto_merge", False)
    bench.play([GOOD, FIX.replace("return a + b", "return a * b").replace("    return a * b\n>>>", "    return a - b\n>>>"), "Nothing."])
    task = await bench.run()
    good = LocalGitHub.pulls[1]["sha"]
    await task_manager.ask_for_change(task.id, [(None, "Make it faster.")])
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING and "still has the version from before" in task.result_summary
    assert git("rev-parse", LocalGitHub.pulls[1]["branch"], cwd=bench.bare) == good


@pytest.mark.asyncio
async def test_a_push_during_the_work_is_not_overwritten(bench):
    await settings.put("auto_merge", False)
    branch = BRANCH

    async def somebody_pushes():
        bench.push_to_the_pull_request()
        return YES

    bench.play([GOOD, SQUARE, SQUARE], [YES, somebody_pushes, YES])
    task = await bench.run()
    await task_manager.ask_for_change(task.id, [(None, "Also add square(a).")])
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING and "Somebody pushed" in task.result_summary and bench.show("notes.py", branch) == "n = 1"
    await task_manager.retry_task(task.id)
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING and bench.show("notes.py", branch) == "n = 1" and "def square" in bench.show("app.py", branch)


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", [True, False])
async def test_a_merge_that_conflicts_is_brought_onto_the_newest_code(bench, conflict):
    await settings.put("auto_merge", False)
    bench.play([GOOD, GOOD.replace("return a + b", "return b + a")])
    task = await bench.run()
    push_files(bench.folder, bench.bare, {"app.py": "def add(a, b):\n    return b + a\n"} if conflict else {"other.py": "x = 1\n"}, "other")
    await settings.put("auto_merge", True)
    await task_manager.make_it_fit(task.id)
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.DONE, task.result_summary
    assert "return a * b" in bench.show("app.py") and ("return b + a" in bench.show("app.py")) == conflict
    assert bench.models.roles == ["backend", "reviewer", *(["backend"] if conflict else []), "reviewer"]     # what fits is only tested and reviewed again
    assert dict(bench.models.options)["reviewer"]["avoid_family"] == "glm" and list(LocalGitHub.pulls) == [1]


@pytest.mark.asyncio
async def test_a_push_to_main_during_the_checks_is_tested_as_well(bench, monkeypatch):
    real, pushed = LocalGitHub.get_checks, []

    async def slow(self, sha):
        if not pushed:
            pushed.append(1)
            push_files(bench.folder, bench.bare, {"other.py": "x = 1\n"}, "other")
        return await real(self, sha)

    monkeypatch.setattr(LocalGitHub, "get_checks", slow)
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.DONE, task.result_summary
    assert await kinds(task.id) == ["status", "status", "tests", "read", "code", "tests", "review", "pr", "tests", "pr", "status"]
    assert bench.show("other.py") == "x = 1" and "return a * b" in bench.show("app.py")


# ---- What people do on GitHub during a run counts more ----

@pytest.mark.asyncio
@pytest.mark.parametrize("what,status,text", [("merge", "done", "was merged on GitHub"), ("close", "cancelled", "was closed on GitHub"), ("push", "pending", "Somebody pushed")])
async def test_a_person_is_faster_than_the_team(bench, monkeypatch, what, status, text):
    real = LocalGitHub.get_checks

    async def meanwhile(self, sha):
        if what == "push":
            bench.push_to_the_pull_request()
        else:
            LocalGitHub.pulls[1] |= {"merged": what == "merge", "state": "closed"}
        monkeypatch.setattr(LocalGitHub, "get_checks", real)
        return await real(self, sha)

    monkeypatch.setattr(LocalGitHub, "get_checks", meanwhile)
    bench.play([GOOD, GOOD])
    task = await bench.run()
    assert (task.status.value, text in task.result_summary) == (status, True), task.result_summary
    assert "mul" not in bench.show("app.py") and list(LocalGitHub.pulls) == [1] and task.pr_url.endswith("/pull/1")
    if what != "merge":
        await task_manager.retry_task(task.id)        # after a pull request that nobody wanted, the team starts from the beginning
        task = await bench.go_on(task.id)
        assert task.status == TaskStatus.DONE, task.result_summary
        assert bench.models.roles == ["backend", "reviewer", *(["backend"] if what == "close" else []), "reviewer"]
        assert len(LocalGitHub.pulls) == (2 if what == "close" else 1) and "mul" in bench.show("app.py")


@pytest.mark.asyncio
@pytest.mark.parametrize("what,status", [("merge", "done"), ("push", "pending"), ("nothing", "done")])
async def test_a_restart_during_the_checks(bench, monkeypatch, what, status):
    real = LocalGitHub.get_checks

    async def restart(self, sha):
        raise asyncio.CancelledError

    monkeypatch.setattr(LocalGitHub, "get_checks", restart)
    bench.play([GOOD])
    with pytest.raises(asyncio.CancelledError):
        await bench.run()
    task = await task_manager.get_task(1)
    assert task.status == TaskStatus.READY and task.pr_url.endswith("/pull/1") and (await progress.load(1))["pull_request"] == LocalGitHub.pulls[1]["sha"]
    monkeypatch.setattr(LocalGitHub, "get_checks", real)
    if what == "merge":
        LocalGitHub.pulls[1] |= {"merged": True, "state": "closed"}
        git("branch", "-D", BRANCH, cwd=bench.bare)
    elif what == "push":
        bench.push_to_the_pull_request()
    task = await bench.go_on(1)
    assert task.status.value == status and bench.models.roles == ["backend", "reviewer", *(["reviewer"] if what == "nothing" else [])], task.result_summary
    if what == "push":
        assert bench.show("notes.py", BRANCH) == "n = 1"


@pytest.mark.asyncio
@pytest.mark.parametrize("pushed", [True, False])
async def test_trying_again_keeps_what_a_person_added(bench, pushed):
    bench.play([BAD, "Nothing.", GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.TESTS_FAILED
    if pushed:
        bench.push_to_the_pull_request()
        bench.play([FIX])
    await task_manager.retry_task(task.id)
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.DONE, task.result_summary
    assert ("notes.py" in git("ls-tree", "--name-only", "main", cwd=bench.bare)) == pushed and list(LocalGitHub.pulls) == [1]
    assert bench.models.roles[-2:] == (["fixer", "reviewer"] if pushed else ["backend", "reviewer"])


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,status", [
    ("The requested URL returned error: 502", "waiting_quota"),
    ("Authentication failed for 'https://github.com/someone/demo.git/'", "waiting_quota"),
    ("something that git never said before", "waiting_quota"),
    ("<html>", "failed"),                                     # in place of what is known about the pull request
])
async def test_a_good_pull_request_survives_an_outage_of_github(bench, monkeypatch, answer, status):
    await settings.put("auto_merge", False)
    bench.play([GOOD, "Nothing.", "Nothing."])
    task = await bench.run()
    good, real, look = LocalGitHub.pulls[1]["sha"], LocalGitHub._git, LocalGitHub.get_pr

    async def outage(self, *args, **options):
        if args == ("fetch", "origin", BRANCH) and answer != "<html>":
            raise RuntimeError(f"git fetch failed: fatal: {answer}")
        return await real(self, *args, **options)

    async def strange(self, number):
        return json.loads(answer) if answer == "<html>" else await look(self, number)

    monkeypatch.setattr(LocalGitHub, "_git", outage)
    monkeypatch.setattr(LocalGitHub, "get_pr", strange)
    await task_manager.ask_for_change(task.id, [(None, "Make it faster.")])
    task = await bench.go_on(task.id)
    assert task.status.value == status and (answer in task.result_summary or status == "failed")
    assert (await progress.load(task.id))["wish"] == "Make it faster." and git("rev-parse", BRANCH, cwd=bench.bare) == good
    monkeypatch.setattr(LocalGitHub, "_git", real)
    monkeypatch.setattr(LocalGitHub, "get_pr", look)
    if status == "failed":
        await task_manager.retry_task(task.id)
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING and "still has the version from before" in task.result_summary
    assert git("rev-parse", BRANCH, cwd=bench.bare) == good
    if status == "failed":
        return
    monkeypatch.setattr(LocalGitHub, "_git", outage)
    monkeypatch.setattr(swarm, "MAX_OUTAGES", 0)          # it does not wait for ever
    await task_manager.retry_task(task.id)
    assert (await bench.go_on(task.id)).status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_a_merge_that_github_refuses_goes_to_a_person(bench, monkeypatch):
    async def refuse(self, *args):
        raise MergeRefused("GitHub does not allow the merge: At least 1 approving review is required.")

    monkeypatch.setattr(LocalGitHub, "merge_pr", refuse)
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and "At least 1 approving review" in task.result_summary
    assert "At least 1 approving review" in LocalGitHub.pulls[1]["body"]


@pytest.mark.asyncio
@pytest.mark.parametrize("times,status", [(1, "done"), (9, "pending")])
async def test_the_default_branch_moves_in_the_moment_of_the_merge(bench, monkeypatch, times, status):
    monkeypatch.setattr(swarm, "MAX_MOVES", 3)
    real, pushes = LocalGitHub.get_feedback, iter(range(times))

    async def somebody_pushes(self, number):
        if (n := next(pushes, None)) is not None:
            push_files(bench.folder, bench.bare, {f"other{n}.py": "x = 1\n"}, "other")
        return await real(self, number)

    monkeypatch.setattr(LocalGitHub, "get_feedback", somebody_pushes)
    bench.play([GOOD])
    task = await bench.run()
    assert task.status.value == status, task.result_summary
    assert ("keeps changing" in task.result_summary) == (status == "pending") and ("mul" in bench.show("app.py")) == (status == "done")


@pytest.mark.asyncio
async def test_two_tasks_that_finish_together_are_tested_together(bench, monkeypatch):
    """Each passes alone. The second one is tested again, on top of the first, before it is merged."""
    here, both = [], asyncio.Event()

    async def wait_for_the_other(self, number):
        here.append(number)
        if len(here) == 2:
            both.set()
        try:
            await asyncio.wait_for(both.wait(), 2)
        except TimeoutError:
            pass
        return []

    monkeypatch.setattr(LocalGitHub, "get_feedback", wait_for_the_other)
    own = "```python {0}.py\n{0} = 1\n```\n```python tests/test_{0}.py\nfrom {0} import {0}\n\n\ndef test_{0}():\n    assert {0} == 1\n```"
    bench.play([own.format("one"), own.format("two")])
    tasks = [await task_manager.add_task("p", f"Part {n}", "backend", description="Add a number.", repo_url=URL, files=[f"{n}.py"]) for n in ("one", "two")]
    claims = [await task_manager.claim_for_swarm() for _ in tasks]
    await asyncio.gather(*(swarm.execute_task_with_swarm(*c) for c in claims))
    for task in tasks:
        task = await task_manager.get_task(task.id)
        assert task.status == TaskStatus.DONE, task.result_summary
    assert "one" in bench.show("one.py") and "two" in bench.show("two.py") and sorted(LocalGitHub.pulls) == [1, 2] and not swarm.merging
    happened = [e["message"] for task in tasks for e in await events.history(task.id)]
    assert happened.count("Tests passed on top of newer changes") == 1


@pytest.mark.asyncio
async def test_a_change_that_somebody_else_made_already_is_done(bench):
    async def somebody_does_the_same():
        folder = bench.folder / "same"
        git("clone", str(bench.bare), str(folder), cwd=bench.folder)
        apply_changes(str(folder), parse_changes(GOOD), {"app.py"})
        push_files(bench.folder, bench.bare, {p: (folder / p).read_text() for p in ("app.py", "tests/test_mul.py")}, "the same")
        return YES

    bench.play([GOOD], [somebody_does_the_same])
    task = await bench.run()
    assert task.status == TaskStatus.DONE and "contains this change already" in task.result_summary and not LocalGitHub.pulls


@pytest.mark.asyncio
async def test_a_broken_default_branch_does_not_lose_a_wish(bench):
    await settings.put("auto_merge", False)
    bench.play([GOOD, SQUARE])
    first = await task_manager.add_task("p", "First", "backend")
    await task_manager.update_task_status(first.id, "done")
    LocalGitHub.pulls.clear()
    task = await bench.run(depends_on=first.id)
    await task_manager.ask_for_change(task.id, [(None, "Also add square(a).")])
    push_files(bench.folder, bench.bare, {"tests/test_broken.py": "def test_broken():\n    assert False\n"}, "break it")
    assert (await bench.go_on(task.id)).status == TaskStatus.BLOCKED
    push_files(bench.folder, bench.bare, {"tests/test_broken.py": "def test_broken():\n    assert True\n"}, "repair it")
    await task_manager.retry_task(task.id)
    task = await bench.go_on(task.id)
    assert task.status == TaskStatus.PENDING and bench.models.roles == ["backend", "reviewer", "fixer", "reviewer"], task.result_summary


# ---- An issue on GitHub ----

@pytest.mark.asyncio
@pytest.mark.parametrize("stranger,other,status,line", [
    (None, None, "done", "Closes #12"), (None, "ready", "done", "Part of #12"), (None, "cancelled", "done", "Closes #12"), ("mallory", None, "pending", "Closes #12")])
async def test_the_pull_request_names_the_issue(bench, stranger, other, status, line):
    async with task_manager.transaction() as c:
        plan = await c.fetchval("INSERT INTO plans (project_id, repo_url, issue, issue_by) VALUES ('p', $1, 12, $2) RETURNING id", URL, stranger)
        await c.execute("CREATE FUNCTION in_plan() RETURNS trigger AS $$ BEGIN NEW.plan_id = " + str(plan) + "; RETURN NEW; END $$ LANGUAGE plpgsql")
        await c.execute("CREATE TRIGGER in_plan BEFORE INSERT ON tasks FOR EACH ROW EXECUTE FUNCTION in_plan()")
    if other:
        await task_manager.update_task_status((await task_manager.add_task("p", "Other", "backend")).id, other)
    bench.play([GOOD])
    task = await bench.run()
    assert task.status.value == status and LocalGitHub.pulls[1]["body"].endswith(line)
    assert LocalGitHub.pulls[1].get("message") == (line if status == "done" else None)
    assert ("an issue by mallory" in task.result_summary) == bool(stranger)


# ---- GitHub's own checks ----

LINT = {"name": "lint", "conclusion": "failure", "text": "app.py:5: line too long"}
WORKFLOW = {".github/workflows/ci.yml": "on: pull_request\n"}


@pytest.mark.asyncio
@pytest.mark.parametrize("checks,developer,status,text", [
    ([Checks("running", [], 1), Checks("passed", [], 1), Checks("passed", [], 1)], [GOOD], "done", "Merged"),
    ([Checks("failed", [LINT], 1), Checks("passed", [], 1)], [GOOD, SQUARE], "done", "Merged"),
    ([Checks("failed", [LINT], 1)], [GOOD, SQUARE], "pending", "check failed: lint"),
    ([Checks("failed", [LINT | {"conclusion": "action_required"}], 1)], [GOOD], "pending", "check failed: lint"),
    ([Checks("hidden")], [GOOD], "pending", "Allow it to read Actions"),
    ([Checks()], [GOOD], "done", "Merged"),
])
async def test_githubs_checks_decide_as_well(bench, checks, developer, status, text):
    push_files(bench.folder, bench.bare, WORKFLOW, "ci")
    LocalGitHub.checks.extend(checks)
    bench.play(developer)
    task = await bench.run()
    assert (task.status.value, text in task.result_summary) == (status, True), task.result_summary
    if len(developer) == 2:
        assert "GitHub's own checks failed:\nlint: app.py:5: line too long" in bench.models.prompts["developer"][1]
        assert list(LocalGitHub.pulls) == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["review", "switch"])
async def test_a_person_can_stop_the_merge_while_the_checks_run(bench, monkeypatch, what):
    real = LocalGitHub.get_checks

    async def meanwhile(self, sha):
        if what == "review":
            LocalGitHub.feedback = [("review 7", "Rename it.")]
        else:
            await settings.put("auto_merge", False)
        return await real(self, sha)

    monkeypatch.setattr(LocalGitHub, "get_checks", meanwhile)
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and ("reviewed it on GitHub" if what == "review" else "merging is off") in task.result_summary
    assert "mul" not in bench.show("app.py")


@pytest.mark.asyncio
async def test_a_short_outage_of_github_does_not_stop_the_task(bench, monkeypatch):
    real, trouble = LocalGitHub.get_checks, [Unreachable("502"), GitHubError(422, "No commit found for SHA")]

    async def flaky(self, sha):
        if trouble:
            raise trouble.pop()
        return await real(self, sha)

    monkeypatch.setattr(LocalGitHub, "get_checks", flaky)
    bench.play([GOOD])
    assert (await bench.run()).status == TaskStatus.DONE


@pytest.mark.asyncio
async def test_checks_that_never_end_go_to_a_person(bench, monkeypatch):
    monkeypatch.setattr(swarm, "CHECKS_MINUTES", 0)
    LocalGitHub.checks.append(Checks("running", [], 1))
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and "not finished after" in task.result_summary


# ---- More than fits into one prompt ----

@pytest.mark.asyncio
async def test_a_developer_can_ask_to_see_more(bench, monkeypatch):
    push_files(bench.folder, bench.bare, {f"part{i}.py": f"def part{i}():\n    return {i}\n" + "# filler\n" * 1500 for i in range(4)}, "more")

    async def scout(*args, **kwargs):
        return Reply('{"files": ["app.py"], "plan": "x"}', Model("test", "gemma-1"))

    bench.play(["I need more.\n```show\npart2.py 1-3\nsearch part3\nmissing.py\n```", GOOD])
    play = bench.models
    monkeypatch.setattr(swarm, "call_llm", lambda messages, role, **more: scout() if role == "scout" else play(messages, role, **more))
    monkeypatch.setattr(router, "prompt_budget", lambda: 4000)
    task = await bench.run(files=["part1.py", "new.py"])
    assert task.status == TaskStatus.DONE, task.result_summary
    first, second = play.prompts["developer"]
    assert "def part1():\n    return 1" in first and "def part2():\n    return 2" not in first      # the plan named part1.py
    assert "def part2():\n    return 2" in second and "part3.py:1: def part3():" in second and "missing.py does not exist" in second
    assert "are not shown" in second and len(second) < 13_000
    assert (await task_manager.get_task(task.id)).retry_count == 0       # looking is not an attempt


@pytest.mark.asyncio
@pytest.mark.parametrize("extra,reason", [
    ("\n```yaml .github/workflows/x.yml\non: push\n```", "workflows"),
    ("\n```delete tests/test_app.py\n```", "deletes tests"),
])
async def test_risky_changes_wait_for_a_person(bench, extra, reason):
    bench.play([GOOD + extra])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and reason in task.result_summary


@pytest.mark.asyncio
async def test_with_automatic_merging_off_a_person_decides(bench):
    await settings.put("auto_merge", False)
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING
    LocalGitHub.pulls[1] |= {"merged": True, "state": "closed"}   # the person merges on GitHub
    child = await task_manager.add_task("p", "Next", "backend", depends_on=task.id)
    await workers.sync_pull_requests()
    assert (await task_manager.get_task(task.id)).status == TaskStatus.DONE
    assert (await task_manager.get_task(child.id)).status == TaskStatus.READY


@pytest.mark.asyncio
async def test_a_cancelled_task_is_not_merged(bench):
    async def cancel():
        await task_manager.cancel_task(1)
        return YES

    bench.play([GOOD], [cancel])
    task = await bench.run()
    assert task.status == TaskStatus.CANCELLED and "mul" not in bench.show("app.py")


@pytest.mark.asyncio
async def test_when_the_models_are_out_of_quota_the_task_waits_and_comes_back(bench):
    async def limit():
        raise NoModelAvailable("limit", temporary=True)

    bench.play([limit])
    task = await bench.run()
    assert task.status == TaskStatus.WAITING_QUOTA
    assert await task_manager.retry_waiting_tasks("p") == 1
    assert (await task_manager.get_task(task.id)).status == TaskStatus.READY


@pytest.mark.asyncio
async def test_a_broken_branch_stops_the_tasks_that_build_on_it(bench):
    push_files(bench.folder, bench.bare, {"app.py": "def add(a, b):\n    return 0\n"}, "break")
    parent = await task_manager.add_task("p", "Before", "backend")
    await task_manager.report_progress(parent.id, True, "ok")
    bench.play([GOOD])
    task = await bench.run(depends_on=parent.id)
    assert task.status == TaskStatus.BLOCKED and not bench.models.prompts["developer"]


@pytest.mark.asyncio
async def test_a_stopping_server_gives_the_task_back(bench):
    started = asyncio.Event()

    async def slow():
        started.set()
        await asyncio.sleep(60)

    bench.play([slow])
    task = await task_manager.add_task("p", "Add mul", "backend", repo_url=URL)
    jobs = workers.Workers()
    jobs.start_swarm()
    await asyncio.wait_for(started.wait(), 30)
    await jobs.stop()
    assert (await task_manager.get_task(task.id)).status == TaskStatus.READY


@pytest.mark.asyncio
async def test_the_test_engineer_steps_in_when_there_are_no_tests(bench):
    code, tests = GOOD.split("```python tests/")
    bench.play([code], tester=["```python tests/" + tests + "\n```python app.py\nbroken\n```"])
    task = await bench.run()
    assert task.status == TaskStatus.DONE, task.result_summary
    assert "mul(2, 3)" in bench.show("tests/test_mul.py") and "broken" not in bench.show("app.py")


@pytest.mark.asyncio
async def test_tests_by_the_same_family_are_better_than_none(bench):
    code, tests = GOOD.split("```python tests/")
    bench.play([code], tester=[None, "```python tests/" + tests])
    assert (await bench.run()).status == TaskStatus.DONE and "mul(2, 3)" in bench.show("tests/test_mul.py")
    assert [o.get("avoid_family") for role, o in bench.models.options if role == "tester"] == ["glm", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("security,status", [(YES, "done"), (NO, "tests_failed"), (None, "pending")])
async def test_sensitive_code_gets_a_security_review(bench, security, status):
    bench.play([GOOD.replace("def mul", "PASSWORD_ROUNDS = 12\n\n\ndef mul", 1), "Nothing."], security=[security])
    assert (await bench.run()).status.value == status
    assert "security" in bench.models.roles


@pytest.mark.asyncio
async def test_the_technical_writer_leaves_the_code_alone(bench):
    bench.play([GOOD, "```markdown README.md\n# Demo\n```"])
    task = await bench.run(category="docs")
    assert task.status == TaskStatus.DONE, task.result_summary
    assert "mul" not in bench.show("app.py") and bench.show("README.md") == "# Demo"


@pytest.mark.asyncio
async def test_a_change_the_reviewer_cannot_see_completely_waits_for_a_person(bench, monkeypatch):
    monkeypatch.setattr(swarm, "CONTEXT_CHARS", 400)
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and "too long" in task.result_summary and "mul" not in bench.show("app.py")


# ---- The queue ----

@pytest.mark.asyncio
async def test_one_repository_is_worked_on_by_one_worker(db_pool):
    for repo in ("https://github.com/a/one", "https://github.com/a/one.git/", "https://github.com/a/two"):
        await task_manager.add_task("p", repo, "backend", repo_url=repo)
    claims = [c for c in await asyncio.gather(*(task_manager.claim_for_swarm() for _ in range(5))) if c]
    assert sorted(c[0] for c in claims) == [1, 3]


@pytest.mark.asyncio
async def test_a_task_does_not_overtake_an_older_one_that_changes_the_same_files(db_pool):
    for files in (["cart.py"], ["cart.py", "receipt.py"], ["receipt.py"], ["README.md"]):
        await task_manager.add_task("p", "T", "backend", repo_url=URL, files=files)

    async def take():
        claimed = await task_manager.claim_for_swarm()
        return claimed and claimed[0]

    assert [await take() for _ in range(3)] == [1, 4, None]         # 3 would fit next to 1, but it may need what 2 does before it
    await task_manager.update_task_status(1, "done")
    assert [await take() for _ in range(2)] == [2, None]
    await task_manager.update_task_status(2, "done")
    assert await take() == 3


@pytest.mark.asyncio
async def test_a_task_waits_for_all_its_parents_even_when_they_finish_together(db_pool):
    for _ in range(5):
        a = await task_manager.add_task("p", "A", "backend")
        b = await task_manager.add_task("p", "B", "backend")
        c = await task_manager.add_task("p", "C", "backend", depends_on=[a.id, b.id])
        assert c.status == TaskStatus.BLOCKED and c.dependencies == [a.id, b.id]
        await asyncio.gather(*(task_manager.report_progress(t.id, True, "ok") for t in (a, b)))
        assert (await task_manager.get_task(c.id)).status == TaskStatus.READY


@pytest.mark.asyncio
async def test_lost_tasks_come_back_but_not_forever(db_pool):
    task = await task_manager.add_task("p", "T", "backend", repo_url=URL)
    seen = []
    for _ in range(3):
        _, claim = await task_manager.claim_for_swarm()
        assert await task_manager.recover_lost_tasks() == 0
        async with db_pool.acquire() as c:
            await c.execute("UPDATE tasks SET updated_at = NOW() - INTERVAL '10 minutes'")
        await task_manager.recover_lost_tasks()
        with pytest.raises(task_manager.TaskLost):
            await task_manager.update_task_status(task.id, "done", claim=claim)
        seen.append((await task_manager.get_task(task.id)).status.value)
    assert seen == ["ready", "ready", "failed"]
    await task_manager.retry_task(task.id)
    assert (await task_manager.get_task(task.id)).status == TaskStatus.READY


@pytest.mark.asyncio
async def test_an_old_database_is_updated_in_place(db_pool):
    from db.connection import apply_schema
    async with db_pool.acquire() as c:
        await c.execute("""
            DROP TABLE task_dependencies, task_events, llm_calls, app_settings, schema_migrations;
            ALTER TABLE tasks DROP COLUMN claim_token, DROP COLUMN recoveries;
            INSERT INTO tasks (project_id, title, category, status) VALUES ('old', 'Parent', 'db', 'ready');
            INSERT INTO tasks (project_id, title, category, status, depends_on) VALUES ('old', 'Child', 'db', 'blocked', 1);
        """)
        assert len(await apply_schema(c)) == len(list(Path("db/migrations").glob("*.sql")))
        assert await apply_schema(c) == []
    await task_manager.report_progress(1, True, "ok")
    assert (await task_manager.get_task(2)).status == TaskStatus.READY


@pytest.mark.asyncio
async def test_the_signal_comes_after_the_change_is_saved(db_pool):
    """A worker that looks too early finds nothing and sleeps for a minute."""
    from core import events
    from db.connection import transaction
    with events.listen() as signal:
        async with transaction() as c:
            task = await task_manager.add_task("p", "T", "backend", repo_url=URL, conn=c)
            assert not signal.is_set()
        assert signal.is_set()
        signal.clear()
        with pytest.raises(ZeroDivisionError):
            async with transaction() as c:
                await events.record(task.id, "status", "never saved", conn=c)
                1 / 0
        assert not signal.is_set()


@pytest.mark.asyncio
async def test_a_read_only_token_is_noticed_before_any_model_is_asked(bench, monkeypatch):
    real = LocalGitHub._git
    async def refuse(self, *args, **kwargs):
        if args[0] == "push":
            raise RuntimeError("git push failed: remote: Permission to someone/demo.git denied to someone. error: 403")
        return await real(self, *args, **kwargs)
    monkeypatch.setattr(LocalGitHub, "_git", refuse)
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.FAILED and "Read and write" in task.result_summary
    async with task_manager.get_connection() as c:
        assert not await c.fetchval("SELECT COUNT(*) FROM task_events WHERE kind = 'code'")


@pytest.mark.asyncio
async def test_a_vague_request_gets_a_question_back(monkeypatch):
    from types import SimpleNamespace
    async def answer(*args, **kwargs):
        return SimpleNamespace(text='{"tasks": [], "question": "Should it be faster or easier to use?"}')
    monkeypatch.setattr(pm_llm, "call_llm", answer)
    with pytest.raises(ValueError, match="needs more detail. Should it be faster"):
        await pm_llm.decompose_feature("p", "Make it better", "")


# ---- The API ----

@pytest.mark.asyncio
async def test_a_change_while_the_board_is_read_is_not_missed(db_pool, monkeypatch):
    from api import routes
    from core import events
    async def change_meanwhile(name):
        events.changed()
        return True
    monkeypatch.setattr(settings, "get", change_meanwhile)
    assert (await routes.get_board())["version"] < events.version()


@pytest.mark.asyncio
async def test_the_api(db_pool, monkeypatch):
    import httpx
    from app import app
    monkeypatch.setenv("MCP_AUTH_TOKEN", "token")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        assert (await client.get("/api/board")).status_code == 401
        client.headers["Authorization"] = "Bearer token"
        assert (await client.post("/api/tasks", json={"project_id": "p", "title": "A", "repo_url": "https://evil.example/a/b"})).status_code == 400
        assert (await client.post("/api/tasks", json={"project_id": "p", "title": "A", "depends_on": [99]})).status_code == 400
        for body in ({"title": "A"}, {"title": "B", "depends_on": [1]}):
            assert (await client.post("/api/tasks", json={"project_id": "p", **body})).status_code == 200
        board = (await client.get("/api/board")).json()
        assert [t["status"] for t in board["tasks"]] == ["ready", "blocked"] and "claim_token" not in json.dumps(board)

        waiting = asyncio.create_task(client.get(f"/api/changes?since={board['version']}"))
        await asyncio.sleep(0.05)
        assert (await client.post("/api/tasks/1/done")).status_code == 200
        assert (await asyncio.wait_for(waiting, 5)).json()["version"] > board["version"]

        details = (await client.get("/api/tasks/2")).json()
        assert details["task"]["status"] == "ready" and details["parents"][0]["id"] == 1 and len(details["events"]) == 2
        assert (await client.post("/api/tasks/2/merge")).status_code == 409
        assert (await client.post("/api/tasks/2/cancel")).status_code == 200
        assert (await client.post("/api/tasks/2/cancel")).status_code == 409
        assert (await client.post("/api/tasks/2/retry")).status_code == 200
        assert (await client.post("/api/tasks/77/retry")).status_code == 404
        assert (await client.post("/api/tasks/2/change", json={"text": "Faster"})).status_code == 409      # nobody has worked on it yet
        assert (await client.post("/api/tasks/2/change", json={"text": " "})).status_code == 422
        assert (await client.put("/api/projects/p/context", json={"architecture": "Flask"})).json()["architecture"] == "Flask"
        assert "A" in (await client.get("/api/projects/p/context")).json()["progress_log"]
        monkeypatch.setattr(router, "providers", {})
        monkeypatch.setenv("LLM_PROVIDERS", "none")
        assert (await client.get("/api/models")).json()["providers"] == []


@pytest.mark.asyncio
async def test_a_key_can_be_replaced_under_the_same_name(db_pool, monkeypatch):
    from api.routes import CredentialCreate, add_credential, get_credentials
    from core.encryption import decrypt_key

    async def ready(force=False):
        pass

    monkeypatch.setattr(router, "ready", ready)
    for key in ("first", "second"):
        await add_credential(CredentialCreate(tool_name="groq", account_label="main", api_key=key))
    assert len(await get_credentials()) == 1
    async with db_pool.acquire() as c:
        assert decrypt_key(await c.fetchval("SELECT api_key FROM api_credentials")) == "second"


@pytest.mark.asyncio
async def test_developer_and_reviewer_see_the_complete_request(bench, monkeypatch):
    from core import planner, pm_llm

    async def decompose(*args):
        return [{"title": "Add mul", "category": "backend", "brief": "Add mul.", "complexity_score": 3}]

    async def outline(*args):
        return ""

    monkeypatch.setattr(pm_llm, "decompose_feature", decompose)
    monkeypatch.setattr(planner, "_outline", outline)
    await planner.plan_feature("p", "Multiply, but only below 100.", URL)
    bench.play([GOOD])
    await swarm.execute_task_with_swarm(*await task_manager.claim_for_swarm())
    assert "only below 100" in bench.models.prompts["developer"][0] and "only below 100" in bench.models.prompts["reviewer"][0]


@pytest.mark.asyncio
async def test_documentation_waits_for_the_code(db_pool, monkeypatch):
    from core import planner, pm_llm

    async def decompose(*args):
        return [
            {"title": "README", "category": "docs"}, {"title": "API", "category": "backend", "depends_on": ["README"]},
            {"title": "Page", "category": "frontend", "depends_on": ["API"]}, {"title": "Tests", "category": "testing", "depends_on": ["API"]},
        ]

    monkeypatch.setattr(pm_llm, "decompose_feature", decompose)
    tasks = {t.title: t for t in await planner.plan_feature("p", "x")}
    ids = lambda *names: sorted(tasks[n].id for n in names)
    assert "Tests" not in tasks   # the developers write them
    assert tasks["README"].dependencies == ids("API", "Page")
    assert tasks["API"].status == TaskStatus.READY and tasks["Page"].dependencies == ids("API")

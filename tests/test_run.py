"""Whole swarm runs: real git, real tests and a real database. Only the models' answers and the GitHub API are played."""
import asyncio
import json
from pathlib import Path

import pytest

from core import pm_llm, sentinel, settings, swarm, task_manager, workers
from core.models import TaskStatus
from core.pm_llm import NoModelAvailable, Reply
from core.router import Model, router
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
    monkeypatch.setattr(swarm, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr(router, "_loaded_at", float("inf"))
    monkeypatch.setattr(router, "providers", {"test": None})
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

        def show(self, path, ref="main"):
            return git("show", f"{ref}:{path}", cwd=remote)

    return Bench()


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
async def test_a_conflict_goes_to_a_person(bench):
    async def somebody_pushes():
        push_files(bench.folder, bench.bare, {"app.py": "def add(a, b):\n    return b + a\n"}, "other")
        return YES

    bench.play([GOOD], [somebody_pushes])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and "conflicts" in task.result_summary
    assert "mul" not in bench.show("app.py")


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

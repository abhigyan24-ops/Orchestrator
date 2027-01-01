import asyncio
import json
import os
import sys
import time

import pytest

from core import planner, pm_llm, qa_runner, sentinel, settings, swarm, task_manager
from core.git_agent import extract_owner_repo, slugify
from core.models import TaskStatus
from core.qa_runner import check_default_branch, execute_test_command, inspect_test_content, verify_and_run_task_tests
from core.edits import parse_changes, safe_path
from core.router import Model, router
from core.workers import Workers

REPO = "https://github.com/someone/demo"
GOOD = "```python tests/test_ok.py\ndef test_ok():\n    assert 1 + 1 == 2\n```"
BAD = "```python tests/test_ok.py\ndef test_ok():\n    assert 1 + 1 == 3\n```"


@pytest.mark.parametrize("path", ["../x.py", "a/../../x.py", "/etc/passwd", "C:/x.py", "..\\x.py", ".git/hooks/post-commit", ".GIT/config", ""])
def test_paths_outside_the_repository_are_refused(path):
    with pytest.raises(ValueError):
        safe_path(path)


def test_normal_paths_are_kept():
    assert safe_path("./src/a.py") == "src/a.py"
    assert [c.path for c in parse_changes("```python src/a.py\nx = 1\n```")] == ["src/a.py"]


@pytest.mark.parametrize("url", ["https://evil.example/a/b", "https://github.com.evil.example/a/b", "http://github.com/a/b", "https://github.com@evil.example/a/b", "file:///tmp/x"])
def test_the_github_token_only_goes_to_github(url):
    with pytest.raises(ValueError):
        extract_owner_repo(url)


def test_repo_and_branch_names():
    assert extract_owner_repo("https://github.com/a/my.github.io.git") == ("a", "my.github.io")
    assert slugify("Add login: ../../ & more!") == "add-login-more"


def test_generated_code_cannot_see_server_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "secret-db")
    code, out = execute_test_command([sys.executable, "-c", "import os; print(os.environ.get('DATABASE_URL'))"], cwd=str(tmp_path))
    assert code == 0 and "secret-db" not in out


def test_a_test_that_hangs_is_stopped_with_everything_it_started(tmp_path):
    (tmp_path / "child.py").write_text("import time\nwhile True:\n    open('alive', 'a').write('x')\n    time.sleep(0.05)\n")
    code, out = execute_test_command([sys.executable, "-c", "import subprocess, sys; print('started', flush=True); subprocess.run([sys.executable, 'child.py'])"],
                                     cwd=str(tmp_path), timeout=3)
    assert code == 124 and "started" in out and "timed out" in out
    size = (tmp_path / "alive").stat().st_size
    time.sleep(0.5)
    assert size > 0 and (tmp_path / "alive").stat().st_size == size


@pytest.mark.skipif(os.name == "nt", reason="Windows ends such a program only after a time-out")
def test_a_forgotten_background_program_does_not_stay(tmp_path):
    (tmp_path / "child.py").write_text("import time\nwhile True:\n    open('alive', 'a').write('x')\n    time.sleep(0.05)\n")
    code, _ = execute_test_command([sys.executable, "-c", "import subprocess, sys, time; subprocess.Popen([sys.executable, 'child.py']); time.sleep(1)"], cwd=str(tmp_path))
    size = (tmp_path / "alive").stat().st_size
    time.sleep(0.5)
    assert code == 0 and (tmp_path / "alive").stat().st_size == size


@pytest.mark.parametrize("test", [
    "import { it } from 'node:test';\nimport { strictEqual, throws } from 'node:assert';\nit('adds', () => {\n  strictEqual(add(1, 2), 3);\n});",
    "const { deepEqual: same } = require('assert/strict');\ntest('splits', () => same(split('a b'), ['a', 'b']));",
    "import check from 'node:assert/strict';\ntest('adds', () => check.equal(add(1, 2), 3));",
    "const assert = require('node:assert');\ntest('adds', () => assert.strictEqual(add(1, 2), 3));",
    "test('shows the total', async ({ page }) => {\n  await expect(page.locator('#total')).toHaveText('12');\n});",
    "test('adds', () => {\n  expect(\n    add(1, 2)\n  ).toBe(3);\n});",
    "test('adds', t => {\n  t.is(add(1, 2), 3);\n});",
    "import pytest\n\ndef test_nothing():\n    with pytest.raises(ValueError):\n        add(None, 1)\n",
    "def test_mail(server):\n    send('hello')\n    server.send.assert_called_once_with('hello')\n",
    "class T(unittest.TestCase):\n    def test_add(self):\n        self.assertTrue(add(1, 2) == 3)\n",
    "def test_add():\n    assert True\n    assert add(1, 2) == 3\n",
])
def test_every_usual_way_to_check_something_counts(test):
    assert inspect_test_content(test)[0], inspect_test_content(test)[1]


@pytest.mark.parametrize("test,reason", [
    ("import { strictEqual } from 'node:assert';\ntest('adds', () => {\n  add(1, 2);\n});", "no recognizable"),
    ("test('finds', () => {\n  'a b'.match(/a/);\n  // expect(it).toBe(there)\n});", "no recognizable"),
    ("def test_add():\n    add(1, 2)  # assert that it works\n", "no recognizable"),
    ("import { ok } from 'node:assert';\ntest('adds', () => ok(true));", "trivially fake"),
    ("const assert = require('assert');\ntest('adds', () => assert.equal(true, true));", "trivially fake"),
    ("def test_a():\n    assert True\n\ndef test_b():\n    assert True\n", "trivially fake"),
    ("class T(unittest.TestCase):\n    def test_add(self):\n        self.assertTrue(True)\n", "trivially fake"),
])
def test_a_test_that_checks_nothing_is_noticed(test, reason):
    valid, why = inspect_test_content(test)
    assert not valid and reason in why


def test_endless_output_is_cut_in_the_middle(tmp_path):
    code, out = execute_test_command([sys.executable, "-c", "print('first')\nfor _ in range(5000): print('x' * 1000)\nprint('last')"], cwd=str(tmp_path))
    assert code == 0 and out.startswith("first") and out.endswith("last") and "left out" in out and len(out) < 201_000


@pytest.mark.asyncio
async def test_long_alerts_arrive(monkeypatch):
    sent = {}

    async def send(channel, url, payload):
        sent[channel] = payload

    monkeypatch.setattr(sentinel, "_send", send)
    for name in ("DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.setenv(name, "x")
    await sentinel.send_sentinel_alert("critical", "Task #1 was not finished", "The tests failed\n" + "assert <a_b> == *c*\n" * 1000 + "the last line")
    text = sent["Discord"]["embeds"][0]["description"]
    assert len(text) < 4096 and text.startswith("The tests failed") and text.endswith("the last line")
    assert "&lt;a_b&gt;" in sent["Telegram"]["text"] and "<a_b>" not in sent["Telegram"]["text"] and sent["Telegram"]["parse_mode"] == "HTML"


@pytest.mark.asyncio
async def test_the_server_stays_awake_only_while_there_is_work(db_pool, monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    visits = []

    async def health(request):
        visits.append(request.path)
        return web.Response()

    app = web.Application()
    app.router.add_get("/health", health)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv("RENDER_EXTERNAL_URL", f"http://{server.host}:{server.port}")
    jobs = Workers()
    try:
        await jobs._keep_awake()
        task = await task_manager.add_task("p", "T", "backend", repo_url=REPO)
        await jobs._keep_awake()                    # ready, but the team is switched off
        assert visits == []
        await task_manager.claim_for_swarm()
        await jobs._keep_awake()
        assert visits == ["/health"]
        await task_manager.cancel_task(task.id)
        jobs.enabled = True
        await jobs._keep_awake()
        assert visits == ["/health"]
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_qa_runs_pytest_style_tests_and_leaves_the_workspace_alone(tmp_path):
    (tmp_path / "tests").mkdir()
    good = {"tests/test_a.py": "def test_a():\n    assert 1 + 1 == 2\n"}
    (tmp_path / "tests/test_a.py").write_text(good["tests/test_a.py"])
    passed, out = await verify_and_run_task_tests(str(tmp_path), good)
    assert passed, out
    (tmp_path / "tests/test_a.py").write_text("def test_a():\n    open('left.txt', 'w').close()\n    assert 1 + 1 == 3\n")
    passed, _ = await verify_and_run_task_tests(str(tmp_path), good)
    assert not passed
    assert os.listdir(tmp_path) == ["tests"]


@pytest.fixture
def commands(tmp_path, monkeypatch):
    """Two copies of a repository that needs a package. No command really runs, and each remembers how many ran at that moment."""
    seen, running = [], []

    def run(cmd, cwd, timeout=None, write=(), watch=None):
        running.append(cmd)
        seen.append(("pip" if "pip" in cmd else "pytest", len(running)))
        time.sleep(0.05)
        if "pip" in cmd:
            open(os.path.join(cmd[cmd.index("--target") + 1], "demo.py"), "x").close()     # fails when somebody else is in the middle of the same thing
        running.pop()
        return 0, "1 passed"

    monkeypatch.setattr(qa_runner, "execute_test_command", run)
    monkeypatch.setattr(qa_runner, "CACHE", str(tmp_path / "cache"))
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "requirements.txt").write_text("demo==1.0\n")
        (tmp_path / name / "test_it.py").write_text("def test_it():\n    assert 1 + 1 == 2\n")
    return seen


@pytest.mark.asyncio
async def test_installing_and_testing_takes_turns(tmp_path, commands):
    results = await asyncio.gather(*(verify_and_run_task_tests(str(tmp_path / name), {}) for name in ("one", "two")))
    assert [passed for passed, _ in results] == [True, True], results
    assert commands == [("pip", 1), ("pytest", 1), ("pytest", 1)]         # the second one finds the package


@pytest.mark.asyncio
async def test_a_commit_that_passed_is_not_tested_before_every_task(tmp_path, commands, monkeypatch):
    check = lambda commit: check_default_branch(str(tmp_path / "one"), commit)
    assert (await asyncio.gather(check("a1"), check("a1")))[1] == (True, "The tests of this commit passed before.")
    assert len(commands) == 2 and (await check("b2"))[0] and len(commands) == 3
    monkeypatch.setattr(qa_runner, "execute_test_command", lambda *a, **k: (commands.append("failed"), (1, "1 failed"))[1])
    assert [(await check("c3"))[0], (await check("c3"))[0]] == [False, False] and commands[3:] == ["failed", "failed"]


@pytest.mark.asyncio
async def test_two_tools_never_get_the_same_task(db_pool):
    for n in range(5):
        await task_manager.add_task("p", f"Task {n}", "backend")
    got = await asyncio.gather(*(task_manager.get_next_task("p", f"tool{n}", ["gpt-4o"]) for n in range(8)))
    ids = [t.id for t in got if t]
    assert len(ids) == 5 and len(set(ids)) == 5


@pytest.mark.parametrize("model,tier", [("gemini-2.5-pro", 5), ("gemini-2.5-flash", 2), ("gpt-4o-mini", 2), ("claude-sonnet", 4), ("claude-opus-5", 5), ("my-prototype", 1)])
def test_model_tier(model, tier):
    assert task_manager.model_tier(model) == tier


@pytest.mark.asyncio
async def test_a_task_after_a_finished_one_is_ready(db_pool):
    first = await task_manager.add_task("p", "First", "backend")
    await task_manager.report_progress(first.id, success=True, summary="ok")
    assert (await task_manager.add_task("p", "Second", "backend", depends_on=first.id)).status == TaskStatus.READY


@pytest.mark.asyncio
async def test_plan_is_ordered_and_keeps_the_repo(db_pool, monkeypatch):
    plan = [
        {"title": "B", "category": "backend", "brief": ["x", "y"], "depends_on": "A", "complexity_score": "9"},
        {"title": "A", "category": "db", "brief": "z", "depends_on": None},
    ]
    async def decompose(*args):
        return plan

    monkeypatch.setattr(pm_llm, "decompose_feature", decompose)
    a, b = await planner.plan_feature("p", "feature", REPO)
    assert (a.title, b.title) == ("A", "B")
    assert b.depends_on == a.id and b.status == TaskStatus.BLOCKED and b.repo_url == REPO and b.brief == "- x\n- y"
    with pytest.raises(ValueError):
        planner.order_by_dependency([{"title": "A", "depends_on": "B"}, {"title": "B", "depends_on": "A"}])


@pytest.mark.asyncio
async def test_the_watchdog_keeps_running(db_pool):
    jobs = Workers()
    jobs.start_watchdog()
    await asyncio.sleep(0.3)
    assert jobs.watching
    await jobs.stop()
    assert not jobs.watching


@pytest.mark.asyncio
async def test_repeating_failures_are_reported_once(db_pool, monkeypatch):
    alerts = []

    async def alert(*args):
        alerts.append(args)

    async def llm(*args, **kwargs):
        return pm_llm.Reply("same cause", Model("x", "y"))

    monkeypatch.setattr(sentinel, "send_sentinel_alert", alert)
    monkeypatch.setattr(sentinel, "call_llm", llm)
    for n in range(3):
        task = await task_manager.add_task("fails", f"T{n}", "backend")
        await task_manager.update_task_status(task.id, TaskStatus.FAILED)
    assert await sentinel.detect_repeating_failures("fails") == "same cause"
    assert await sentinel.detect_repeating_failures("fails") is None
    assert len(alerts) == 1


def test_json_is_found_inside_a_code_fence():
    assert pm_llm.parse_json_reply('Sure:\n```json\n{"a": 1}\n```') == json.loads('{"a": 1}')


@pytest.mark.asyncio
async def test_mcp_create_task_puts_every_value_in_its_own_field(db_pool):
    from fastmcp import Client
    from mcp_server.server import mcp

    first = await task_manager.add_task("p", "First", "backend")
    async with Client(mcp) as client:
        reply = await client.call_tool("create_task", {
            "project_id": "p", "title": "Second", "category": "backend", "description": "Text",
            "depends_on": first.id, "repo_url": REPO, "branch": "b", "target_folder": "f",
        })
    task = json.loads(reply.content[0].text)
    assert (task["description"], task["depends_on"], task["repo_url"]) == ("Text", first.id, REPO)
    assert (task["branch"], task["target_folder"], task["status"]) == ("b", "f", "blocked")

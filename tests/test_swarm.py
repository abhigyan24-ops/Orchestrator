import asyncio
import json
import os
import sys

import pytest

from core import planner, pm_llm, sentinel, swarm, task_manager
from core.git_agent import extract_owner_repo, slugify
from core.models import TaskStatus
from core.qa_runner import execute_test_command, verify_and_run_task_tests
from core.swarm import extract_code_blocks, safe_path

REPO = "https://github.com/someone/demo"
GOOD = "```python tests/test_ok.py\ndef test_ok():\n    assert 1 + 1 == 2\n```"
BAD = "```python tests/test_ok.py\ndef test_ok():\n    assert 1 + 1 == 3\n```"


@pytest.mark.parametrize("path", ["../x.py", "a/../../x.py", "/etc/passwd", "C:/x.py", "..\\x.py", ".git/hooks/post-commit", ".GIT/config", ""])
def test_paths_outside_the_repository_are_refused(path):
    with pytest.raises(ValueError):
        safe_path(path)


def test_normal_paths_are_kept():
    assert safe_path("./src/a.py") == "src/a.py"
    assert list(extract_code_blocks("```python src/a.py\nx = 1\n```")) == ["src/a.py"]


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
    monkeypatch.setattr(pm_llm, "decompose_feature", lambda *a: plan)
    a, b = await planner.plan_feature("p", "feature", REPO)
    assert (a.title, b.title) == ("A", "B")
    assert b.depends_on == a.id and b.status == TaskStatus.BLOCKED and b.repo_url == REPO and b.brief == "- x\n- y"
    with pytest.raises(ValueError):
        planner.order_by_dependency([{"title": "A", "depends_on": "B"}, {"title": "B", "depends_on": "A"}])


@pytest.mark.asyncio
async def test_the_watchdog_keeps_running(db_pool):
    task_manager.set_sentinel_status(True)
    await asyncio.sleep(0.3)
    assert not task_manager._sentinel_task.done()
    task_manager.set_sentinel_status(False)


@pytest.mark.asyncio
async def test_repeating_failures_are_reported_once(db_pool, monkeypatch):
    alerts = []

    async def alert(*args):
        alerts.append(args)

    async def llm(*args, **kwargs):
        return "same cause", "x", "y"

    monkeypatch.setattr(sentinel, "send_sentinel_alert", alert)
    monkeypatch.setattr(sentinel, "call_llm", llm)
    for n in range(3):
        task = await task_manager.add_task("fails", f"T{n}", "backend")
        await task_manager.update_task_status(task.id, TaskStatus.FAILED)
    assert await sentinel.detect_repeating_failures("fails") == "same cause"
    assert await sentinel.detect_repeating_failures("fails") is None
    assert len(alerts) == 1


class FakeGit:
    """Stands in for GitHub. Everything else in the swarm is real."""
    merged = []

    def __init__(self, repo_url, working_dir):
        self.dir = working_dir

    async def clone_repo(self):
        pass

    async def create_branch(self, name):
        pass

    async def commit_changes(self, message):
        return "abc"

    async def push_branch(self, name):
        pass

    async def create_pull_request(self, branch_name, title, body):
        return 7, f"{REPO}/pull/7"

    async def merge_pr(self, number, title, sha):
        self.merged.append((number, sha))


@pytest.mark.asyncio
@pytest.mark.parametrize("replies,review,status,merges,retries", [
    ([GOOD], '{"status": "APPROVED", "feedback": ""}', "done", 1, 0),
    ([BAD, GOOD], '{"status": "APPROVED", "feedback": ""}', "done", 1, 1),
    ([BAD, BAD], '{"status": "APPROVED", "feedback": ""}', "tests_failed", 0, 1),
    ([GOOD, GOOD], '{"status": "REJECTED", "feedback": "no"}', "tests_failed", 0, 1),
    ([GOOD], None, "pending", 0, 0),
    (["```python ../../evil.py\nx = 1\n```"], None, "failed", 0, 0),
])
async def test_swarm_only_merges_reviewed_and_tested_code(db_pool, monkeypatch, replies, review, status, merges, retries):
    replies = list(replies)
    FakeGit.merged = []

    async def worker(*args, **kwargs):
        return replies.pop(0), "groq", "m"

    async def reviewer(*args, **kwargs):
        if review is None:
            raise RuntimeError("no second provider")
        return review, "gemini", "m"

    async def alert(*args):
        pass

    monkeypatch.setattr(swarm, "GitAgent", FakeGit)
    monkeypatch.setattr(swarm, "call_llm", worker)
    monkeypatch.setattr(swarm, "send_sentinel_alert", alert)
    monkeypatch.setattr(sentinel, "call_llm", reviewer)
    task = await task_manager.add_task("p", "Do it", "backend", description="Something", repo_url=REPO)
    await swarm.execute_task_with_swarm(task.id)
    done = await task_manager.get_task(task.id)
    assert done.status.value == status, done.result_summary
    assert len(FakeGit.merged) == merges and done.retry_count == retries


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

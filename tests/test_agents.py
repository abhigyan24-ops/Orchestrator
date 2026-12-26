"""Coding tools on a connected computer: the real queue, API, runner program and swarm. Only Docker and the tool are played."""
import asyncio
import io
import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from core import agents, events, swarm, task_manager
from core.models import TaskStatus
from runner import run as runner
from tests.local_github import LocalGitHub
from tests.test_run import BAD, FIX, GOOD, NO, YES, bench  # noqa: F401
import tools as runner_tools

MUL = {"app.py": "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n",
       "tests/test_mul.py": "from app import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(agents, "_runners", None)
    monkeypatch.setattr(agents, "_jobs", {})
    monkeypatch.setattr(agents, "TAKE_SECONDS", 1)


@pytest_asyncio.fixture
async def client(monkeypatch, db_pool):
    from app import app
    monkeypatch.setenv("MCP_AUTH_TOKEN", "token")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", headers={"Authorization": "Bearer token"}, timeout=30) as c:
        yield c


class Computer:
    """A connected computer whose tools deliver prepared answers."""

    def __init__(self, client, key, tools=None):
        self.client, self.auth, self.tools = client, {"Authorization": f"Bearer {key}"}, tools or {"opencode": "opencode/deepseek-9"}
        self.jobs, self.copies = [], []

    async def next(self):
        return (await self.client.post("/api/runner/next", json={"tools": self.tools}, headers=self.auth)).json()["job"]

    async def deliver(self, *results):
        for result in results:
            while not (job := await self.next()):
                pass
            data = (await self.client.get(f"/api/runner/jobs/{job['id']}/files", headers=self.auth)).content
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                self.copies.append({n: z.read(n).decode() for n in z.namelist()})
            self.jobs.append(job)
            await self.client.post(f"/api/runner/jobs/{job['id']}/result", json=result, headers=self.auth)


@pytest_asyncio.fixture
async def computer(client, monkeypatch):
    key = (await client.post("/api/runners", json={"name": "Laptop"})).json()["key"]
    monkeypatch.setattr(agents, "POLL_SECONDS", 0.05)
    c = Computer(client, key)
    assert await c.next() is None      # it is online now
    return c


async def story(task):
    return [e["message"] for e in await events.history(task.id)]


async def test_a_tool_writes_and_the_server_tests_reviews_and_merges(bench, computer, db_pool):
    bench.play([])                     # no free model writes anything
    work = asyncio.create_task(computer.deliver({"files": MUL, "summary": "Added mul."}))
    task = await bench.run(complexity_score=3)
    await work
    assert task.status == TaskStatus.DONE, task.result_summary
    assert "return a * b" in bench.show("app.py")
    assert "Add mul(a, b)" in computer.jobs[0]["prompt"] and computer.copies[0]["app.py"].startswith("def add")
    assert not any(n.startswith(".git/") for n in computer.copies[0])
    assert dict(bench.models.options)["reviewer"]["avoid_family"] == "deepseek"
    assert "opencode on Laptop started to work" in await story(task)
    assert "with opencode (opencode/deepseek-9)" in LocalGitHub.pulls[1]["body"] and "Laptop" not in LocalGitHub.pulls[1]["body"]
    async with db_pool.acquire() as c:
        assert await c.fetchrow("SELECT provider, model, outcome FROM llm_calls") == ("opencode", "opencode/deepseek-9", "passed")
    assert not agents._jobs


async def test_a_failed_change_goes_back_to_the_tool_with_the_reason(bench, computer):
    bench.play([])
    wrong = MUL | {"app.py": MUL["app.py"].replace("a * b", "a + b")}
    work = asyncio.create_task(computer.deliver({"files": wrong}, {"files": {"app.py": MUL["app.py"]}}))
    task = await bench.run(complexity_score=3)
    await work
    assert task.status == TaskStatus.DONE, task.result_summary
    assert "The tests failed" in computer.jobs[1]["prompt"] and "a + b\n\n\ndef mul" in computer.copies[1]["app.py"]
    assert "tests/test_mul.py" in computer.copies[1]


@pytest.mark.parametrize("problem,words", [("quota", "no quota left"), ("failed", "last job failed"), ("timeout", "took too long")])
async def test_when_the_tool_cannot_the_free_models_take_over(bench, computer, client, problem, words):
    bench.play([GOOD])
    work = asyncio.create_task(computer.deliver({"problem": problem, "summary": "x"}))
    task = await bench.run(complexity_score=3)
    await work
    assert (task.status, task.retry_count) == (TaskStatus.DONE, 0), task.result_summary
    tool = (await client.get("/api/runners")).json()["runners"][0]["tools"][0]
    assert tool["rests_for"] > 0 and words in tool["reason"].lower()
    assert not await agents.can_help(5)


async def test_easy_tasks_stay_with_the_free_models_until_you_say_otherwise(bench, computer, client):
    bench.play([GOOD])
    assert (await bench.run(complexity_score=1)).status == TaskStatus.DONE and not computer.jobs
    assert not await agents.can_help(1) and await agents.can_help(1, attempt=2)
    await client.post("/api/runners/easy", json={"enabled": True})
    assert await agents.can_help(1)


async def test_a_computer_that_disappears_does_not_hold_up_the_task(bench, computer, monkeypatch):
    monkeypatch.setattr(agents, "SILENT_SECONDS", 0.6)
    bench.play([GOOD])

    async def take_and_leave():
        while not await computer.next():
            pass
    await computer.next()
    work = asyncio.create_task(take_and_leave())
    monkeypatch.setattr(agents.Runner, "online", property(lambda self: True))
    task = await bench.run(complexity_score=3)
    await work
    assert task.status == TaskStatus.DONE and "No coding tool delivered, so the free models take over" in await story(task)


@pytest.mark.parametrize("files,reason", [
    ({"../evil.py": "x"}, "outside the repository"), ({".git/hooks/pre-commit": "x"}, "outside the repository"),
    ({"tests/test_app.py": None}, "Keep the existing tests"[:0]), ({"tests/test_app.py": "x = 1\n"}, "Keep the existing tests"),
])
async def test_what_a_tool_sends_is_checked_like_any_answer(bench, computer, files, reason):
    bench.play([GOOD, GOOD])
    work = asyncio.create_task(computer.deliver({"files": files}))
    task = await bench.run(complexity_score=3)
    work.cancel()
    details = "\n".join(e["detail"] or "" for e in await events.history(task.id))
    assert reason in details and not (bench.folder / "evil.py").exists()
    if None in files.values():
        assert task.status != TaskStatus.DONE     # deleted tests are never merged without a person


async def test_the_key_opens_only_the_runner_addresses(client, computer):
    key = computer.auth
    for path in ("/api/board", "/api/credentials", "/api/runners", "/api/plans/1"):
        assert (await client.get(path, headers=key)).status_code == 401
    assert (await client.post("/api/runner/next", json={"tools": {}})).status_code == 401              # and the server's token not these
    assert (await client.post("/api/runner/next", json={"tools": {}}, headers={"Authorization": "Bearer "})).status_code == 401
    assert (await client.get("/api/runner/jobs/unknown/files", headers=key)).status_code == 410
    assert (await client.post("/api/runners", json={"name": "Laptop"})).status_code == 409
    overview = (await client.get("/api/runners")).text
    assert "run_" not in overview and "hash" not in overview
    agents._runners = None                                                                             # after a restart the key still works
    assert (await client.post("/api/runner/next", json={"tools": {}}, headers=key)).status_code == 200
    runner_id = (await client.get("/api/runners")).json()["runners"][0]["id"]
    assert (await client.delete(f"/api/runners/{runner_id}")).status_code == 200
    assert (await client.post("/api/runner/next", json={"tools": {}}, headers=key)).status_code == 401


async def test_one_job_goes_to_one_computer_and_others_cannot_touch_it(client, computer, tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    other = Computer(client, (await client.post("/api/runners", json={"name": "Desk"})).json()["key"])
    writing = asyncio.create_task(agents.write(1, "T", "p", str(tmp_path)))
    await asyncio.sleep(0.02)
    first, second = await asyncio.gather(computer.next(), other.next())
    assert (first is None) != (second is None)
    job, stranger = (first, other) if first else (second, computer)
    for action in ("alive", "result"):
        assert (await client.post(f"/api/runner/jobs/{job['id']}/{action}", json={}, headers=stranger.auth)).status_code == 410
    writing.cancel()                                                                                   # you cancel the task
    await asyncio.gather(writing, return_exceptions=True)
    owner = computer if first else other
    assert (await client.post(f"/api/runner/jobs/{job['id']}/alive", headers=owner.auth)).status_code == 410


async def test_with_two_tools_the_second_turn_goes_to_the_other_one(client, computer, tmp_path):
    computer.tools = {"opencode": "deepseek-9", "other": "glm-9"}
    writing = asyncio.create_task(agents.write(1, "T", "p", str(tmp_path), tried=("opencode",)))
    await asyncio.sleep(0.02)
    assert (await computer.next())["tool"] == "other"
    writing.cancel()


def test_links_never_leave_the_server(tmp_path):
    secret, repo = tmp_path / "secret.txt", tmp_path / "repo"
    secret.write_text("private")
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.txt").write_text("a")
    try:
        os.symlink(secret, repo / "link.txt")
    except OSError:
        pytest.skip("This computer does not allow links.")
    assert zipfile.ZipFile(io.BytesIO(agents._copy_of(str(repo)))).namelist() == ["a.txt"]


# ---- The program on the computer ----

def packed(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buffer.getvalue()


@pytest.fixture
def tool(monkeypatch):
    """In place of a container, a small script runs in the folder."""
    def make(script):
        monkeypatch.setattr(runner, "container", lambda tool, name, work, task: [sys.executable, "-c", f"import os; os.chdir({str(work)!r})\n{script}"])
        monkeypatch.setattr(runner, "docker", lambda *a, **k: None)
        return runner_tools.BUILT_IN["opencode"]
    return make


def test_the_runner_sends_back_only_what_changed(tool):
    script = ("open('a.py', 'w', newline='').write('new\\r\\n'); os.remove('b.py'); open('c.bin', 'wb').write(b'\\0\\1')\n"
              "for d in ('node_modules', '.git', '__pycache__'): os.makedirs(d); open(d + '/x.py', 'w').write('x')\nprint('\\x1b[31mdone\\x1b[0m')")
    result = runner.work_on(tool(script), "p", packed({"a.py": "old\n", "b.py": "b", "same.py": "s", "dist/kept.js": "k"}))
    assert result["files"] == {"a.py": "new\n", "b.py": None}
    assert result["summary"].startswith("done") and "c.bin" in result["summary"] and result["model"] == "opencode/deepseek-v4.1-flash-free"


@pytest.mark.parametrize("script,problem", [
    ("raise SystemExit('Error 429: too many requests')", "quota"), ("raise SystemExit('You are not logged in')", "login"),
    ("raise SystemExit('Not logged in. Run `codex login` or set CODEX_API_KEY.')", "login"), ("raise SystemExit('Not logged in · Please run /login')", "login"),
    ("raise SystemExit('Error: No authentication information found.')", "login"), ("raise SystemExit('Error: Authentication required. Please run')", "login"),
    ("raise SystemExit('boom')", "failed"), ("print('Rate limit reached')", "quota"), ("print('All good already')", "failed"),
])
def test_the_runner_knows_why_a_tool_failed(tool, script, problem):
    assert runner.work_on(tool(script), "p", packed({"a.py": "a"}))["problem"] == problem


def test_a_tool_that_takes_too_long_or_is_not_wanted_any_more_is_stopped(tool, monkeypatch):
    slow = tool("import time; time.sleep(60)")
    started = time.monotonic()
    real = subprocess.Popen.wait
    monkeypatch.setattr(subprocess.Popen, "wait", lambda self, timeout=None: (self.kill(), real(self, timeout))[1])
    assert runner.work_on(slow, "p", packed({"a.py": "a"}), seconds=0.5)["problem"] == "timeout"
    monkeypatch.setattr(runner, "BEAT_SECONDS", 0.1)
    with pytest.raises(runner.Gone):
        runner.work_on(slow, "p", packed({"a.py": "a"}), keep_going=lambda: False)
    assert time.monotonic() - started < 20


def test_the_copy_cannot_write_outside_its_folder(tmp_path):
    (tmp_path / "in").mkdir()
    with pytest.raises(ValueError):
        runner.unpack(packed({"../out.txt": "x"}), tmp_path / "in")
    assert not (tmp_path / "out.txt").exists()


def test_the_container_gets_no_rights_and_no_other_folder(tmp_path):
    tool = runner_tools.configured({"mine": {"package": "x@1", "command": 'x -m {model} "$(cat "$TASK")"', "model": "glm-9", "env": ["X_KEY"], "keep": ["/home/node/.x"]}})["mine"]
    line = runner.container(tool, "job", tmp_path / "work", tmp_path / "task.md")
    assert [line[i + 1] for i, x in enumerate(line) if x == "-v"] == [f"{tmp_path / 'work'}:/work", f"{tmp_path / 'task.md'}:/task.md:ro", "orchestrator-mine:/home/node/keep:ro"]
    assert "ALL" in line and "no-new-privileges" in line and "--privileged" not in line and "X_KEY" in line
    assert '\nx -m glm-9 "$(cat "$TASK")"\n' in line[-1]


@pytest.mark.parametrize("settings,words", [
    ({"mine": {"package": "x"}}, "command, model is missing"), ({"opencode": {"modle": "x"}}, "unknown setting modle"),
    ({"opencode": {"model": 'x"; rm -rf /'}}, "not a usable model"), ({"../x": {}}, "not a usable name"),
])
def test_mistakes_in_the_settings_are_named(settings, words):
    with pytest.raises(ValueError, match=words):
        runner_tools.configured(settings)


def test_a_model_is_named_only_when_the_settings_choose_one():
    plain, chosen = (runner_tools.configured({"codex": c})["codex"] for c in ({}, {"model": "gpt-9"}))
    assert "--model" not in plain.line() and "--model gpt-9 " in chosen.line()


def test_no_key_of_this_computer_is_handed_to_a_tool_unasked(tmp_path):
    for tool in runner_tools.configured({name: {} for name in runner_tools.BUILT_IN}).values():
        line = runner.container(tool, "job", tmp_path, tmp_path)
        passed = [line[i + 1] for i, x in enumerate(line) if x == "-e"]
        assert all("=" in x and "KEY=" not in x and "TOKEN" not in x for x in passed), tool.name


def test_only_the_sign_in_itself_is_kept_and_only_when_a_tool_renews_it():
    codex, opencode = runner_tools.BUILT_IN["codex"], runner_tools.BUILT_IN["opencode"]
    assert runner.job_script(codex).count("/home/node/keep/0.new") == 2 and "keep/0.new" not in runner.job_script(opencode)
    assert runner._kept(codex)[1] == "orchestrator-codex:/home/node/keep"


def test_a_new_sign_in_does_not_touch_the_old_one(monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "docker", lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(a, 0))
    runner.login(runner_tools.BUILT_IN["codex"])
    script = calls[0][-1]
    assert "cp /home/node/keep/0" not in script and script.index("codex login") < script.index("keep/0.new")


def test_a_sign_in_that_failed_is_not_saved(monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "docker", lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(a, 1))
    with pytest.raises(SystemExit, match="saved no sign-in"):
        runner.login(runner_tools.BUILT_IN["kiro"])
    script = calls[0][-1]
    assert script.index("whoami") < script.index("|| exit 1") < script.index("keep/0.new")


def test_setup_explains_a_key_in_the_wrong_place(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(runner, "SETTINGS", tmp_path / "s.json")
    given, keys = iter(["run_abc", "https://run_abc", "example.org", "https://x.example.org/#keys"]), iter(["https://x.example.org", "run_abc"])
    monkeypatch.setattr("builtins.input", lambda _: next(given))
    monkeypatch.setattr(runner.getpass, "getpass", lambda _: next(keys))
    runner.setup()
    assert runner.load() == {"tools": {"opencode": {}}, "server": "https://x.example.org", "key": "run_abc"}
    out = capsys.readouterr().out
    assert out.count("That is the key") == 2 and "That is not a key" in out


def test_tools_are_added_and_removed(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "SETTINGS", tmp_path / "s.json")
    calls = []
    monkeypatch.setattr(runner, "docker", lambda *a, **k: calls.append(a) or subprocess.CompletedProcess(a, 0))
    runner.save({"server": "x", "key": "y", "tools": {"opencode": {}}})
    runner.main(["add", "codex"])
    assert list(runner.load()["tools"]) == ["opencode", "codex"] and calls[0][0] == "build"
    runner.main(["remove", "codex"])
    assert list(runner.load()["tools"]) == ["opencode"] and ("volume", "rm", "orchestrator-codex") in calls
    with pytest.raises(SystemExit):
        runner.main(["add", "unknown"])


async def test_the_real_program_talks_to_the_real_server(bench, db_pool, monkeypatch, tool):
    """Over HTTP, with the runner in a thread of its own, like on another computer."""
    import uvicorn
    from fastapi import FastAPI
    from api.runner import router
    app = FastAPI()
    app.include_router(router)
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error"))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    link = runner.Server(f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}", await agents.add_runner("PC"))
    mine = tool(f"import json\nfor n, t in json.loads({json.dumps(MUL)!r}).items(): open(n, 'w').write(t)\nprint('Added mul.')")
    monkeypatch.setattr(agents, "POLL_SECONDS", 1)
    stop = threading.Event()

    def work():
        while not stop.is_set():
            if job := link.ask("/next", {"tools": {"opencode": mine.model}})["job"]:
                runner.do_job(link, mine, job)
    thread = threading.Thread(target=work)
    thread.start()
    try:
        while not await agents.can_help(3):
            await asyncio.sleep(0.01)
        bench.play([])
        task = await bench.run(complexity_score=3)
        assert task.status == TaskStatus.DONE, task.result_summary
        with pytest.raises(runner.Refused):
            await asyncio.to_thread(runner.Server(link.address, "wrong").ask, "/next", {"tools": {}})
    finally:
        stop.set()
        await asyncio.to_thread(thread.join, 10)
        server.should_exit = True
        await serving

"""The team as a participant of the scoreboard: a real run with played models, and what the program outside the container makes of it."""
import asyncio
import io
import json
import subprocess
import tarfile

import pytest

from bench import board, run as bench, team
from core import pm_llm, sentinel, swarm, workers
from core.pm_llm import NoModelAvailable, Reply
from core.router import Model, router
from db.connection import get_connection

TASK = next(t for t in board.all_tasks() if t.name == "02-cart")
SAFE = {k: getattr(TASK, k) for k in ("name", "title", "level", "text", "start")}
ANSWER = "\n".join(f"```python {name}\n{text}```" for name, text in TASK.solution.items()) + "\n```python tests/test_more.py\nfrom shop.cart import Cart\n\n\ndef test_empty():\n    cart = Cart()\n    cart.add(\"pen\", 2)\n    cart.remove(\"pen\")\n    assert cart.total() == 0\n```"


@pytest.fixture
def play(db_pool, monkeypatch, tmp_path):
    """The models give prepared answers, and every call is counted like a real one."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "")
    for place in (swarm, workers):
        monkeypatch.setattr(place, "GitAgent", None)          # put back after the test, because the measurement changes it
    for name in ("CHECKS_PAUSE", "FIRST_CHECK_SECONDS"):
        monkeypatch.setattr(swarm, name, None, raising=False)
    monkeypatch.setattr(swarm, "MAX_ATTEMPTS", 1)
    monkeypatch.setattr(router, "_loaded_at", float("inf"))
    monkeypatch.setattr(router, "providers", {"test": None})
    monkeypatch.setattr(router, "prompt_budget", lambda: 20_000)
    monkeypatch.setattr(router, "free_in", lambda *request: 5 * 3600)

    async def alert(*args):
        pass

    monkeypatch.setattr(swarm, "send_sentinel_alert", alert)

    async def go(answers):
        seen = []

        async def call(messages, role, **options):
            seen.append(json.dumps(messages))
            answer = answers.get(role)
            if answer is None:
                raise NoModelAvailable("limit", temporary=True)
            model = Model("test", "glm-1" if role == "backend" else "gemini-1")
            async with get_connection() as c:
                await c.execute("INSERT INTO llm_calls (task_id, role, provider, model, ok, prompt_tokens) VALUES ($1, $2, 'test', $3, TRUE, 10)", pm_llm.current_task.get(), role, model.name)
            return Reply(answer, model)

        for place in (swarm, sentinel):
            monkeypatch.setattr(place, "call_llm", call)
        folder = tmp_path / "work"
        folder.mkdir()
        return await team.work_on(board.Task(**SAFE), folder), "".join(seen)

    return go


@pytest.mark.asyncio
async def test_the_team_delivers_what_it_merged(play):
    answer, seen = await play({"backend": ANSWER, "reviewer": '{"status": "APPROVED", "feedback": "fine"}'})
    assert (answer["status"], answer["merged"]) == ("done", True), answer["summary"]
    assert {name: answer["files"][name] for name in TASK.solution} == TASK.solution
    assert set(answer["files"]) == {*TASK.solution, "tests/test_more.py"}
    assert {c["role"] for c in answer["calls"]} == {"backend", "reviewer"} and TASK.text.splitlines()[0][:40] in seen
    assert any("+def test_empty" in detail for _, detail in answer["story"]), "the saved answer has to explain the result"
    json.dumps(answer)


@pytest.mark.asyncio
async def test_without_a_model_nothing_is_measured(play):
    answer, _ = await play({})
    assert answer["problem"] == "quota" and "files" not in answer


@pytest.mark.asyncio
async def test_after_a_short_pause_the_team_goes_on_with_its_saved_work(play, monkeypatch):
    answers, pauses, real = {"backend": ANSWER}, [90, 0], asyncio.sleep

    async def sleep(seconds, *more):
        if seconds == 91:
            answers["reviewer"] = '{"status": "APPROVED", "feedback": "fine"}'
            seconds = 0
        await real(seconds, *more)

    monkeypatch.setattr(router, "free_in", lambda *request: pauses.pop(0))
    monkeypatch.setattr(team.asyncio, "sleep", sleep)
    answer, _ = await play(answers)
    assert answer["merged"] and pauses == []
    assert [c["role"] for c in answer["calls"]] == ["backend", "reviewer"], "nobody writes the same change twice"


@pytest.mark.asyncio
async def test_a_team_that_stops_gives_no_answer(play):
    answer, _ = await play({"backend": "I would rather not."})
    assert answer["problem"] == "gave up" and "files" not in answer


# ---- Outside the container ----

def container(monkeypatch, output, **more):
    seen = {}

    def start(command, **options):
        seen.update(options, command=command)
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(bench.subprocess, "run", start)
    monkeypatch.setattr(bench, "settings_of", lambda name: "invented" if name == "MISTRAL_API_KEY" else "")
    return seen


def test_the_container_gets_the_task_but_not_its_hidden_tests(monkeypatch):
    seen = container(monkeypatch, 'Router: 3 models\n{"files": {}, "seconds": 5, "merged": true}\n')
    assert bench.with_team(TASK) == {"files": {}, "seconds": 5, "merged": True}
    job = json.loads(seen["input"])
    assert job == {"task": SAFE, "keys": {"MISTRAL_API_KEY": "invented"}}
    assert "invented" not in " ".join(seen["command"]), "every program on the computer can read a command"
    assert not any(text in seen["input"] for text in [*TASK.hidden, *TASK.hidden.values()])


@pytest.mark.parametrize("output", ["", "Traceback\nboom", '{"problem": "quota", "summary": "limit", "seconds": 1}'])
def test_a_limit_or_a_crash_is_not_a_result(monkeypatch, output):
    container(monkeypatch, output)
    with pytest.raises(bench.NotMeasured):
        bench.with_team(TASK)


def test_a_stop_gives_the_whole_reason_and_the_last_steps(monkeypatch):
    story = [["Junior developer wrote it", "a long text"], ["Waiting until a model has quota again", ""]]
    container(monkeypatch, json.dumps({"problem": "quota", "summary": "No model could answer: " + "x" * 500 + " Limit 1000.", "story": story, "seconds": 1}))
    with pytest.raises(bench.NotMeasured) as e:
        bench.with_team(TASK)
    assert str(e.value).endswith("x Limit 1000.\n- Junior developer wrote it\n- Waiting until a model has quota again")


def test_the_image_holds_neither_secrets_nor_the_hidden_tests(monkeypatch):
    real, seen = subprocess.run, {}

    def start(command, **options):
        if command[0] == "git":
            return real(command, **options)
        seen.update(options)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(bench.subprocess, "run", start)
    if real(["git", "rev-parse", "HEAD"], cwd=bench.HERE.parent, capture_output=True).returncode:
        pytest.skip("this copy has no git history")
    assert bench.build_team()
    assert tarfile.open(fileobj=io.BytesIO(seen["input"][:1024])).next(), "Docker looks no further, and would not see an archive"
    names = tarfile.open(fileobj=io.BytesIO(seen["input"])).getnames()
    assert {"bench/Dockerfile", "bench/team.py", "core/swarm.py", "requirements.txt"} <= set(names)
    assert not [n for n in names if n.endswith(".env") or n.startswith("bench/tasks/")]


def test_a_wrong_merge_stays_visible(monkeypatch):
    monkeypatch.setattr(bench, "judge", lambda task, changes: (False, "FAILED hidden/test_a.py::test_one - x"))
    assert bench.note(TASK, {"files": {}, "seconds": 5, "merged": True}) == {"solved": False, "seconds": 5, "why": "Failed: test_one", "merged": True}
    assert bench.note(TASK, {"problem": "gave up", "seconds": 5, "summary": ""})["why"] == "The team stopped and asked for a person."

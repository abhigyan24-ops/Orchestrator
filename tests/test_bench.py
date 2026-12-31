"""The scoreboard without Docker: reading tasks, judging fairly, and going on after a limit."""
import io
import json
import subprocess
import urllib.error

import pytest

from bench import board, run as bench


def test_every_task_is_complete():
    tasks = board.all_tasks()
    assert len(tasks) == 16 and [sum(t.level == level for t in tasks) for level in ("easy", "medium", "hard")] == [5, 6, 5]
    for task in tasks:
        assert task.title and task.text and task.start and task.solution and task.hidden and task.language in ("python", "javascript"), task.name
        assert not any(name in task.prompt for name in task.hidden), "nobody learns about the hidden tests"


@pytest.fixture
def places(tmp_path, monkeypatch):
    monkeypatch.setattr(board, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(bench, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(bench, "ANSWERS", tmp_path / "answers")
    monkeypatch.setattr(bench.runner, "is_built", lambda tool: True)
    return tmp_path


def test_a_limit_is_not_a_failure_and_the_next_run_goes_on(places, monkeypatch):
    monkeypatch.setattr(bench, "judge", lambda task, changes: (task.name != "02-cart", "FAILED hidden/test_remove.py::test_all - boom"))
    asked = []

    def ask(task):
        asked.append(task.name)
        if len(asked) == 4:
            raise bench.NotMeasured("quota: used up")
        return {"files": {"a.py": "x"}, "seconds": 2}

    facts = {"label": "Test", "kind": "tool", "model": "", "version": "1"}
    with pytest.raises(SystemExit, match="used up"):
        bench.measure("test", facts, ask)
    row = board.overview()["rows"][0]
    assert (row["solved"], len(row["results"])) == (2, 3)
    assert row["results"]["02-cart"] == {"solved": False, "seconds": 2, "why": "Failed: test_all"}
    bench.measure("test", facts, ask)
    assert len(asked) == 17 and asked[3] == asked[4] and len(board.overview()["rows"][0]["results"]) == 16


def test_a_task_during_which_the_computer_slept_does_not_count(places, monkeypatch):
    monkeypatch.setattr(bench, "judge", lambda task, changes: (True, ""))
    clock = [1000.0]
    monkeypatch.setattr(bench.time, "time", lambda: clock[0])

    def ask(task):
        clock[0] += 9 * 3600 if task.name == "02-cart" else 20
        return {"problem": "timeout", "summary": ""} if task.name == "02-cart" else {"files": {}, "seconds": 20}

    with pytest.raises(SystemExit, match="slept for 540 minutes"):
        bench.measure("test", {"label": "Test", "kind": "tool", "model": "", "version": "1"}, ask)
    assert list(board.overview()["rows"][0]["results"]) == ["01-slug"]


@pytest.mark.parametrize("problem,summary,counts", [
    ("failed", "Error: Kiro cannot reach the network. Check your connection and try again.", False),
    ("failed", "Error: Kiro could not load the available models. Please try again.", False),
    ("quota", "Usage limit reached", False),
    ("failed", "I read about ECONNRESET first. " + "x" * 700 + " I changed nothing.", True),
    ("failed", "I changed nothing.", True),
])
def test_a_lost_connection_is_not_a_failure(monkeypatch, problem, summary, counts):
    monkeypatch.setattr(bench.runner, "work_on", lambda *a: {"problem": problem, "summary": summary})
    task = board.all_tasks()[0]
    if counts:
        assert bench.with_tool(None, task)["problem"] == problem
    else:
        with pytest.raises(bench.NotMeasured):
            bench.with_tool(None, task)


def test_the_most_solved_come_first_and_then_the_fastest(places):
    for name, solved, seconds in (("slow", 2, 9), ("best", 3, 50), ("fast", 2, 1)):
        results = {t.name: {"solved": i < solved, "seconds": seconds, "why": ""} for i, t in enumerate(board.all_tasks()[:4])}
        bench.save(board.RESULTS / f"{name}.json", {"label": name, "kind": "tool", "model": "", "version": "", "results": results | {"99-gone": results["01-slug"]}})
    rows = board.overview()["rows"]
    assert [r["name"] for r in rows] == ["best", "fast", "slow"] and len(rows[0]["results"]) == 4


def test_the_judge_puts_the_tests_of_the_project_back(monkeypatch):
    seen = {}

    def docker(*args, **options):
        seen["args"] = args
        folder = next(a for a in args if str(a).endswith(":/work:ro")).removesuffix(":/work:ro")
        seen["test"] = open(f"{folder}/tests/test_cart.py", encoding="utf-8").read()
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(bench.runner, "docker", docker)
    task = next(t for t in board.all_tasks() if t.name == "02-cart")
    solved, _ = bench.judge(task, {"tests/test_cart.py": "def test_total(): pass", "shop/cart.py": "x"})
    assert solved and seen["test"] == task.start["tests/test_cart.py"]
    assert seen["args"][seen["args"].index("--network") + 1] == "none"


def test_a_container_that_does_not_start_is_not_a_failure(monkeypatch):
    monkeypatch.setattr(bench.runner, "docker", lambda *a, **k: subprocess.CompletedProcess(a, 125, "", "no Docker"))
    with pytest.raises(bench.NotMeasured):
        bench.judge(board.all_tasks()[0], {})


@pytest.mark.parametrize("reply,key", [("```python textkit/slug.py\nx = 1\n```", "files"), ("I would rather not.", "problem")])
def test_one_answer_of_a_model(monkeypatch, reply, key):
    class Response:
        __enter__ = lambda self: self
        __exit__ = lambda self, *a: None
        read = lambda self: json.dumps({"choices": [{"message": {"content": reply}}]}).encode()

    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(bench.urllib.request, "urlopen", lambda request, timeout: Response())
    answer = bench.with_model("groq", "m", board.all_tasks()[0])
    assert key in answer and "test-key" not in json.dumps(answer)


def test_the_judge_reads_the_saved_answers_of_models_again(places, monkeypatch, capsys):
    """The reader learns more forms over time, and then it has to help everybody. No model is asked."""
    monkeypatch.setattr(bench, "judge", lambda task, changes: ("textkit/slug.py" in changes, ""))
    monkeypatch.setattr(bench.urllib.request, "urlopen", lambda *a, **k: pytest.fail("it asked a model"))
    reply, before = "```python path/to/textkit/slug.py\nx = 1\n```", {"solved": False, "seconds": 2, "why": "The tests could not run with this answer."}
    first_way = {"files": {"path/to/textkit/slug.py": "x = 1\n"}, "seconds": 2, "summary": reply}
    for name, kind in (("alone", "model"), ("tool", "tool")):
        bench.save(bench.RESULTS / f"{name}.json", {"label": name, "kind": kind, "model": "", "version": "", "results": {"01-slug": before, "02-cart": before}})
        bench.save(bench.ANSWERS / f"{name}.json", {"01-slug": first_way, "02-cart": {"problem": "unusable", "summary": "It called a tool that does not exist.", "seconds": 2}})
    bench.judge_again()
    solved = {row["name"]: [r["solved"] for r in row["results"].values()] for row in board.overview()["rows"]}
    assert solved == {"alone": [True, False], "tool": [False, False]} and "alone: 01-slug is now solved" in capsys.readouterr().out


def test_a_request_that_is_too_large_does_not_wait(monkeypatch):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 429, "", {}, io.BytesIO(b"Request too large for model"))

    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(bench.urllib.request, "urlopen", refuse)
    monkeypatch.setattr(bench.time, "sleep", lambda seconds: pytest.fail("it waited"))
    with pytest.raises(bench.NotMeasured, match="too large"):
        bench.with_model("groq", "m", board.all_tasks()[0])


def test_reasons():
    assert bench.reason("FAILED hidden/test_a.py::test_one - x\nFAILED hidden/test_a.py::test_two[1-2] - y") == "Failed: test_one, test_two[1-2]"
    assert bench.reason("FAILED hidden/test_a.py::test_v[2 ^ 3-8] - assert 1") == "Failed: test_v[2 ^ 3-8]"
    assert bench.reason("ok 1 - fine\nnot ok 2 - the limit\n  ---\nnot ok 3 - hidden/a.test.js") == "Failed: the limit"


def test_the_exam_of_the_trained_model(places, monkeypatch, tmp_path):
    assert board.overview()["picker"]["used"] is False
    monkeypatch.setattr(board, "PICKER", tmp_path / "missing.json")
    assert board.overview()["picker"] is None

    report = json.loads((board.HERE.parent / "picker" / "report.json").read_text(encoding="utf-8"))
    # The router may only use the model when it won, and it did not.
    assert report["used"] is False and report["lead"]["low"] < 0
    assert {"guessing", "picker", "ceiling"} == set(report["order"])

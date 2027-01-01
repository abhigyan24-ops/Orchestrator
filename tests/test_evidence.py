"""Shortcuts that a program can see, and the part of the pull request that says what was checked."""
import pytest

from core.evidence import fewer_checks, report, swallowed_errors, switched_off
from core.models import TaskStatus
from tests.local_github import LocalGitHub
from tests.test_run import BAD, FIX, GOOD, YES, bench, change  # noqa: F401

OLD = "def test_a():\n    assert f(1) == 1\n    assert f(2) == 2\n"


@pytest.mark.parametrize("path, text, off", [
    ("tests/test_a.py", "@pytest.mark.skip(reason='later')\ndef test_a():\n    assert f(1)\n", True),
    ("tests/test_a.py", "def test_a():\n    pytest.skip('no')\n", True),
    ("tests/test_a.py", OLD, False),
    ("tests/test_a.py", "def test_skip():\n    assert skip(1)  # pytest.skip( is not used\n", False),
    ("a.test.js", "describe('a', () => {\n  it.skip('b', () => {});\n});\n", True),
    ("a.test.js", "it('skips', () => { list.skip(2); });\n", False),
    ("lib/a.js", "test.skip('b');\n", False),                       # not a test file
])
def test_switched_off_tests_are_seen(path, text, off):
    assert bool(switched_off({path: None}, {path: text})) is off
    assert not switched_off({path: text}, {path: text + "\n"}), "what was skipped before is not the change's fault"


def test_older_tests_that_check_less():
    path = "tests/test_a.py"
    less = "def test_a():\n    assert f(1) == 1\n"
    assert fewer_checks({path: OLD}, {path: less}) == [path]
    assert not fewer_checks({path: less}, {path: OLD}) and not fewer_checks({path: None}, {path: less}) and not fewer_checks({path: OLD}, {path: None})


@pytest.mark.parametrize("path, text, quiet", [
    ("a.py", "try:\n    f()\nexcept Exception:\n    pass\n", True),
    ("a.py", "try:\n    f()\nexcept:\n    pass\n", True),
    ("a.py", "try:\n    f()\nexcept FileNotFoundError:\n    pass\n", False),
    ("a.py", "try:\n    f()\nexcept Exception as e:\n    log(e)\n", False),
    ("a.py", "def broken(:\n", False),
    ("a.js", "try { f(); } catch (e) { }\n", True),
    ("a.js", "try { f(); } catch (e) { log(e); }\n", False),
])
def test_ignored_errors_are_seen(path, text, quiet):
    assert bool(swallowed_errors({path: None}, {path: text})) is quiet
    assert not swallowed_errors({path: text}, {path: text})


def test_the_report_says_what_nobody_checked():
    full = report({"tests": (True, "3 passed in 0.1s"), "examined": True, "review": "approved (x/gemini-1)"},
                  {"code": "x", "passed": True, "wrong": ["a"]}, 2, {}, {})
    assert "Tests: passed (3)" in full and "apart from 1 that the task does not demand" in full and "Versions written: 2" in full
    assert "Look at this yourself" not in full
    poor = report({"tests": (False, "1 failed, 3 passed"), "examined": True}, {"code": ""}, 4, {"t/test_a.py": OLD}, {"t/test_a.py": "def test_a(): pass\n"})
    assert "Tests: **failed**\n" in poor
    for missing in ("nobody wrote checks from the task alone", "no second model reviewed it", "older tests check less than before in `t/test_a.py`"):
        assert missing in poor
    assert "nobody could decide" in report({"tests": (True, "")}| {"examined": True}, {"code": "x", "passed": False, "wrong": []}, 1, {}, {})


async def test_a_pull_request_shows_its_evidence(bench):
    bench.play([GOOD])
    task = await bench.run()
    assert task.status == TaskStatus.DONE
    body = LocalGitHub.pulls[1]["body"]
    assert "Tests: passed (2)" in body and "Review by another model: approved (test/gemini-1)" in body


async def test_a_skipped_test_has_to_run(bench):
    skipped = GOOD.replace("def test_mul", "@pytest.mark.skip\ndef test_mul").replace("from app import mul", "import pytest\nfrom app import mul")
    unskip = "```python tests/test_mul.py\nfrom app import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n```"
    bench.play([skipped, unskip])
    assert (await bench.run()).status == TaskStatus.DONE
    assert "skips tests in tests/test_mul.py" in bench.models.prompts["developer"][1]


async def test_when_it_stays_skipped_a_person_decides(bench):
    skipped = GOOD.replace("def test_mul", "@pytest.mark.skip\ndef test_mul").replace("from app import mul", "import pytest\nfrom app import mul")
    note = "```python app.py\n<<<<<<< SEARCH\n    return a * b\n=======\n    return b * a\n>>>>>>> REPLACE\n```"
    bench.play([skipped, note])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and "it skips tests in tests/test_mul.py" in task.result_summary


async def test_the_same_wrong_version_is_not_tested_twice(bench, monkeypatch):
    from core import swarm
    monkeypatch.setattr(swarm, "MAX_ATTEMPTS", 4)
    monkeypatch.setattr(swarm, "FRESH_START", 9)
    worse = FIX.replace("def mul(a, b):\n    return a * b", "def mul(a, b):\n    return a - b")
    back = worse.replace("return a + b", "return a * 1 + b").replace("return a - b", "return a + b").replace("return a * 1 + b", "return a - b")
    good = back.replace("return a + b", "return a * b")
    bench.play([BAD, worse, back, good.replace("return a - b", "return a + b")])
    task = await bench.run()
    assert "exactly the same as in a version that failed" in bench.models.prompts["developer"][3]
    assert task.status == TaskStatus.DONE, task.result_summary


async def test_tests_that_prove_nothing_do_not_count(bench):
    """Nobody wrote independent checks here, and the only new test passes without the change as well."""
    idle = GOOD.replace("from app import mul", "from app import add").replace("assert mul(2, 3) == 6", "assert add(2, 3) == 5")
    bench.play([idle])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and "nothing tests what it does" in task.result_summary
    assert "also pass without the change" in LocalGitHub.pulls[1]["body"]


def test_the_code_from_before_is_what_gets_tested(tmp_path):
    from core.qa_runner import PROVES_NOTHING, _run_in_copy
    (tmp_path / "a.py").write_text("def f():\n    return 2\n")
    (tmp_path / "new.py").write_text("X = 1\n")
    (tmp_path / "test_a.py").write_text("from a import f\n\n\ndef test_f():\n    assert f() == 2\n")
    after = {name: (tmp_path / name).read_text() for name in ("a.py", "new.py", "test_a.py")}
    old = {"a.py": "def f():\n    return 1\n", "new.py": None, "test_a.py": None}
    passed, output = _run_in_copy(str(tmp_path), after, old)
    assert passed and PROVES_NOTHING not in output
    passed, output = _run_in_copy(str(tmp_path), after, old | {"a.py": "def f():\n    return 1 + 1\n"})
    assert passed and output.endswith(PROVES_NOTHING)
    assert (tmp_path / "a.py").read_text() == after["a.py"] and (tmp_path / "new.py").exists(), "only the copy is changed"

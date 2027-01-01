"""The checks of somebody who has not seen the change. Real tests and real runs, played models."""
import json

import pytest

from core import events, examiner, progress, qa_runner, swarm
from core.models import TaskStatus
from core.pm_llm import NoModelAvailable, Reply
from core.router import Model
from tests.test_run import FILES, FIX, GOOD, NO, YES, bench, change  # noqa: F401

TASK = "Add `mul(a, b)`. It returns the product of both numbers. A text longer than `limit` is cut."


@pytest.mark.parametrize("words,found", [
    ("It returns the product of both numbers.", True), ("it returns the PRODUCT", True), ("Add mul(a, b) ... product of both numbers", True),
    ("It returns the sum of both numbers.", False), ("", False), ("a", False), ("... …", False),
])
def test_a_sentence_has_to_be_in_the_task(words, found):
    assert examiner.is_quoted(words, TASK) == found


def test_the_language_of_a_change():
    assert [examiner.language_of(p) for p in (["a.py", "b.js"], ["lib/a.mjs"], ["a.css", "README.md"], [])] == ["py", "js", "", ""]


async def test_the_checks_run_next_to_the_change_and_leave_nothing(tmp_path):
    (tmp_path / "app.py").write_text(FILES["app.py"])
    code = "from app import add\n\n\ndef test_right():\n    assert add(1, 2) == 3\n\n\ndef test_wrong():\n    assert add(1, 2) == 4\n"
    passed, output, failed = await qa_runner.run_checks(str(tmp_path), "tests/test_examiner.py", code)
    assert (passed, failed) == (False, ["test_wrong"]) and "assert 3 == 4" in output
    assert (await qa_runner.run_checks(str(tmp_path), "tests/test_examiner.py", code.replace("== 4", "== 3")))[::2] == (True, [])
    passed, _, failed = await qa_runner.run_checks(str(tmp_path), "tests/test_examiner.py", "from app import nothing\n" + code)
    assert not passed and failed == [] and [p.name for p in tmp_path.iterdir()] == ["app.py"]


async def test_the_names_of_failed_checks_in_javascript(tmp_path):
    (tmp_path / "x.js").write_text("module.exports = { one: () => 1 };\n")
    code = "const test = require('node:test');\nconst assert = require('node:assert');\nconst { one } = require('../x.js');\ntest('is one', () => assert.equal(one(), 1));\ntest('is two', () => assert.equal(one(), 2));\n"
    passed, _, failed = await qa_runner.run_checks(str(tmp_path), "tests/examiner.test.js", code)
    assert not passed and failed == ["is two"]


def played(monkeypatch, *replies):
    left, asked = list(replies), []

    async def call(messages, role, **options):
        asked.append((role, options.get("avoid_family", ""), messages[-1]["content"]))
        reply = left.pop(0)
        if reply is None:
            raise NoModelAvailable("nobody", temporary=False)
        return Reply(reply, Model("test", "gemini-1"), finished=True)

    monkeypatch.setattr(examiner, "call_llm", call)
    return asked


async def test_only_what_the_task_demands_counts(monkeypatch):
    verdicts = [
        {"name": "test_product", "words": "It returns the product of both numbers", "worked_out": "2 * 3 = 6", "right": True},
        {"name": "test_sum", "words": "It returns the sum", "worked_out": "5", "right": True},          # not in the task
        {"name": "test_text", "words": "longer than `limit` is cut", "right": False},
        {"name": "test_unknown", "words": "It returns the product of both numbers", "right": True}]
    asked = played(monkeypatch, None, json.dumps({"checks": verdicts}))
    right = await examiner.confirm(TASK, "code", "output", ["test_product", "test_sum", "test_text"], "gpt")
    assert list(right) == ["test_product"] and "2 * 3 = 6" in right["test_product"]
    assert [family for _, family, _ in asked] == ["gpt", ""], "another family first, then anybody"
    for reply in (None, "I think all are right.", '{"checks": "yes"}'):
        played(monkeypatch, *([None, None] if reply is None else [reply]))
        assert not await examiner.confirm(TASK, "code", "output", ["test_product"], "gpt")


async def test_checks_without_a_check_are_not_used(monkeypatch):
    for reply in ("I cannot do that.", "```python tests/test_examiner.py\nx = 1\nprint('nothing is checked here')\n```"):
        played(monkeypatch, reply)
        assert await examiner.write_checks(TASK, "", "py", "gpt") is None
    played(monkeypatch, "```python tests/test_examiner.py\nfrom app import mul\n\ndef test_a():\n    assert mul(2, 3) == 6\n```")
    code, by = await examiner.write_checks(TASK, "", "py", "gpt")
    assert "mul(2, 3) == 6" in code and by == "test/gemini-1"
    played(monkeypatch, "Here they are:\n```python\nx = 1\n```\nand\n```python\nfrom app import mul\n\ndef test_a():\n    assert mul(2, 3) == 6\n```\n")
    assert "mul(2, 3) == 6" in (await examiner.write_checks(TASK, "", "py", "gpt"))[0], "there is only one file, so its name may be missing"
    played(monkeypatch, "```python\nfrom app import mul\n\ndef test_a():\n    assert mul(2, 3) == 6\n")
    assert await examiner.write_checks(TASK, "", "py", "gpt"), "the model ended by itself, so only the last line is missing"


@pytest.mark.parametrize("language, answer, kept", [
    ("py", "Here:\n```python tests/test_examiner.py\nimport pytest\n\ndef test_a():\n    assert f(1) == 1\n\n@pytest.mark.parametrize('n', [\n    1,\n])\ndef test_b(n):\n    assert f(", "import pytest\n\ndef test_a():\n    assert f(1) == 1\n"),
    ("js", "```javascript\nconst { f } = require('../f.js');\ntest('a', () => {\n  assert.ok(f(1));\n});\n\ntest('b', () => {\n  ass", "const { f } = require('../f.js');\ntest('a', () => {\n  assert.ok(f(1));\n});\n"),
    ("py", "```python\nimport pytest\n\ndef test_a():\n    assert f(", ""),
    ("py", "```python tests/test_examiner.py\ndef test_a():\n    assert f(1)\n```\nAnd one more", "def test_a():\n    assert f(1)"),
])
def test_the_complete_tests_of_an_answer_that_was_cut_off_are_kept(language, answer, kept):
    assert examiner.code_in(answer, False, language).strip() == kept.strip()


# ---- In a whole run ----

CHECK = "```python tests/test_examiner.py\nfrom app import mul\n\n\ndef test_product():\n    assert mul(2, 3) == {}\n```"
WRONG = change("a + b", expected=5)          # its own test agrees with the mistake
REPAIR = ("```python app.py\n<<<<<<< SEARCH\ndef mul(a, b):\n    return a + b\n=======\ndef mul(a, b):\n    return a * b\n>>>>>>> REPLACE\n```\n"
          "```python tests/test_mul.py\nfrom app import mul\n\n\ndef test_mul():\n    assert mul(2, 3) == 6\n```")
RIGHT = json.dumps({"checks": [{"name": "test_product", "words": "Add mul(a, b) that multiplies.", "worked_out": "2 * 3 = 6", "right": True}]})


@pytest.fixture
def exam(bench, monkeypatch):  # noqa: F811
    monkeypatch.setattr(swarm, "EXAMINER", True)
    return bench


async def test_a_mistake_that_the_writer_tested_as_right_is_found(exam, monkeypatch):
    asked = played(monkeypatch, CHECK.format(6), RIGHT)
    exam.play([WRONG, REPAIR], [YES])
    task = await exam.run()
    assert task.status == TaskStatus.DONE and "return a * b" in exam.show("app.py")
    assert "test_examiner" not in exam.show("tests"), "the checks do not belong to the change"
    role, _, seen = asked[0]
    assert role == "examiner" and "return a + b" in seen and "def mul" not in seen, "it sees the project, but not the change"
    assert "def mul(a, b)" not in asked[1][2], "the arbiter does not see the change either"
    assert "2 * 3 = 6" in exam.models.prompts["developer"][1] and len(asked) == 2, "the checks are written once and run again after the repair"
    assert [m for m in [e["message"] for e in await events.history(task.id)] if "ndependent" in m] == ["Independent checks: 1 failed", "Independent checks passed"]


async def test_a_wrong_check_does_not_hold_up_good_work(exam, monkeypatch):
    asked = played(monkeypatch, CHECK.format(7), json.dumps({"checks": [{"name": "test_product", "words": "that multiplies", "worked_out": "6, not 7", "right": False}]}))
    exam.play([GOOD], [YES])
    assert (await exam.run()).status == TaskStatus.DONE and len(asked) == 2


async def test_without_an_examiner_everything_goes_on(exam, monkeypatch):
    played(monkeypatch, None, None)
    exam.play([GOOD], [YES])
    assert (await exam.run()).status == TaskStatus.DONE


async def test_the_checks_survive_an_interruption(exam, monkeypatch):
    async def later():
        raise NoModelAvailable("limit", temporary=True)

    asked = played(monkeypatch, CHECK.format(6))
    exam.play([GOOD], [later, YES])
    task = await exam.run()
    assert task.status == TaskStatus.WAITING_QUOTA and "mul(2, 3)" in (await progress.load(task.id))["checks"]["code"]
    monkeypatch.setattr(swarm.router, "can_go_on", lambda number: True)
    assert (await exam.go_on(task.id)).status == TaskStatus.DONE and len(asked) == 1


# ---- The reviewer has to prove what it says ----

def rejects(proof):
    return json.dumps({"status": "REJECTED", "feedback": "mul(2, 3) gives 5", "proof": proof})


PROOF = "```python\nfrom app import mul\n\n\ndef test_it():\n    assert mul(2, 3) == 6\n```"


async def test_a_reviewer_whose_own_test_passes_decides_again(bench):
    bench.play([GOOD], [rejects(PROOF), YES])
    task = await bench.run()
    assert task.status == TaskStatus.DONE and task.retry_count == 0, task.result_summary
    first, second = bench.models.prompts["reviewer"]
    assert "refuted" not in first and "refuted" in second and "mul(2, 3) == 6" in second


async def test_a_reviewer_may_insist(bench):
    bench.play([GOOD, FIX], [rejects(PROOF), NO])
    assert (await bench.run()).status == TaskStatus.TESTS_FAILED and len(bench.models.prompts["reviewer"]) == 2


@pytest.mark.parametrize("arbiter", [json.dumps({"checks": [{"name": "test_it", "words": "Add mul(a, b) that multiplies.", "worked_out": "2 * 3 = 6", "right": True}]}), None])
async def test_a_proof_that_fails_goes_to_the_bug_fixer(bench, monkeypatch, arbiter):
    played(monkeypatch, *([arbiter] if arbiter else [None, None]))
    bench.play([WRONG, REPAIR], [rejects(PROOF), YES])
    assert (await bench.run()).status == TaskStatus.DONE
    seen = bench.models.prompts["developer"][1]
    assert "This test of the reviewer fails" in seen and "mul(2, 3) == 6" in seen and "assert 5 == 6" in seen


async def test_a_proof_that_demands_what_the_task_does_not_say_is_refuted(bench, monkeypatch):
    """Correct code was thrown away because a reviewer invented a rule."""
    played(monkeypatch, json.dumps({"checks": [{"name": "test_it", "words": "mul(a, b) rounds to tens", "worked_out": "", "right": True}]}))
    bench.play([GOOD], [rejects(PROOF.replace("== 6", "== 10")), YES])
    task = await bench.run()
    assert task.status == TaskStatus.DONE and task.retry_count == 0, task.result_summary
    assert "demands something that the task does not say" in bench.models.prompts["reviewer"][1]


NOTHING = json.dumps({"checks": []})


def checks_of(body):
    return f"```python tests/test_examiner.py\nfrom app import mul\n\n\n{body}\n```"


async def test_a_crash_counts_whatever_the_arbiter_says(exam, monkeypatch):
    """`parse_size("512")` broke, a weak arbiter waved all six failed checks away, and the change was merged."""
    code = "def test_product():\n    assert mul(2, 3) == 6"
    played(monkeypatch, checks_of(code), NOTHING)
    exam.play([change("a.times(b)").rpartition("```python tests")[0], GOOD.rpartition("```python tests")[0].replace("    return a + b\n=======\n    return a + b\n\n\ndef mul(a, b):\n", "    return a.times(b)\n=======\n")],
              [YES], tester=["I have no idea."] * 2)
    task = await exam.run()
    assert "AttributeError" in exam.models.prompts["developer"][1] and "nobody wants" in exam.models.prompts["developer"][1]
    assert task.status == TaskStatus.DONE, task.result_summary


async def test_most_checks_fail_so_a_person_decides(exam, monkeypatch):
    code = "\n\n\n".join(f"def test_{n}():\n    assert mul(2, 3) == {n}" for n in (6, 7, 8))
    played(monkeypatch, checks_of(code), NOTHING)
    exam.play([GOOD], [YES])
    task = await exam.run()
    assert task.status == TaskStatus.PENDING and "most of the independent checks fail" in task.result_summary


async def test_nothing_is_merged_that_nothing_tested(bench):
    bench.play([GOOD.rpartition("```python tests")[0]], [YES], tester=["I have no idea."])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and "nothing tests what it does" in task.result_summary


async def no_checks(run):
    return ""


async def test_correct_code_is_not_bent_to_fit_a_wrong_test(bench, monkeypatch):
    monkeypatch.setattr(swarm, "EXAMINER", True)
    monkeypatch.setattr(swarm, "_examine", no_checks)
    asked = played(monkeypatch, json.dumps({"checks": [{"name": "test_mul", "words": "", "worked_out": "2 * 3 = 6", "right": False}]}))
    bench.play([change("a * b", expected=7), change("a * b").split("```", 2)[2].strip()], [YES])
    task = await bench.run()
    assert task.status == TaskStatus.DONE, task.result_summary
    assert asked[0][0] == "arbiter" and not bench.models.prompts.get("analyst")
    assert "do not bend the code" in bench.models.prompts["developer"][1] and "test_mul" in bench.models.prompts["developer"][1]


@pytest.mark.parametrize("answer", [json.dumps({"checks": [{"name": "test_mul", "words": "Add mul(a, b) that multiplies", "worked_out": "6", "right": True}]}), None])
async def test_an_own_test_that_is_right_or_undecided_goes_to_the_analyst(bench, monkeypatch, answer):
    monkeypatch.setattr(swarm, "EXAMINER", True)
    monkeypatch.setattr(swarm, "_examine", no_checks)
    played(monkeypatch, *([answer] if answer else [None, None]))
    bench.play([change("a + b"), FIX], [YES])
    task = await bench.run()
    assert task.status == TaskStatus.DONE and bench.models.prompts["analyst"], task.result_summary


async def test_the_analyst_knows_which_tests_nobody_has_checked(bench):
    bench.play([change("a * b", expected=7), change("a * b").split("```", 2)[2].strip()], [YES])
    await bench.run()
    assert "can be wrong: tests/test_mul.py" in bench.models.prompts["analyst"][0]


@pytest.mark.parametrize("proof", ["", None, 5, "I just think so", "def broken(:\n    assert 1 == 2", "import nothing_here\n\ndef test_a():\n    assert 1 == 2"])
async def test_a_proof_that_cannot_run_changes_nothing(bench, proof):
    bench.play([GOOD, FIX], [rejects(proof), YES])
    task = await bench.run()
    assert len(bench.models.prompts["reviewer"]) == 1 and len(bench.models.prompts["developer"]) == 2, task.result_summary


async def test_a_check_that_nobody_could_decide_about_is_asked_again(exam, monkeypatch):
    asked = played(monkeypatch, CHECK.format(6), None, None, RIGHT)
    exam.play([WRONG, REPAIR], [NO, YES])
    assert (await exam.run()).status == TaskStatus.DONE and asked[0][0] == "examiner"

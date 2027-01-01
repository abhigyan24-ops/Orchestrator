"""Node's test runner can end with 0 although nothing was tested. That must never count as passed."""
import json
import shutil

import pytest

from core.qa_runner import node_problem, run_checks, run_test_suite

NO_DATABASE = True
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="needs Node")

LOAD = "const { describe, it, test } = require('node:test');\nconst assert = require('node:assert');\n"
BROKEN_GROUP = LOAD + "describe('a', () => { beforeAll(() => {}); it('b', () => { assert.strictEqual(f(1), 2); }); });\n"
NO_TEST = LOAD + "function never() { assert.strictEqual(1, 2); }\n"
GOOD = LOAD + "describe('a', () => { it('b', () => { assert.strictEqual(1 + 1, 2); }); });\ntest.todo('later');\ntest.skip('not ok 3', () => {});\n"


@needs_node
@pytest.mark.parametrize("script", [None, "node --test a.test.js", "node --test --test-reporter=spec a.test.js"])
def test_a_group_that_breaks_before_its_first_test_fails(tmp_path, script):
    (tmp_path / "a.test.js").write_text(BROKEN_GROUP)
    if script:
        (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": script}}))
    passed, output = run_test_suite(str(tmp_path))
    assert not passed and "beforeAll is not defined" in output


@needs_node
@pytest.mark.parametrize("script", [None, "node --test a.test.js"])
def test_good_tests_still_pass(tmp_path, script):
    (tmp_path / "a.test.js").write_text(GOOD)
    if script:
        (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": script}}))
    passed, output = run_test_suite(str(tmp_path))
    assert passed, output


@needs_node
async def test_checks_that_break_before_they_start_did_not_pass(tmp_path):
    passed, _, failed = await run_checks(str(tmp_path), "checks.test.js", BROKEN_GROUP)
    assert not passed and failed == ["a"]


def test_what_node_says():
    assert node_problem("not ok 1 - a\n# tests 0\n")
    assert node_problem("# tests 0\n") and node_problem("\u2139 tests 0\n")
    assert not node_problem("# tests 0\n", all_files=False)
    assert not node_problem("not ok 1 - a # TODO later\nok 2 - b\n# tests 2\n")
    assert not node_problem("\u2716 3 problems (0 errors, 3 warnings)\nok 1 - a\n# tests 1\n")

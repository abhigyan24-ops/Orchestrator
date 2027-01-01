"""Which new lines a test reached, found out while the tests run."""
import json
import os
import shutil

import pytest

from core import qa_runner, reached
from core.qa_runner import run_checks, run_test_suite, verify_and_run_task_tests
from core.reached import Reached, for_models, in_words

NO_DATABASE = True
CART = """import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from decimal import Decimal


def total(prices: list[int],
          code: str = "",
          *,
          gift: bool = False) -> int:
    \"\"\"The sum
    of all prices.\"\"\"
    if code:
        # a comment

        raise ValueError(
            code)
    if gift:
        return 0
    return sum(
        prices,
    )


class Box:
    size: int = 3
    name: str

    def open(self):
        return os.sep


if __name__ == "__main__":
    print(total([1]))
"""
MATH = """'use strict';
// \U0001f600 a sign that counts as two

function sign(x) {
    if (x < 0) {
        return 'minus';
    } else {
        return 'plus';
    }
}

/* a longer
 * comment */
function never() {
    return 1;
}

module.exports = { sign, never };
"""


def put(folder, files):
    for path, text in files.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(text, encoding="utf-8", newline="")


def test_python_names_the_new_lines_that_no_test_reached(tmp_path):
    files = {"shop/__init__.py": "", "shop/cart.py": CART, "tests/test_cart.py": "from shop.cart import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n"}
    put(tmp_path / "repo", files)
    watch = Reached(files | {"shop/gone.py": None})
    passed, output = run_test_suite(str(tmp_path / "repo"), watch=watch)
    assert passed, output
    gaps, looked_at = watch.gaps({})
    assert gaps == {"shop/cart.py": [(17, 18), (20, 20), (31, 31)]}, "no comment, no type, no docstring, and not what only a start by hand runs"
    assert looked_at > 12 and os.listdir(tmp_path) == ["repo"]
    assert in_words(gaps) == "`shop/cart.py` 17–18, 20 and 31"
    assert for_models(gaps, files, 2) == "shop/cart.py 17: raise ValueError(\nshop/cart.py 18: code)\nand 2 more lines"

    # Only new lines count
    old = CART.replace("    if gift:\n        return 0\n", "")
    assert watch.gaps({"shop/cart.py": old})[0] == {"shop/cart.py": [(20, 20)]}
    assert watch.gaps({"shop/cart.py": CART}) == ({}, 0)


def test_programs_that_a_test_starts_count_as_well(tmp_path):
    files = {"tool.py": "import sys\n\nif len(sys.argv) > 1:\n    print('hello')\nelse:\n    print('nobody')\n", "unused.py": "x = 1\n",
             "tests/test_tool.py": "import subprocess, sys\n\n\ndef test_it():\n    assert subprocess.check_output([sys.executable, 'tool.py', 'a']).split() == [b'hello']\n"}
    put(tmp_path / "repo", files)
    watch = Reached(files)
    passed, output = run_test_suite(str(tmp_path / "repo"), watch=watch)
    assert passed, output
    assert watch.gaps({})[0] == {"tool.py": [(6, 6)], "unused.py": [(1, 1)]}


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
@pytest.mark.parametrize("own_script", [False, True])
def test_node_names_them_too(tmp_path, own_script):
    test = "const test = require('node:test');\nconst assert = require('node:assert');\nconst { sign } = require('../lib/math.js');\ntest('a', () => assert.equal(sign(1), 'plus'));\n"
    files = {"lib/math.js": MATH, "lib/alone.js": "exports.a = 1;\n", "tests/math.test.js": test}
    put(tmp_path / "repo", files | ({"package.json": json.dumps({"scripts": {"test": "node --test"}})} if own_script else {}))
    watch = Reached(files)
    passed, output = run_test_suite(str(tmp_path / "repo"), watch=watch)
    assert passed, output
    assert watch.gaps({})[0] == {"lib/math.js": [(6, 6), (14, 15)]}, "nothing is claimed about a file that Node never saw"


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
@pytest.mark.asyncio
async def test_independent_checks_reach_further(tmp_path):
    test = "const test = require('node:test');\nconst assert = require('node:assert');\nconst { sign, never } = require('../lib/math.js');\n"
    files = {"lib/math.js": MATH, "tests/math.test.js": test + "test('a', () => assert.equal(sign(1), 'plus'));\n"}
    put(tmp_path / "repo", files)
    watch = Reached(files)
    passed, output = await verify_and_run_task_tests(str(tmp_path / "repo"), files, {"lib/math.js": None, "tests/math.test.js": None}, watch)
    assert passed, output
    passed, output, _ = await run_checks(str(tmp_path / "repo"), "tests/examiner.test.js", test + "test('b', () => { assert.equal(sign(-1), 'minus'); assert.equal(never(), 1); });\n", watch)
    assert passed, output
    assert watch.gaps({}) == ({}, 9)


@pytest.mark.parametrize("seconds, second, kinds, unsure", [(1, 0, [None, "watch"], False), (1, 1, [None, "watch"], True), (31, 0, [None], True)])
def test_a_test_that_measures_time_does_not_notice_the_notes_of_node(monkeypatch, tmp_path, seconds, second, kinds, unsure):
    put(tmp_path, {"a.test.js": "assert.equal(f(1), 2);\n"})
    runs, clock = [], [0]

    def run(command, cwd, watch=None, **_):
        runs.append("watch" if watch else None)
        clock[0] += seconds
        return second if watch else 0, "# pass 1" if not watch else "too slow"

    monkeypatch.setattr(qa_runner, "execute_test_command", run)
    monkeypatch.setattr(qa_runner.time, "monotonic", lambda: clock[0])
    watch = Reached({"a.js": "let a = 1;\n"})
    passed, output = run_test_suite(str(tmp_path), watch=watch)
    assert passed and "too slow" not in output and runs == kinds and watch.unsure is unsure


def notes(tmp_path, watch, scripts=None, lines=None):
    env = {}
    watch.begin(str(tmp_path), str(tmp_path), env)
    if lines is not None:
        (tmp_path / "reached/lines").write_text(lines)
    if scripts is not None:
        (tmp_path / "reached_by_node").mkdir()
        (tmp_path / "reached_by_node/coverage-1.json").write_text(scripts if isinstance(scripts, str) else json.dumps({"result": scripts}))
    watch.end(str(tmp_path), str(tmp_path))
    return env


def test_notes_about_a_translated_file_say_nothing(tmp_path):
    watch = Reached({"a.js": "let a = 1;\n"})
    part = {"startOffset": 0, "endOffset": 99, "count": 0}
    env = notes(tmp_path, watch, [{"url": (tmp_path / "a.js").as_uri(), "functions": [{"functionName": "", "ranges": [part]}]}, {"url": "node:fs", "functions": []}])
    assert watch.gaps({}) == ({}, 0) and "PYTHONPATH" not in env
    part["endOffset"] = 11
    (tmp_path / "again").mkdir()
    watch = Reached({"a.js": "let a = 1;\n"})
    notes(tmp_path / "again", watch, [{"url": (tmp_path / "again/a.js").as_uri(), "functions": [{"functionName": "", "ranges": [part]}]}])
    assert watch.gaps({}) == ({"a.js": [(1, 1)]}, 1)


@pytest.mark.parametrize("scripts, lines", [("not json", None), ("[" * 100_000, None), ('{"result": [{"url": 5}]}', None), (None, "x" * 100)])
def test_strange_notes_stop_every_claim(tmp_path, monkeypatch, scripts, lines):
    monkeypatch.setattr(reached, "TOO_LARGE", 99 if lines else 8_000_000)
    watch = Reached({"a.js": "let a = 1;\n", "b.py": "b = 1\n"})
    watch.reached = {"b.py": set()}
    assert watch.gaps({})[0] == {"b.py": [(1, 1)]}
    notes(tmp_path, watch, scripts, lines)
    assert watch.gaps({}) == ({}, 0)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs pipes")
def test_the_tested_code_cannot_lead_the_server_astray(tmp_path):
    """It can write into the folder of the notes. A pipe would stop the server forever, and /dev/zero never ends."""
    for n, trap in enumerate((os.mkfifo, lambda p: os.symlink("/dev/zero", p), lambda p: os.symlink(tmp_path / "secret", p), os.mkdir)):
        place, watch = tmp_path / str(n), Reached({"b.py": "b = 1\n"})
        place.mkdir()
        (tmp_path / "secret").write_text("b.py:1\n")
        watch.begin(str(place), str(place), {})
        trap(place / "reached/lines")
        watch.end(str(place), str(place))
        assert watch.gaps({}) == ({}, 0)


def test_many_places_are_cut_short():
    gaps = {"a.py": [(n, n) for n in range(1, 20, 2)], **{f"b{n}.py": [(1, 2)] for n in range(9)}}
    assert in_words(gaps, 3) == "`a.py` 1, 3, 5 and 7 more places; `b0.py` 1–2; `b1.py` 1–2; and 7 more files"

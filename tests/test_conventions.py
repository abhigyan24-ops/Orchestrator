import shutil
import subprocess

import pytest

from core.conventions import check_loading, loaded, tidy, with_imports, with_right_names, with_right_paths, with_runner_names, without_expect
from core.edits import EditError, apply_changes, parse_changes

NO_DATABASE = True

OLD = "'use strict';\nconst assert = require('node:assert');\n\ndescribe('a', () => {\n  beforeEach(() => {});\n  it('b', () => { assert.ok(true); });\n});\n"
NEW = "import assert from 'node:assert';\n\ntest('b', () => { assert.ok(true); });\n"


@pytest.mark.parametrize("path, text, package, line", [
    ("a.test.js", OLD, {}, "const { describe, it, beforeEach } = require('node:test');"),
    ("a.test.js", NEW, {"type": "module"}, "import { test } from 'node:test';"),
    ("a.test.mjs", "it('b', () => {});\n", {}, "import { it } from 'node:test';"),
    ("a.test.cjs", "it('b', () => {});\n", {"type": "module"}, "const { it } = require('node:test');"),
    ("a.test.js", "const test = require('node:test');\ndescribe('a', () => { test('b', () => {}); });\n", {}, "const { describe } = require('node:test');"),
    ("a.test.js", OLD, {"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}, "const { describe, it, beforeEach } = require('node:test');"),
])
def test_a_forgotten_line_is_added(path, text, package, line):
    assert line + "\n" in with_runner_names(path, text, package)


@pytest.mark.parametrize("text, package", [
    (OLD, {"scripts": {"test": "mocha"}}),                       # mocha gives the names to every test
    ("const test = require('node:test');\ntest('b', () => {});\n", {}),
    ("const {\n  describe,\n  it: other,\n  it,\n} = require('node:test');\ndescribe('a', () => {});\nit('b', () => {});\n", {}),
    ("import { test } from 'node:test';\ntest('b', () => {});\n", {}),
    ("import test, { describe } from 'node:test';\ntest('b', () => {});\ndescribe('b', () => {});\n", {}),
    ("function test(name, run) { run(); }\ntest('b', () => {});\n", {}),
    ("console.log(/x/.test('x'));\n", {}),
])
def test_a_complete_file_stays_as_it_is(text, package):
    assert with_runner_names("a.test.js", text, package) == text


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
@pytest.mark.parametrize("name, text", [("a.test.cjs", OLD), ("a.test.mjs", NEW)])
def test_the_corrected_file_runs(tmp_path, name, text):
    (tmp_path / name).write_text(with_runner_names(name, text, {}), encoding="utf-8")
    done = subprocess.run(["node", "--test", name], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout


def test_a_file_keeps_the_way_it_is_loaded():
    old, new = {"lib/a.js": "module.exports = { a };\n"}, {"lib/a.js": "export function a() {}\n"}
    with pytest.raises(EditError, match="lib/a.js"):
        check_loading("Fix the order", old, new)
    check_loading("Turn lib/a.js into an ES module", old, new)
    check_loading("Fix the order", {}, new)                                   # a new file
    check_loading("Fix the order", old, {"lib/a.js": "module.exports = { a, b };\n"})
    check_loading("Fix the order", old, {"lib/a.js": None})
    with pytest.raises(EditError, match="package.json"):
        check_loading("Fix the order", {"package.json": '{"name": "x"}'}, {"package.json": '{"name": "x", "type": "module"}'})
    check_loading("Fix the order", {"package.json": '{"name": "x"}'}, {"package.json": '{"name": "x", "type": "commonjs", "version": "2"}'})
    check_loading("Fix the order", {"package.json": "broken"}, {"package.json": "still broken"})


def test_nothing_is_written_when_the_last_look_refuses(tmp_path):
    (tmp_path / "a.js").write_text("module.exports = { a: 1 };\n", newline="\n")
    look = lambda texts: tidy(str(tmp_path), "Fix it", {"a.js": "module.exports = { a: 1 };\n"}, texts)
    with pytest.raises(EditError):
        apply_changes(str(tmp_path), parse_changes("```js a.js\nexport const a = 2;\n```"), {"a.js"}, None, finish=look)
    assert (tmp_path / "a.js").read_text() == "module.exports = { a: 1 };\n"
    written = apply_changes(str(tmp_path), parse_changes("```js a.test.js\nit('b', () => {});\n```"), set(), None, finish=look)
    assert (tmp_path / "a.test.js").read_text().startswith("const { it } = require('node:test');\n") and written["a.test.js"].startswith("const { it }")


@pytest.mark.parametrize("jest, node", [
    ("expect(add(1, 2)).toBe(3);", "assert.strictEqual(add(1, 2), 3);"),
    ("expect(get(d, 'a)b')).not.toEqual([1, 2]);", "assert.notDeepStrictEqual(get(d, 'a)b'), [1, 2]);"),
    ("expect(\n  f(x),\n).toEqual({ a: 1, b: 2 });", "assert.deepStrictEqual(f(x), { a: 1, b: 2 });"),
    ("expect(() => f('x')).toThrow(SyntaxError);", "assert.throws(() => f('x'), SyntaxError);"),
    ("expect(() => f()).toThrowError('bad');", "assert.throws(() => f(), (error) => error.message.includes('bad'));"),
    ("expect(() => f()).not.toThrow();", "assert.doesNotThrow(() => f());"),
    ("expect(x).toBeNull(); expect(y).toHaveLength(2);", "assert.strictEqual(x, null); assert.strictEqual((y).length, 2);"),
])
def test_expect_becomes_assert(jest, node):
    assert without_expect("a.test.js", jest, {}) == "const assert = require('node:assert');\n" + node


@pytest.mark.parametrize("first, left", [
    ("const { it, expect } = require('node:test');\n", "const { it } = require('node:test');\n"),
    ("const { expect } = require('node:test');\n", ""),
    ("import { it, expect } from 'node:test';\n", "import { it } from 'node:test';\n"),
])
def test_node_has_no_expect(first, left):
    fixed = without_expect("a.test.js", first + "expect(a).toBe(1);\n", {})
    assert fixed.endswith(left + "assert.strictEqual(a, 1);\n") and "expect" not in fixed


@pytest.mark.parametrize("text, package", [
    ("expect(a).toBe(1);", {"scripts": {"test": "jest"}}),
    ("const { expect } = require('chai');\nexpect(a).toBe(1);", {}),
    ("expect(a).toBe(1);\nexpect(b).toMatchSnapshot();", {}),        # all of it or nothing
    ("expect(a, 'why').toBe(1);", {}),
    ("await expect(f()).rejects.toThrow();", {}),
    ("expect(() => f()).toThrow(message);", {}),
    ("expect(a).toBe();", {}),
    ("expect(a", {}),
])
def test_an_unclear_expect_stays(text, package):
    assert without_expect("a.test.js", text, package) == text


def test_a_wrong_way_to_the_tested_file_is_corrected(tmp_path):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "other.js").write_text("")
    text = "const a = require('../lib/preview.js');\nconst b = require('./lib/other');\nconst c = require('../lib/gone');\n"
    fixed = with_right_paths(str(tmp_path), "preview.test.js", text, ["lib/preview.js"])
    assert fixed == text.replace("../lib/preview.js", "./lib/preview.js")
    assert with_right_paths(str(tmp_path), "preview.test.js", text, ["lib/preview.js", "web/preview.js"]) == text      # which one?
    assert with_right_paths(str(tmp_path), "tests/p.test.js", "import { a } from './preview';\n", ["lib/preview.js"]) == "import { a } from '../lib/preview.js';\n"


def test_forgotten_imports_come_back():
    files = {"disk/size.py": "def parse_size(text):\n    return 1\n", "src/app/core.py": "LIMIT = 3\n", "tests/test_x.py": "def helper(): pass\n"}
    text = '"""What it checks."""\nfrom __future__ import annotations\n\ndef test_a():\n    with pytest.raises(ValueError):\n        parse_size(LIMIT + floor(2.5))\n'
    assert with_imports(text, None, files) == text.replace(
        "annotations\n", "annotations\nfrom app.core import LIMIT\nfrom disk.size import parse_size\nfrom math import floor\nimport pytest\n")
    use = "def test_a():\n    assert compare.changes({}, {}) == now(helper)\n"
    earlier = "from config import compare\nfrom datetime import datetime as now\n"
    assert with_imports(use, earlier, files) == "from config import compare\nfrom datetime import datetime as now\n" + use
    assert with_imports("def test_a():\n    assert size.parse_size('1')\n", None, files).startswith("from disk import size\n")


@pytest.mark.parametrize("text", [
    "from disk.size import *\n\ndef test_a():\n    assert parse_size('1')\n",
    "def test_a(parse_size):\n    assert parse_size('1')\n",
    "def test_a():\n    assert unknown('1')\n",
    "def test_a():\n    assert twice('1')\n",                       # two files have it
    "def test_a(:\n",
])
def test_unclear_imports_stay(text):
    files = {"disk/size.py": "def parse_size(t): pass\ndef twice(t): pass\n", "disk/old.py": "def twice(t): pass\n"}
    assert with_imports(text, None, files) == text


def test_only_tests_get_imports(tmp_path):
    texts = {"a.py": "def f():\n    return g()\n", "b.py": "def g():\n    return 1\n", "tests/test_a.py": "def test_f():\n    assert f() == 1\n"}
    tidy(str(tmp_path), "Fix it", {}, texts)
    assert texts["a.py"] == "def f():\n    return g()\n"
    assert texts["tests/test_a.py"].startswith("from a import f\n")


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
@pytest.mark.parametrize("answer, passes", [("3", True), ("4", False)])
def test_converted_checks_still_judge(tmp_path, answer, passes):
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "add.js").write_text(f"module.exports = {{ add: () => {answer} }};\n")
    text = "const { add } = require('../lib/add');\ndescribe('add', () => {\n  it('adds', () => { expect(add(1, 2)).toBe(3); });\n});\n"
    (tmp_path / "a.test.js").write_text(loaded(str(tmp_path), "a.test.js", text, {"lib/add.js": "x"}))
    done = subprocess.run(["node", "--test", "a.test.js"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert (done.returncode == 0) is passes, done.stdout
    assert "is not defined" not in done.stdout and "Cannot find" not in done.stdout


def test_names_of_jest_become_those_of_node():
    text = "const { describe, it } = require('node:test');\ndescribe('a', () => {\n  beforeAll(() => {});\n  afterAll(() => {});\n  it('b', () => {});\n});\n"
    fixed = with_runner_names("a.test.js", text, {})
    assert "const { before, after } = require('node:test');\n" in fixed and "All(" not in fixed
    own = "const { beforeAll } = require('./helpers');\nbeforeAll(() => {});\n"
    assert with_runner_names("a.test.js", own, {}) == own


@pytest.mark.parametrize("there, line, right", [
    ("module.exports = { retry };", "const retry = require('../lib/retry');", "const { retry } = require('../lib/retry');"),
    ("function retry() {}\nmodule.exports = {\n  other,\n  retry: retry,\n};", 'const retry = require("../lib/retry.js");', 'const { retry } = require("../lib/retry.js");'),
    ("exports.retry = async () => 1;", "const retry = require('../lib/retry.js');", "const { retry } = require('../lib/retry.js');"),
    ("module.exports = retry;", "const { retry } = require('../lib/retry.js');", "const retry = require('../lib/retry.js');"),
    ("module.exports = function (a) {};", "const { retry } = require('../lib/retry.js');", "const retry = require('../lib/retry.js');"),
    ("export async function retry() {}", "import retry from '../lib/retry.js';", "import { retry } from '../lib/retry.js';"),
    ("function run() {}\nexport { run as retry };", "import retry from '../lib/retry.js';", "import { retry } from '../lib/retry.js';"),
    ("export default class Retry {}", "import { Retry } from '../lib/retry.js';", "import Retry from '../lib/retry.js';"),
    # Right as they are, or not clear
    ("module.exports = { retry };", "const { retry } = require('../lib/retry.js');", ""), ("module.exports = { retry };", "const lib = require('../lib/retry.js');", ""),
    ("module.exports = { retry };", "const retry = require('../lib/retry.js');\nretry.retry(1);", ""), ("module.exports = retry;\nmodule.exports.retry = retry;", "const { retry } = require('../lib/retry.js');", ""),
    ("module.exports = retry;\nmodule.exports.retry = retry;", "const retry = require('../lib/retry.js');", ""), ("module.exports = { retry };", "const { retry, other } = require('../lib/retry.js');", ""),
    ("module.exports = {};", "const retry = require('../lib/retry.js');", ""), ("module.exports = { retry };", "const retry = require('../lib/missing.js');", ""), ("module.exports = { retry };", "const retry = require('retry');", "")])
def test_a_name_is_taken_out_of_the_file_in_the_way_it_was_put_there(tmp_path, there, line, right):
    assert with_right_names(str(tmp_path), "tests/retry.test.js", line, {"lib/retry.js": there}) == (right or line)
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib/retry.js").write_text(there)
    assert loaded(str(tmp_path), "tests/retry.test.js", line, {}) == (right or line), "also for a file that the change does not touch"


def test_a_forgotten_assert_is_loaded(tmp_path):
    body = "test('a', async () => {\n  await assert.rejects(f());\n  assert(x);\n});\n"
    done = loaded(str(tmp_path), "a.test.js", body, {})
    assert done == "const assert = require('node:assert');\nconst { test } = require('node:test');\n" + body
    assert loaded(str(tmp_path), "a.test.mjs", body, {}).startswith("import assert from 'node:assert';\nimport { test } from 'node:test';\n")
    for there in ("const { strictEqual, assert } = require('chai');\n", "import { assert } from 'chai';\n", "function assert(x) {}\n"):
        assert "node:assert" not in loaded(str(tmp_path), "a.test.js", there + body, {})
    assert "node:assert" not in loaded(str(tmp_path), "a.test.js", "test('a', (t) => {\n  t.assert.ok(1);\n  // assert(1)\n});\n", {})

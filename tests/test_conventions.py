import shutil
import subprocess

import pytest

from core.conventions import check_loading, tidy, with_runner_names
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

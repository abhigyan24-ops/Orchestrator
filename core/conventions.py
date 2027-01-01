"""Mistakes in an answer that a program can put right, or refuse, without asking a model again.

All of them cost whole rounds of repair before: tests that use `describe`, `expect`, `pytest` or the tested function without
loading it, tests that load the tested file from a wrong folder, and a repair that made a file load in another way, so that
everything else that uses the file broke while its own test passed. What is not clear is left as it is.
"""
import ast
import builtins
import json
import os
import posixpath
import re
from typing import Iterable, Optional

from core.edits import EditError, read_text
from core.qa_runner import is_test_file

RUNNER_NAMES = ("describe", "it", "test", "before", "after", "beforeEach", "afterEach")
JS = (".js", ".mjs", ".cjs")
OLD_EXPORT = re.compile(r"^[ \t]*(?:module\.exports|exports\.\w+)[ \t]*(?:=|\.)", re.M)
NEW_EXPORT = re.compile(r"^export[ \t]+(?:default|const|let|var|function|async|class|\{|\*)", re.M)
ABOUT_LOADING = re.compile(r"\b(esm|es ?modules?|es6|commonjs|import|require|module\.exports)\b", re.I)


def _package(text: Optional[str]) -> dict:
    try:
        found = json.loads(text or "{}")
        return found if isinstance(found, dict) else {}
    except ValueError:
        return {}


def _has_test_script(package: dict) -> bool:
    scripts = package.get("scripts")
    script = scripts.get("test") if isinstance(scripts, dict) else None
    return isinstance(script, str) and "no test specified" not in script


def with_runner_names(path: str, text: str, package: dict) -> str:
    """The test file with a line that loads what it uses of Node's test runner, when it forgot that."""
    if _has_test_script(package):
        return text                  # mocha, jest and others give these names to every test
    for jest, node in (("beforeAll", "before"), ("afterAll", "after")):       # the names of Jest for the same
        if "node:test" in text or not re.search(rf"\b(?:import|const|let|var|function)\b[\w\s{{}},:*]*\b{jest}\b", text):
            text = re.sub(rf"(?<![\w.$]){jest}\b", node, text)
    used = [n for n in RUNNER_NAMES if re.search(rf"^[ \t]*{n}(?:\.\w+)?\(", text, re.M)
            and not re.search(rf"\b(?:import|const|let|var|function)\b[\w\s{{}},:*]*\b{n}\b", text)]
    if not used:
        return text
    return _with_line(path, text, package, "{ " + ", ".join(used) + " }", "node:test")


# What Jest calls a check, and the same with Node's own assert. {0} is the value, {1} what it is compared with.
CHECKS = {
    "toBe": ("assert.strictEqual({0}, {1})", "assert.notStrictEqual({0}, {1})"),
    "toEqual": ("assert.deepStrictEqual({0}, {1})", "assert.notDeepStrictEqual({0}, {1})"),
    "toStrictEqual": ("assert.deepStrictEqual({0}, {1})", "assert.notDeepStrictEqual({0}, {1})"),
    "toHaveLength": ("assert.strictEqual(({0}).length, {1})", "assert.notStrictEqual(({0}).length, {1})"),
    "toBeNull": ("assert.strictEqual({0}, null)", "assert.notStrictEqual({0}, null)"),
    "toBeUndefined": ("assert.strictEqual({0}, undefined)", "assert.notStrictEqual({0}, undefined)"),
    "toBeDefined": ("assert.notStrictEqual({0}, undefined)", "assert.strictEqual({0}, undefined)"),
    "toBeTruthy": ("assert.ok({0})", "assert.ok(!({0}))"),
    "toBeFalsy": ("assert.ok(!({0}))", "assert.ok({0})"),
}
ONE_VALUE = ("toBe", "toEqual", "toStrictEqual", "toHaveLength")
# Node has no `expect`, but models ask it for one: in a list with other names, or alone.
NOT_IN_NODE = re.compile(r"""\{([^{}]*)\}(\s*=\s*require\(\s*|\s*from\s*)(['"])((?:node:)?(?:test|assert)(?:/strict)?)\3""")
EXPECT = re.compile(r"(?<![\w.$])expect\s*\(")


def _closing(text: str, start: int) -> int:
    """Where the bracket that opens at `start` closes, or -1. Brackets in strings do not count."""
    depth, quote, i = 0, "", start
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = ""
        elif c in "'\"`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if not depth:
                return i
        i += 1
    return -1


def _several(text: str) -> bool:
    """Is there more than one value in these arguments?"""
    i = 0
    while i < len(text):
        if text[i] == ",":
            return True
        if text[i] in "([{":
            i = _closing(text, i)
            if i < 0:
                return True
        elif text[i] in "'\"`":
            quote, i = text[i], i + 1
            while i < len(text) and text[i] != quote:
                i += 2 if text[i] == "\\" else 1
        i += 1
    return False


def _as_assert(value: str, negated: bool, name: str, wanted: str) -> Optional[str]:
    value, wanted = value.strip().rstrip(",").rstrip(), wanted.strip().rstrip(",").rstrip()
    if not value or _several(value) or _several(wanted):
        return None
    if name in ("toThrow", "toThrowError"):
        if negated:
            return None if wanted else f"assert.doesNotThrow({value})"
        if not wanted:
            return f"assert.throws({value})"
        if re.fullmatch(r"[A-Z][\w.]*", wanted) or re.fullmatch(r"/.+/\w*", wanted):
            return f"assert.throws({value}, {wanted})"
        return f"assert.throws({value}, (error) => error.message.includes({wanted}))" if wanted[0] in "'\"`" else None
    if name not in CHECKS or bool(wanted) != (name in ONE_VALUE):
        return None
    return CHECKS[name][negated].replace("{1}", "\0").replace("{0}", value).replace("\0", wanted)


def without_expect(path: str, text: str, package: dict) -> str:
    """The test file with Node's own assert where it uses the `expect` of Jest, which a project without Jest does not have.
    A file with a check that has no clear counterpart stays as it is."""
    whole = text

    def rest(found: re.Match) -> str:
        names = [n.strip() for n in found[1].split(",") if n.strip()]
        return found[0] if "expect" not in names else f"{{ {', '.join(n for n in names if n != 'expect')} }}{found[2]}{found[3]}{found[4]}{found[3]}"
    text = re.sub(r"^(?:const|import) \{ +\}.*\n", "", NOT_IN_NODE.sub(rest, text), flags=re.M)
    if _has_test_script(package) or not EXPECT.search(text) or re.search(r"\b(?:import|const|let|var|function)\b[\w\s{},:*]*\bexpect\b", text):
        return whole
    out, at = [], 0
    while found := EXPECT.search(text, at):
        end = _closing(text, found.end() - 1)
        then = re.compile(r"\s*(\.\s*not\s*)?\.\s*(\w+)\s*\(").match(text, end + 1) if end > 0 else None
        last = _closing(text, then.end() - 1) if then else -1
        new = _as_assert(text[found.end():end], bool(then[1]), then[2], text[then.end():last]) if last > 0 else None
        if new is None or EXPECT.search(new):
            return whole
        out += [text[at:found.start()], new]
        at = last + 1
    done = "".join(out) + text[at:]
    return done if re.search(r"\b(?:import|const|let|var)\b[\w\s{},:*]*\bassert\b", text) else _with_line(path, done, package, "assert", "node:assert")


def _with_line(path: str, text: str, package: dict, names: str, module: str) -> str:
    """The file with one more line that loads something, in the way this file loads things."""
    new = path.endswith(".mjs") or bool(re.search(r"^import\b", text, re.M)) or (package.get("type") == "module" and not path.endswith(".cjs"))
    line = f"import {names} from '{module}';\n" if new else f"const {names} = require('{module}');\n"
    strict = re.match(r"\s*(['\"])use strict\1;?[ \t]*\n", text)
    at = strict.end() if strict else 0
    return text[:at] + line + text[at:]


def with_right_paths(root: str, path: str, text: str, known: Iterable[str]) -> str:
    """The test file with the right way to a file of this change, when it looks for it in a folder where there is nothing."""
    here, known = posixpath.dirname(path), list(known)

    def right(found: re.Match) -> str:
        wanted = posixpath.normpath(posixpath.join(here, found[3]))
        if any(wanted + end in known or os.path.isfile(os.path.join(root, wanted + end)) for end in ("", *JS, ".json", "/index.js")):
            return found[0]
        name = posixpath.basename(wanted)
        same = [k for k in known if k.endswith(JS) and not is_test_file(k) and name in (posixpath.basename(k), posixpath.basename(k).rpartition(".")[0])]
        if len(same) != 1:
            return found[0]
        way = posixpath.relpath(same[0], here or ".")
        return f"{found[1]}{found[2]}{way if way.startswith('.') else './' + way}{found[2]}"
    return re.sub(r"(\brequire\(\s*|\bfrom\s+)(['\"])(\.{1,2}/[^'\"\n]+)\2", right, text)


ONE_EXPORT = re.compile(r"^[ \t]*(?:module\.exports\s*=\s*(?:async\s+)?(?:function\b|class\b|\w+\s*;?[ \t]*$)|export\s+default\b)", re.M)
LIST_EXPORT = re.compile(r"^[ \t]*(?:module\.exports\s*=\s*|export\s*)\{([^{}]*)\}", re.M)
NAME_EXPORT = re.compile(r"^[ \t]*(?:(?:module\.)?exports\.(\w+)\s*=(?!=)|export\s+(?:async\s+)?(?:function\*?|class|const|let|var)\s+(\w+))", re.M)


def with_right_names(root: str, path: str, text: str, files: dict[str, Optional[str]]) -> str:
    """The test file with the brackets that belong to a loaded file: `{ retry }` when it exports several names, and `retry` when it exports only that."""
    def right(found: re.Match) -> str:
        begin, name, middle, quote, way = found["begin"], found["name"], found["middle"], found["quote"], found["way"]
        wanted = posixpath.normpath(posixpath.join(posixpath.dirname(path), way))
        there = next((t for end in ("", *JS, "/index.js") if (t := files.get(wanted + end) or read_text(root, wanted + end))), None)
        if not there:
            return found[0]
        names = {re.split(r"\s+as\s+|\s*:\s*", part.strip())[-1 if "export" in begin or " as " in part else 0] for part in ",".join(LIST_EXPORT.findall(there)).split(",") if part.strip()}
        names |= {a or b for a, b in NAME_EXPORT.findall(there)}
        alone, bare = bool(ONE_EXPORT.search(there)), name.strip("{} \t")
        if name[0] != "{" and bare in names and not alone and not re.search(rf"\b{re.escape(bare)}\s*\.\s*(?:{'|'.join(map(re.escape, names))})\b", text):
            return f"{begin}{{ {bare} }}{middle}{quote}{way}{quote}"
        if name[0] == "{" and alone and bare not in names:
            return f"{begin}{bare}{middle}{quote}{way}{quote}"
        return found[0]
    return re.sub(r"""(?P<begin>\b(?:const|let|var|import)\s+)(?P<name>\w+|\{\s*\w+\s*\})(?P<middle>\s*=\s*require\(\s*|\s+from\s+)(?P<quote>['"])(?P<way>\.{1,2}/[^'"\n]+)(?P=quote)""", right, text)


# Names that mean the same thing in every test.
WELL_KNOWN = {"pytest": "import pytest", "math": "import math", "json": "import json", "re": "import re", "os": "import os",
              "floor": "from math import floor", "ceil": "from math import ceil", "timedelta": "from datetime import timedelta"}


def _tree(text: Optional[str]) -> Optional[ast.Module]:
    try:
        return ast.parse(text or "")
    except (SyntaxError, ValueError):
        return None


def _missing(tree: ast.Module) -> list[str]:
    """Names that the file uses and that nothing in it makes."""
    made, used = set(dir(builtins)) | {"__file__", "__name__"}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.setdefault(node.id) if isinstance(node.ctx, ast.Load) else made.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(a.name == "*" for a in node.names):
                return []
            made.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            made.add(node.name)
        elif isinstance(node, ast.arg):
            made.add(node.arg)
        elif isinstance(node, ast.MatchMapping):
            made.add(node.rest)
    return [name for name in used if name not in made]


def _module(path: str) -> str:
    parts = path[:-3].split("/")
    parts = parts[1:] if parts[0] == "src" else parts
    parts = parts[:-1] if parts[-1] == "__init__" else parts
    return ".".join(parts) if parts and all(p.isidentifier() for p in parts) else ""


def with_imports(text: str, earlier: Optional[str], files: dict[str, Optional[str]]) -> str:
    """The Python test file with the imports it forgot. They come from the version before it, or from the one file of this
    change that has such a name. Repairs write the file again and often leave the first lines out."""
    tree = _tree(text)
    missing = _missing(tree) if tree else []
    if not missing:
        return text
    ways = {}
    for node in (_tree(earlier) or ast.Module([], [])).body:
        for a in node.names if isinstance(node, (ast.Import, ast.ImportFrom)) else []:
            ways[(a.asname or a.name).split(".")[0]] = ast.unparse(ast.ImportFrom(node.module, [a], node.level) if isinstance(node, ast.ImportFrom) else ast.Import([a]))
    sources: dict[str, set[str]] = {}
    for path, content in files.items():
        if not content or not path.endswith(".py") or is_test_file(path) or not (module := _module(path)):
            continue
        for node in (_tree(content) or ast.Module([], [])).body:
            names = [node.name] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else \
                [t.id for t in node.targets if isinstance(t, ast.Name)] if isinstance(node, ast.Assign) else []
            for name in names:
                sources.setdefault(name, set()).add(f"from {module} import {name}")
        home, _, name = module.rpartition(".")
        sources.setdefault(name, set()).add(f"from {home} import {name}" if home else f"import {name}")
    lines = []
    for name in missing:
        found = sources.get(name, set())
        line = ways.get(name) or (next(iter(found)) if len(found) == 1 else "" if found else WELL_KNOWN.get(name, ""))
        if line and line not in lines:
            lines.append(line)
    if not lines:
        return text
    at = 0                          # after the description of the file and the lines that have to come first
    for i, node in enumerate(tree.body):
        if (i == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)) or \
                (isinstance(node, ast.ImportFrom) and node.module == "__future__"):
            at = node.end_lineno
        else:
            break
    rows = text.splitlines(keepends=True)
    if at and not rows[at - 1].endswith("\n"):
        rows[at - 1] += "\n"
    return "".join(rows[:at]) + "\n".join(sorted(lines)) + "\n" + "".join(rows[at:])


def check_loading(task_text: str, original: dict[str, Optional[str]], texts: dict[str, Optional[str]]) -> None:
    """A file keeps the way it is loaded, unless the task is about that. Its users are often not in sight."""
    if ABOUT_LOADING.search(task_text):
        return
    for path, text in texts.items():
        old = original.get(path)
        if not old or not text:
            continue
        if path.endswith(JS) and not is_test_file(path) and OLD_EXPORT.search(old) and not OLD_EXPORT.search(text) and NEW_EXPORT.search(text):
            raise EditError(f"{path} is loaded with require() and would become an ES module, which breaks the files that use it. "
                            "Keep `module.exports`. A test loads it with require() as well.")
        if path.rsplit("/", 1)[-1] == "package.json" and _package(old).get("type", "commonjs") != _package(text).get("type", "commonjs"):
            raise EditError(f'Do not change "type" in {path}. It changes how every file of the project is loaded, and the task does not ask for it.')


def _whole(root: str, path: str, text: str, package: dict, files: dict[str, Optional[str]]) -> str:
    """One test file with everything it uses loaded."""
    if path.endswith(JS):
        text = with_right_paths(root, path, text, [p for p, content in files.items() if content is not None])
        text = with_runner_names(path, without_expect(path, with_right_names(root, path, text, files), package), package)
        known = re.search(r"\b(?:import|const|let|var|function)\b[\w\s{},:*]*\bassert\b", text)
        return _with_line(path, text, package, "assert", "node:assert") if not known and re.search(r"^[ \t]*(?:await[ \t]+)?assert(?:\.\w+)*\(", text, re.M) else text
    return with_imports(text, read_text(root, path), files) if path.endswith(".py") else text


def loaded(root: str, path: str, text: str, files: dict[str, Optional[str]]) -> str:
    """Checks that are run once with pytest or Node's test runner, with the lines that load what they use."""
    return _whole(root, path, text, {"type": _package(read_text(root, "package.json")).get("type")}, files)


def tidy(root: str, task_text: str, original: dict[str, Optional[str]], texts: dict[str, Optional[str]]) -> None:
    """The last look at the new texts before they are written."""
    check_loading(task_text, original, texts)
    package = _package(texts.get("package.json") or read_text(root, "package.json"))
    files = {p: read_text(root, p) for p in original} | texts
    for path, text in texts.items():
        if text and is_test_file(path):
            texts[path] = _whole(root, path, text, package, files)

"""Mistakes in an answer that a program can put right, or refuse, without asking a model again.

Both cost whole rounds of repair before: tests that use `describe` without loading it, and a repair that made a file load
in another way, so that everything else that uses the file broke while its own test passed.
"""
import json
import re
from typing import Optional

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
    used = [n for n in RUNNER_NAMES if re.search(rf"^[ \t]*{n}(?:\.\w+)?\(", text, re.M)
            and not re.search(rf"\b(?:import|const|let|var|function)\b[\w\s{{}},:*]*\b{n}\b", text)]
    if not used:
        return text
    new = path.endswith(".mjs") or bool(re.search(r"^import\b", text, re.M)) or (package.get("type") == "module" and not path.endswith(".cjs"))
    names = ", ".join(used)
    line = f"import {{ {names} }} from 'node:test';\n" if new else f"const {{ {names} }} = require('node:test');\n"
    strict = re.match(r"\s*(['\"])use strict\1;?[ \t]*\n", text)
    at = strict.end() if strict else 0
    return text[:at] + line + text[at:]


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


def loaded(root: str, path: str, text: str) -> str:
    """Checks that are run once with Node's test runner, with the line that loads its names if they forgot it."""
    return with_runner_names(path, text, {"type": _package(read_text(root, "package.json")).get("type")})


def tidy(root: str, task_text: str, original: dict[str, Optional[str]], texts: dict[str, Optional[str]]) -> None:
    """The last look at the new texts before they are written."""
    check_loading(task_text, original, texts)
    package = _package(texts.get("package.json") or read_text(root, "package.json"))
    for path, text in texts.items():
        if text and path.endswith(JS) and is_test_file(path):
            texts[path] = with_runner_names(path, text, package)

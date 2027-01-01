"""What a program can say about a change without asking a model: shortcuts in it, and what was really checked.

A change can pass its tests because a test was switched off or an error was swallowed. And a pull request that only says
"tested and reviewed" hides what nobody looked at. So it lists every check, also those that did not happen.
"""
import ast
import re
from typing import Optional

from core import reached
from core.qa_runner import is_test_file

JS = (".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx")
SKIPPED = {
    ".py": re.compile(r"^[ \t]*(?:@(?:pytest\.mark\.(?:skip|skipif|xfail)|unittest\.skip\w*)\b|(?:pytest|self)\.(?:skip|skipTest|xfail)\()", re.M),
    ".js": re.compile(r"^[ \t]*(?:(?:it|test|describe|suite)\.(?:skip|todo)|xit|xdescribe|xtest)\s*\(", re.M),
}
CHECK = re.compile(r"^[ \t]*(?:await[ \t]+)?(?:assert\b|self\.assert\w+\(|with pytest\.raises\b|expect\s*\()", re.M)
EMPTY_CATCH = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}")


def _kind(path: str) -> str:
    return ".js" if path.endswith(JS) else ".py" if path.endswith(".py") else ""


def _swallowed(path: str, text: str) -> int:
    """Places that catch every error and do nothing about it."""
    if _kind(path) == ".js":
        return len(EMPTY_CATCH.findall(text))
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return 0
    broad = lambda t: t is None or isinstance(t, ast.Name) and t.id in ("Exception", "BaseException")        # noqa: E731
    return sum(isinstance(n, ast.ExceptHandler) and broad(n.type) and all(isinstance(s, ast.Pass) for s in n.body) for n in ast.walk(tree))


def _more(count, path: str, old: Optional[str], new: str) -> bool:
    return count(path, new) > (count(path, old) if old else 0)


def switched_off(before: dict[str, Optional[str]], after: dict[str, Optional[str]]) -> list[str]:
    """Test files in which the change skips tests."""
    count = lambda path, text: len(SKIPPED[_kind(path)].findall(text))        # noqa: E731
    return [p for p, text in after.items() if text and is_test_file(p) and _kind(p) and _more(count, p, before.get(p), text)]


def fewer_checks(before: dict[str, Optional[str]], after: dict[str, Optional[str]]) -> list[str]:
    """Test files that were there before and check less now."""
    return [p for p, text in after.items() if text and is_test_file(p) and before.get(p) and len(CHECK.findall(text)) < len(CHECK.findall(before[p]))]


def swallowed_errors(before: dict[str, Optional[str]], after: dict[str, Optional[str]]) -> list[str]:
    return [p for p, text in after.items() if text and _kind(p) and not is_test_file(p) and _more(_swallowed, p, before.get(p), text)]


def _tests(passed: bool, output: str) -> str:
    count = sum(int(a or b) for a, b in re.findall(r"\b(\d+) passed\b|^(?:#|ℹ) pass (\d+)", output, re.M))
    return f"{'passed' if passed else '**failed**'}{f' ({count})' if passed and count else ''}"


def _independent(checks: dict, examined: bool) -> str:
    if not examined or not checks:
        return ""
    if not checks.get("code"):
        return ""
    wrong = len(checks.get("wrong") or [])
    if checks.get("passed"):
        return "passed" + (f", apart from {wrong} that the task does not demand" if wrong else "")
    return f"{wrong} failed, and a second model found that the task does not demand them" if wrong else "some failed, and nobody could decide whether they are right"


def report(seen: dict, checks: dict, attempt: int, before: dict[str, Optional[str]], after: dict[str, Optional[str]]) -> str:
    """The part of a pull request that says what was checked, and what was not."""
    rows, missing = [], []
    for name, text, none in (
        ("Tests", _tests(*seen["tests"]) if "tests" in seen else "", "the tests did not run"),
        ("Checks by a model that saw only the task", _independent(checks, seen.get("examined", False)), "nobody wrote checks from the task alone"),
        ("Review by another model", seen.get("review", ""), "no second model reviewed it"),
        ("Security review", seen.get("security", ""), ""),
    ):
        if text:
            rows.append(f"- {name}: {text}")
        elif none:
            missing.append(none)
    new = seen.get("packages") or {}
    if new.get("good"):
        rows.append(f"- New packages: {', '.join(f'`{n}`' for n in new['good'])}. A program found them on the public lists, with no known weakness")
    missing += new.get("doubt") or []
    gaps, looked_at = seen.get("gaps") or ({}, 0)
    if gaps:
        missing.append(f"no test reached these new lines: {reached.in_words(gaps)}")
    elif looked_at:
        rows.append(f"- New lines of code that a test or a check reached: all {looked_at}" if looked_at > 1 else "- A test or a check reached the new line of code")
    if seen.get("idle"):
        missing.append("the new tests also pass without the change, so they do not show that it works")
    if seen.get("unsteady"):
        missing.append("an older test failed and then passed on the same code")
    for files, what in ((switched_off(before, after), "tests are skipped"), (fewer_checks(before, after), "older tests check less than before"),
                        (swallowed_errors(before, after), "errors are caught and ignored")):
        if files:
            missing.append(f"{what} in {', '.join(f'`{f}`' for f in files)}")
    rows.append(f"- Versions written: {max(attempt, 1)}")
    return "**What was checked**\n" + "\n".join(rows) + ("\n\n**Look at this yourself**\n" + "\n".join(f"- {m}" for m in missing) if missing else "")

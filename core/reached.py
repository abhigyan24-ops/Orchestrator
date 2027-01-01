"""Which of the new lines did a test ever reach?

Tests can be green because nobody tried the new part. So while the tests run, Python and Node write down which lines they came
through, and the pull request names the new lines that nobody reached. Node gets this from its own engine (NODE_V8_COVERAGE),
and for Python see core/note_lines.py. Where neither can tell, nothing is claimed.
"""
import ast
import difflib
import json
import os
import re
import shutil
import stat
from types import CodeType
from typing import Optional
from urllib.parse import urlparse
from urllib.request import url2pathname

from core.qa_runner import is_test_file

JS = (".js", ".mjs", ".cjs")
NOTE_LINES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "note_lines.py")
TOO_LARGE = 8_000_000            # bytes of one note. A larger one would fill the memory of a small server
CAREFUL = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
Gaps = dict[str, list[tuple[int, int]]]          # path -> from line, to line


def _read(path: str) -> str:
    """One note. The tested code can write into that folder as well, so a link, a pipe or something endless is not followed."""
    with open(path, "rb", opener=lambda name, flags: os.open(name, flags | CAREFUL)) as f:
        about = os.fstat(f.fileno())
        if not stat.S_ISREG(about.st_mode) or about.st_size > TOO_LARGE:
            raise ValueError(f"{os.path.basename(path)} is too large, or no usual file")
        return f.read(TOO_LARGE).decode("utf-8", "replace")


def _split(text: str) -> list[str]:
    return text.replace("\r\n", "\n").split("\n")


def _python_lines(text: str) -> set[int]:
    """The lines that Python can run. What only a start by hand or a type checker needs is left out."""
    try:
        tree = ast.parse(text)
        todo, lines = [compile(tree, "x", "exec")], set()
    except (SyntaxError, ValueError):
        return set()
    while todo:
        code = todo.pop()
        lines |= {line for _, _, line in code.co_lines() if line}
        # Since Python 3.14 the types in a signature are a small program of their own, which runs only when somebody asks for them.
        todo += [c for c in code.co_consts if isinstance(c, CodeType) and c.co_name != "__annotate__"]
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and re.search(r"\b(?:__name__|TYPE_CHECKING)\b", ast.unparse(node.test)):
            lines -= set(range(node.body[0].lineno, node.body[-1].end_lineno + 1))
    return lines


def _js_lines(text: str) -> set[int]:
    return {n for n, line in enumerate(_split(text), 1) if re.search(r"\w", line) and not re.match(r"\s*(?://|/?\*)", line)}


def _js_reached(text: str, functions: list[dict]) -> Optional[set[int]]:
    """The lines that ran. None when the notes are about another text, because something translated the file first."""
    text = re.sub("[\U00010000-\U0010ffff]", "__", text)          # Node counts such a sign as two
    if not functions or functions[0]["ranges"][0]["startOffset"] != 0 or functions[0]["ranges"][0]["endOffset"] != len(text):
        return None
    ran = bytearray(b"\1" * len(text))
    for part in (r for f in functions for r in f["ranges"]):       # inner parts come after the one around them
        start, end = part["startOffset"], part["endOffset"]
        ran[start:end] = (b"\1" if part["count"] else b"\0") * (end - start)
    reached, at = set(), 0
    for number, line in enumerate(text.split("\n"), 1):
        if any(ran[at + i] for i, sign in enumerate(line) if not sign.isspace()):
            reached.add(number)
        at += len(line) + 1
    return reached


class Reached:
    """Goes along with every run of the tests of one version, and collects what they reached."""

    def __init__(self, after: dict[str, Optional[str]]):
        self.code = {p: text for p, text in after.items() if text is not None and not is_test_file(p) and p.endswith((".py", *JS))}
        self.reached: dict[str, set[int]] = {}           # only files about which something is known
        self.unsure = False

    def begin(self, folder: str, temp: str, env: dict[str, str]) -> None:
        """Before a command starts. `temp` is the folder of this command, which goes away after it."""
        kinds = {p.endswith(".py") for p in self.code}
        if True in kinds:
            place = os.path.join(temp, "reached")
            os.makedirs(place, exist_ok=True)
            shutil.copyfile(NOTE_LINES, os.path.join(place, "sitecustomize.py"))
            env["PYTHONPATH"] = os.pathsep.join(filter(None, (env.get("PYTHONPATH"), place)))
            env["REACHED_ROOT"], env["REACHED_NOTES"] = os.path.realpath(folder), os.path.join(place, "lines")
        if False in kinds:
            env["NODE_V8_COVERAGE"] = os.path.join(temp, "reached_by_node")

    def end(self, folder: str, temp: str) -> None:
        """After the command ended, and before its folder goes away. When one note cannot be read, nothing is claimed any more."""
        try:
            self._python(os.path.join(temp, "reached", "lines"))
            self._node(os.path.join(temp, "reached_by_node"), os.path.realpath(folder))
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError) as e:
            self.unsure = True
            print(f"Nobody can say which lines the tests reached: {e!r}")

    def _python(self, notes: str) -> None:
        if not os.path.lexists(notes):
            return
        for path in self.code:
            if path.endswith(".py"):
                self.reached.setdefault(path, set())        # Python ran, so a file without a line was not even loaded
        for note in _read(notes).splitlines():
            path, _, number = note.rpartition(":")
            if path in self.reached and number.isdecimal():
                self.reached[path].add(int(number))

    def _node(self, notes: str, root: str) -> None:
        if not os.path.isdir(notes):
            return
        names = os.listdir(notes)
        if len(names) > 500:
            raise ValueError(f"{len(names)} notes of Node")
        for name in sorted(names):
            for script in json.loads(_read(os.path.join(notes, name)))["result"]:
                if not script["url"].startswith("file:"):
                    continue
                full = os.path.realpath(url2pathname(urlparse(script["url"]).path))
                path = full[len(root) + 1:].replace(os.sep, "/") if full.startswith(root + os.sep) else ""
                if path in self.code and (lines := _js_reached(self.code[path], script["functions"])) is not None:
                    self.reached[path] = self.reached.get(path, set()) | lines

    def gaps(self, before: dict[str, Optional[str]]) -> tuple[Gaps, int]:
        """The new lines that no test reached, and how many new lines could be looked at."""
        gaps: Gaps = {}
        looked_at = 0
        for path, reached in () if self.unsure else self.reached.items():
            text = self.code[path]
            can_run = _python_lines(text) if path.endswith(".py") else _js_lines(text)
            new = difflib.SequenceMatcher(None, _split(before.get(path) or ""), _split(text), autojunk=False).get_opcodes()
            fresh = {n for kind, _, _, start, end in new if kind in ("insert", "replace") for n in range(start + 1, end + 1)} & can_run
            looked_at += len(fresh)
            parts: list[tuple[int, int]] = []
            for n in sorted(fresh - reached):
                # What lies between two such lines and cannot run, such as an empty line, does not split the part.
                if parts and not any(m in can_run for m in range(parts[-1][1] + 1, n)):
                    parts[-1] = (parts[-1][0], n)
                else:
                    parts.append((n, n))
            if parts:
                gaps[path] = parts
        return gaps, looked_at


def for_models(gaps: Gaps, after: dict[str, Optional[str]], most: int = 30) -> str:
    """The lines themselves, because models count lines badly."""
    lines = [f"{path} {n}: {_split(after[path] or '')[n - 1].strip()}" for path, parts in gaps.items() for a, b in parts for n in range(a, b + 1)]
    return "\n".join(lines[:most]) + (f"\nand {len(lines) - most} more lines" if len(lines) > most else "")


def in_words(gaps: Gaps, most: int = 6) -> str:
    """For example: `shop/cart.py` 14–17 and 22"""
    found = []
    for path, parts in gaps.items():
        lines = [f"{a}" if a == b else f"{a}–{b}" for a, b in parts[:most]] + ([f"{len(parts) - most} more places"] if len(parts) > most else [])
        found.append(f"`{path}` " + (" and ".join([", ".join(lines[:-1]), lines[-1]]) if len(lines) > 1 else lines[0]))
    return "; ".join(found[:most]) + (f"; and {len(found) - most} more files" if len(found) > most else "")

"""Reads file changes out of a model's reply and applies them to a working copy.

A block names its file on the opening line. It holds the whole file, or SEARCH/REPLACE pairs for a small change:

    ```python src/app.py
    <<<<<<< SEARCH
    old lines
    =======
    new lines
    >>>>>>> REPLACE
    ```

The model chooses the names and the text, so both are checked. Either every change applies or none does.
"""
import difflib
import os
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Optional

WORKER_PROMPT = """You are a careful software developer. You change an existing repository to complete one task.

How to answer:
- First one or two sentences about your approach. Then the changes, each in its own code block that names the file.
- To change part of a file, copy the current lines exactly and give the new ones:
```python path/to/file.py
<<<<<<< SEARCH
current lines
=======
new lines
>>>>>>> REPLACE
```
- To create a file, or when most of a small file changes, write the complete file in the block:
```python path/to/new_file.py
complete file
```
- To delete a file: ```delete path/to/file.py``` with an empty block.

Rules:
- Do only what the task asks. Keep the project's language, structure, style and existing behaviour.
- Use only packages the project already has, unless the task needs a new one. Then add it to requirements.txt or package.json.
- Add or update tests that check the new behaviour with real assertions. Python: tests/test_*.py for pytest. JavaScript: *.test.js that `node --test` can run, unless the project has its own test script.
- Never weaken or remove an existing test to make it pass.
- No placeholders, no TODO, no shell commands."""

FENCE = re.compile(r"^(`{3,})([^\n`]*)\n(.*?)^[ \t]*\1`*[ \t]*$", re.DOTALL | re.MULTILINE)
PAIR = re.compile(r"<{5,9} ?SEARCH[^\n]*\n(.*?)^={5,9}[^\n]*\n(.*?)^>{5,9} ?REPLACE", re.DOTALL | re.MULTILINE)
SHELL = {"bash", "sh", "shell", "console", "terminal", "powershell", "cmd", "text", "txt", "diff"}
BARE_NAMES = {"dockerfile", "makefile", "procfile", "license"}


class EditError(ValueError):
    """The reply cannot be used. The message tells the model what to do differently."""


@dataclass
class Change:
    path: str
    content: Optional[str] = None                   # the whole file
    pairs: list[tuple[str, str]] = field(default_factory=list)
    delete: bool = False


MARKER = re.compile(r"^(<{6,}|>{6,})( |$)", re.M)


def safe_path(filepath: str) -> str:
    """The path inside the repository, or ValueError. The model chooses these names, so they are not trusted."""
    path = PurePosixPath(filepath.replace("\\", "/"))
    parts = [p for p in path.parts if p != "."]
    if path.is_absolute() or not parts or ".." in parts or ":" in filepath or any(p.lower().rstrip(". ") == ".git" for p in parts):
        raise EditError(f"The file is outside the repository: {filepath}")
    return "/".join(parts)


def _path_in(text: str) -> str:
    for word in re.sub(r"^(\w+):(?=\S)", r"\1 ", text.strip()).replace("=", " ").split():
        word = word.strip("*`'\"():,#<>")
        if word.startswith(("http:", "https:", "www.")):
            continue
        if (word.lower() in BARE_NAMES and (word[0].isupper() or len(text.split()) == 1)) or "/" in word or "\\" in word or re.fullmatch(r"\.?[\w-]+(\.[\w-]+)+", word):
            return word
    return ""


def parse_changes(reply: str) -> list[Change]:
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL)
    changes: dict[str, Change] = {}
    unnamed = 0
    for block in FENCE.finditer(reply):
        header, body = block.group(2).strip(), block.group(3)
        path = _path_in(header)
        if not path:
            # Some models write the name on the line above the block, or in a comment on its first line.
            above = reply[:block.start()].rstrip("\n").rsplit("\n", 1)[-1]
            first = body.lstrip().split("\n", 1)[0].strip()
            path = _path_in(above) if len(above.split()) <= 4 else ""
            if not path and first.startswith(("//", "#", "/*", "<!--")) and len(first.split()) <= 3:
                path = _path_in(first.lstrip("/#*<!- ").removesuffix("*/").removesuffix("-->"))
        if not path:
            unnamed += header.lower() not in SHELL
            continue
        path = safe_path(path)
        if header.lower().startswith("delete"):
            changes[path] = Change(path, delete=True)
            continue
        pairs = PAIR.findall(body)
        if not pairs and re.search(r"^<{5,9} ?SEARCH", body, re.MULTILINE):
            raise EditError(f"{path}: the SEARCH/REPLACE block is not complete.")
        if pairs and path in changes and changes[path].pairs:
            changes[path].pairs += pairs
        else:
            changes[path] = Change(path, pairs=pairs) if pairs else Change(path, content=body)
    if not changes:
        if "```" in reply and not unnamed:
            raise EditError("The last code block is not closed, so the answer was probably cut off. Make smaller changes.")
        raise EditError("No code block names its file. Start every block with ```language path/to/file.")
    return list(changes.values())


LOOK_PROMPT = """If you cannot do the task without seeing another file or a hidden part of one, do not guess. Answer with only this block,
one line for each file, lines or word you need, and you get them:
```show
path/to/file.py
path/to/long_file.py 120-260
search name_of_something
```"""


def parse_looks(reply: str) -> list[tuple[str, Optional[tuple[int, int]]]]:
    """What a model wants to see before it writes anything: (path, lines) or ("search word", None). Empty when the answer has changes."""
    wanted = []
    for block in FENCE.finditer(re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL)):
        if block.group(2).strip().lower() != "show":
            return []
        for line in block.group(3).splitlines():
            if word := re.match(r"\s*search\s+(\S.{1,80})$", line):
                wanted.append((f"search {word.group(1).strip()}", None))
            elif found := re.match(r"\s*(\S+?)(?:[\s:]+(\d+)\s*-\s*(\d+))?\s*$", line):
                try:
                    wanted.append((safe_path(found.group(1)), (int(found.group(2)), int(found.group(3))) if found.group(2) else None))
                except EditError:
                    pass
    return wanted[:8]


def _replace_once(text: str, search: str, replace: str, path: str) -> str:
    if not search.strip():
        raise EditError(f"{path}: SEARCH is empty. Copy the lines you want to change.")
    count = text.count(search)
    at = text.find(search)
    whole_lines = at == 0 or text[at - 1: at] == "\n"
    # Part of a line may be swapped for another part. For more, the indentation has to be worked out below.
    if count == 1 and (whole_lines or "\n" not in replace.strip("\n")):
        return text.replace(search, replace)
    if count > 1:
        raise EditError(f"{path}: the SEARCH text appears {count} times. Add more lines around it.")
    # Models often lose spaces at the end of lines or shift the whole block. Accept that if there is one match.
    lines, wanted = text.splitlines(keepends=True), search.splitlines()
    for clean in (str.rstrip, str.strip):
        target = [clean(line) for line in wanted]
        hits = [i for i in range(len(lines) - len(wanted) + 1) if [clean(line) for line in lines[i:i + len(wanted)]] == target]
        if len(hits) != 1:
            continue
        new = replace.splitlines(keepends=True)
        if clean is str.strip:
            have = next(line for line in lines[hits[0]:] if line.strip())
            gave = next(line for line in wanted if line.strip())
            shift = len(have) - len(have.lstrip()) - (len(gave) - len(gave.lstrip()))
            pad = have[: max(0, shift)]
            new = [pad + line if line.strip() and shift > 0 else line[-shift:] if shift < 0 and not line[:-shift].strip() else line for line in new]
        if new and not new[-1].endswith("\n"):
            new[-1] += "\n"
        return "".join(lines[: hits[0]] + new + lines[hits[0] + len(wanted):])
    raise EditError(f"{path}: the SEARCH text is not in the file. Copy the lines exactly as they are now.")


def _inside(root: str, path: str) -> str:
    full = os.path.realpath(os.path.join(root, path))
    # The repository itself may contain links that lead somewhere else.
    if os.path.commonpath([os.path.realpath(root), full]) != os.path.realpath(root):
        raise EditError(f"{path} leads outside the repository.")
    return full


def read_text(root: str, path: str) -> Optional[str]:
    """The file with \\n line ends, or None when it does not exist or is not text."""
    try:
        with open(_inside(root, path), "rb") as f:
            data = f.read()
        return None if b"\0" in data[:8000] else data.decode("utf-8").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError):
        return None


def _tests_in(text: str) -> list[str]:
    return re.findall(r"^[ \t]*(?:async[ \t]+)?def (test\w*)|\b((?:it|test)(?:\.\w+)?[ \t]*\([ \t]*(?:'[^'\n]*'|\"[^\"\n]*\"|`[^`\n]*`))", text, re.M)


def _check_tests_are_kept(path: str, original: Optional[str], text: Optional[str]) -> None:
    """Tests that are gone cannot fail. A model may rename tests or add some, but not end up with fewer."""
    old, new = _tests_in(original or ""), _tests_in(text or "")
    if text is not None and len(new) < len(old):
        gone = ", ".join(a or b for a, b in old if (a, b) not in new)
        raise EditError(f"{path} had {len(old)} tests and would have {len(new)}. Keep the existing tests and add yours. Missing: {gone[:600]}")


def write_files(root: str, files: dict[str, Optional[str]]) -> None:
    """Put these texts into the working copy, None deletes. A file keeps the line ends it has."""
    for path, text in files.items():
        full = _inside(root, path)
        if text is None:
            if os.path.exists(full):
                os.remove(full)
            continue
        windows = os.path.exists(full) and b"\r\n" in open(full, "rb").read()
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\r\n" if windows else "\n") as f:
            f.write(text)


def apply_changes(root: str, changes: list[Change], shown: set[str], original: Optional[dict[str, Optional[str]]] = None,
                  partly: frozenset[str] | set[str] = frozenset()) -> dict[str, Optional[str]]:
    """Write the changes and return the new text per file, None for a deleted one.

    `original` holds the files as they were before the task, to notice tests that disappear.

    A file that the model has not been shown may not be replaced or deleted, because that would silently
    throw away code it does not know about. For the same reason a file it saw only `partly` can be changed in places,
    but not replaced.
    """
    result: dict[str, Optional[str]] = {}
    for change in changes:
        full, old = _inside(root, change.path), read_text(root, change.path)
        if os.path.exists(full) and change.path in partly and not change.pairs:
            raise EditError(f"You have seen only parts of {change.path}. Change those with SEARCH/REPLACE, and do not write or delete the whole file.")
        if os.path.exists(full) and change.path not in shown and change.path not in partly:
            raise EditError(f"{change.path} already exists and you have not seen it. It is shown to you now.")
        if change.delete:
            if old is None:
                raise EditError(f"{change.path} cannot be deleted, because it does not exist.")
            result[change.path] = None
        elif change.pairs:
            if old is None:
                raise EditError(f"{change.path} does not exist. Write the whole file instead of SEARCH/REPLACE.")
            for search, replace in change.pairs:
                old = _replace_once(old, search, replace, change.path)
            result[change.path] = old
        else:
            result[change.path] = change.content
    for path, text in result.items():
        _check_tests_are_kept(path, (original or {}).get(path), text)
        # A marker the model misplaced. Files that had such lines before, like a guide to git, may keep them.
        if text and MARKER.search(text) and not MARKER.search(read_text(root, path) or ""):
            raise EditError(f"{path} would contain a leftover <<<<<<< or >>>>>>> line. Use the markers only around SEARCH and REPLACE.")
    write_files(root, result)
    return result


def make_diff(before: dict[str, Optional[str]], after: dict[str, Optional[str]]) -> str:
    parts = []
    for path in sorted(after):
        old, new = before.get(path), after[path]
        if old != new:
            parts += difflib.unified_diff(
                (old or "").splitlines(), (new or "").splitlines(),
                f"a/{path}" if old is not None else "/dev/null", f"b/{path}" if new is not None else "/dev/null", lineterm="",
            )
    return "\n".join(parts)

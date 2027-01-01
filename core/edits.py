"""Reads file changes out of a model's reply and applies them to a working copy.

A block names its file on the opening line. It holds the whole file, or SEARCH/REPLACE pairs for a small change:

    ```python src/app.py
    <<<<<<< SEARCH
    old lines
    =======
    new lines
    >>>>>>> REPLACE
    ```

Small models often write a correct change in another form, such as a diff. Those forms are understood as well (see _pairs_in).

The model chooses the names and the text, so both are checked. Either every change applies or none does.
"""
import difflib
import os
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Callable, Iterator, Optional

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
- Add or update tests that check the new behaviour with real assertions. Python: tests/test_*.py for pytest. JavaScript: *.test.js that `node --test` can run, unless the project has its own test script. Load `test` from `node:test`, and load the project's files the way the project does.
- At least one of your tests has to fail without your change. When the task is about a bug, that test shows the bug.
- Keep how existing files are loaded: a file with `module.exports` stays like that.
- Never weaken or remove an existing test to make it pass.
- No placeholders, no TODO, no shell commands. There are no tools here and nobody runs commands for you: answer with the code blocks right away."""

FENCE = re.compile(r"([ \t]*)(`{3,})([^`]*)$")
SEARCH, REPLACE = re.compile(r"<{5,9} ?SEARCH"), re.compile(r">{5,9} ?REPLACE")
DIFF_HEAD = re.compile(r"(--- |\+\+\+ |diff |index |new file|\\ No newline)")
DOCUMENT = re.compile(r"\.(md|mdx|markdown|rst|adoc)$", re.I)
CODE = re.compile(r"\.(py|[cm]?[jt]sx?|css|html?|sql|java|go|rs|rb|php|cs|c|h|cpp|json|toml)$", re.I)
PAIR = re.compile(r"<{5,9} ?SEARCH[^\n]*\n(.*?)^={5,9}[^\n]*\n(.*?)(?:^>{5,9} ?REPLACE|\Z)", re.DOTALL | re.MULTILINE)
SHELL = {"bash", "sh", "shell", "console", "terminal", "powershell", "cmd", "text", "txt", "diff"}
COMMANDS = SHELL - {"text", "txt", "diff"}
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


def typed_path(name: str) -> str:
    """safe_path() for a name that a model wrote. Small ones copy `path/to/` from the examples in their instructions."""
    return safe_path(re.sub(r"^(\./)?path/to/(?=.)", "", name.replace("\\", "/")))


def _path_in(text: str) -> str:
    for word in re.sub(r"^(\w+):(?=\S)", r"\1 ", text.strip()).replace("=", " ").split():
        word = word.strip("*`'\"():,#<>")
        if word.startswith(("http:", "https:", "www.")):
            continue
        if (word.lower() in BARE_NAMES and (word[0].isupper() or len(text.split()) == 1)) or "/" in word or "\\" in word or re.fullmatch(r"\.?[\w-]+(\.[\w-]+)+", word):
            return word
    return ""


@dataclass
class Fence:
    """A line of backticks."""
    line: int
    inner: bool          # indented, so it belongs to the text of a block
    ticks: int
    info: str            # what follows the backticks. A closing line has nothing there


def _name_of_block(lines: list[str], start: Fence) -> str:
    """The file a block is about. Some models write it on the line above, or in a comment on the first line."""
    if start.info.lower().partition(" ")[0] in COMMANDS and len(start.info.split()) > 2:
        return ""                            # ```bash cat package.json``` is a command and not a file
    if path := _path_in(start.info):
        return path
    above = next((line for line in reversed(lines[:start.line]) if line.strip()), "")
    if start.line > 2 and FENCE.match(lines[start.line - 1]) and FENCE.match(lines[start.line - 3]):
        above = lines[start.line - 2]        # the name has a small block of its own
    first = next((line.strip() for line in lines[start.line + 1:] if line.strip()), "")
    if first.startswith("--- ") and (named := re.search(r"^\+\+\+ (?:b/)?(\S+)", "\n".join(lines[start.line + 1:start.line + 8]), re.M)):
        return named[1]
    path = _path_in(above) if len(above.split()) <= 4 else ""
    if not path and first.startswith(("//", "#", "/*", "<!--")) and len(first.split()) <= 3:
        path = _path_in(first.lstrip("/#*<!- ").removesuffix("*/").removesuffix("-->"))
    return path


def _looks_open(lines: list[str], at: int) -> int:
    """How much a line of bare backticks looks like the beginning of a block: text that announces one, or an empty line, and then its content."""
    before = next((line for line in reversed(lines[:at]) if line.strip()), "")
    return (2 if before.rstrip().endswith(":") else 1 if not lines[at - 1].strip() else -1) + (1 if "".join(lines[at + 1:at + 2]).strip() else -1)


def _bare_name(lines: list[str], start: Fence) -> str:
    """The first line of a block when it is nothing but a name, and one that suits the language, like `shop/cart.py` above Python code.

    Everything less clear stays without a name. A list of files looks similar, and must never become the content of the first one.
    """
    first = "".join(lines[start.line + 1:start.line + 2]).strip()
    following = next((line for line in lines[start.line + 2:] if line.strip()), "")
    language = start.info.lower().partition(" ")[0]
    letters = iter(language)
    suits = language not in (*SHELL, "show", "plaintext") and all(letter in letters for letter in first.lower().rpartition(".")[2])      # p-y-thon, j-ava-s-cript
    code_follows = following and not FENCE.match(following) and _path_in(following) != following.strip()
    return first if suits and code_follows and _path_in(first) == first else ""


def _repeats_name(lines: list[str], start: Fence, path: str) -> bool:
    """Is the name of the file, which is known already, also the first line of the block? In code that line would be a mistake."""
    first, following = ([line.strip() for line in lines[start.line + 1:] if line.strip()] + ["", ""])[:2]
    plain = lambda name: name.replace("\\", "/").removeprefix("./")
    return plain(first) == plain(path) and bool(following) and not FENCE.match(following) and bool(CODE.search(path))


def _end_of_block(lines: list[str], start: Fence, later: list[Fence], document: bool) -> Optional[int]:
    """The line behind the last one of a block, or None when it is never closed.

    The first closing line is not always the right one, because a file can contain code blocks of its own. Every README does.
    """
    later = [f for f in later if f.ticks >= start.ticks]
    marks = lambda end, mark: sum(bool(mark.match(line)) for line in lines[start.line + 1:end])
    if later and marks(later[0].line, SEARCH):
        complete = (f.line for f in later if marks(f.line, SEARCH) == marks(f.line, REPLACE))
        return next(complete, next((f.line for f in later if not f.info), None))
    inside = False
    for n, f in enumerate(later):
        following = [bool(x.info) for x in later[n + 1:n + 3]]
        if f.info:
            # With a name, the next file starts here, and this one was not closed. But a document may show a file.
            if not inside and _path_in(f.info) and not (document and following == [False, False]):
                return f.line
            inside = True
        elif inside:
            inside = False
        elif (f.inner or document) and following[:1] == [False] and any(line.strip() for line in lines[f.line + 1:later[n + 1].line]) \
                and _looks_open(lines, f.line) >= _looks_open(lines, later[n + 1].line):
            inside = True                # another line of bare backticks follows, so this one opens a block without a language
        else:
            return f.line
    if not document:
        return next((f.line for f in later if not f.inner), None)
    # Some models close only the inner block when both end at the same place.
    return later[-1].line + 1 if later and not inside and not any(line.strip() for line in lines[later[-1].line + 1:]) else None


def _blocks(reply: str) -> Iterator[tuple[str, str, str, bool]]:
    """Every code block of a reply: what follows the opening backticks, the file it names, its text, and whether it is closed.

    When a block with a name is never closed, everything behind it belongs to it.
    """
    lines = re.sub(r"<think>.*?</think>", "", reply.replace("\r\n", "\n"), flags=re.DOTALL).split("\n")
    fences = [Fence(n, bool(m[1]), len(m[2]), m[3].strip()) for n, line in enumerate(lines) if (m := FENCE.match(line))]
    while fences:
        start = fences.pop(0)
        if start.inner:
            continue
        path, begin = _name_of_block(lines, start), start.line + 1
        if not path and (path := _bare_name(lines, start)):
            begin = next(n for n in range(begin + 1, len(lines)) if lines[n].strip())
        elif path and _repeats_name(lines, start, path):
            begin = next(n for n in range(begin, len(lines)) if lines[n].strip()) + 1
        document = bool(DOCUMENT.search(path)) or start.info.lower() in ("markdown", "md")
        end = _end_of_block(lines, start, fences, document)
        if end is None:
            if path:
                rest = "\n".join(lines[begin:]).rstrip("\n") + "\n"
                yield start.info, path, rest + ("```\n" if document and len(fences) % 2 else ""), False
                return
            continue
        yield start.info, path, "".join(f"{line}\n" for line in lines[begin:end]), True
        while fences and (fences[0].line < end or fences[0].line == end and not fences[0].info):
            fences.pop(0)


def _pairs_in(header: str, path: str, body: str) -> list[tuple[str, str]]:
    """The places a block wants to change, as (old text, new text). Empty when the block holds a whole file."""
    if not body.strip():
        return [("", "")]        # an empty new file, or one that stays as it is
    pairs, at = [], 0
    for found in PAIR.finditer(body):
        search, new, before = found.group(1), found.group(2), body[at:found.start()].lstrip("\n")
        if sum(bool(FENCE.match(line)) for line in f"{search}{new}".split("\n")) % 2:
            new = re.sub(r"^[ \t]*`{3,}\s*\Z", "", new, flags=re.M)       # the block was closed in front of the last marker as well
        # Nothing to search for, but some lines above it: the new lines belong behind those.
        pairs.append((before, before + new) if not search.strip() and before.strip() else (search, new))
        at = found.end()
    if pairs or path.lower().endswith((".diff", ".patch")):
        return pairs

    # A diff. Its line numbers are often wrong or missing, so only the text counts.
    lines = body.split("\n")
    start = next((n for n, line in enumerate(lines) if line.strip() and not DIFF_HEAD.match(line)), len(lines))
    signs = {line[0] for line in lines[start:] if line}
    called = lines[start:] and lines[start].startswith("@@") or header.lower().startswith(("diff", "patch"))
    looks = signs in ({"+"}, {" ", "+"}, {" ", "+", "-"}) and not path.lower().endswith((".txt", ".csv", ".tsv"))      # +49 30 ...
    if DOCUMENT.search(path) and not any(re.match(r"\+(?! )| \S", line) for line in lines[start:]):
        looks = False            # a list with + as its bullet
    if not (looks or called and signs & {"+", "-"}):
        return []
    hunk: list[str] = []
    for line in [*lines[start:], "@@"]:
        if not line.startswith("@@"):
            hunk += [line] if not line.startswith("\\") else []        # "\\ No newline at end of file"
            continue
        text = "\n".join(hunk).strip("\n").split("\n")
        old, new = ([line[1:] if line[:1] in (" ", sign) else line for line in text if line[:1] != other] for sign, other in ("-+", "+-"))
        if old != new:
            pairs.append(tuple("".join(f"{line}\n" for line in side) for side in (old, new)))
        hunk = []
    return pairs


def parse_changes(reply: str, finished: bool = False) -> list[Change]:
    """The changes in an answer. `finished`: the model ended by itself, so when the last block is not closed, only the closing line is missing."""
    changes: dict[str, Change] = {}
    unnamed, cut = 0, False
    for header, path, body, closed in _blocks(reply):
        if not closed and not finished:
            cut = True
            break
        if not path:
            unnamed += header.lower() not in SHELL
            continue
        path = typed_path(path)
        if header.lower().startswith("delete"):
            changes[path] = Change(path, delete=True)
            continue
        pairs = _pairs_in(header, path, body)
        if not pairs and re.search(r"^<{5,9} ?SEARCH", body, re.MULTILINE):
            raise EditError(f"{path}: the SEARCH/REPLACE block is not complete.")
        if pairs and path in changes and changes[path].pairs:
            changes[path].pairs += pairs
        else:
            changes[path] = Change(path, pairs=pairs) if pairs else Change(path, content=body)
    if not changes:
        if cut or "```" in reply and not unnamed:
            raise EditError("The last code block is not closed, so the answer was probably cut off. Make smaller changes.")
        if "```" not in reply:
            raise EditError("The answer has no code block. There are no tools here, so only the code blocks in an answer change files.")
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
    if bare := re.fullmatch(r"(?:<think>.*</think>)?\s*show\s*\n([^`]+)", reply, re.DOTALL):
        reply = f"```show\n{bare[1]}\n```"        # some forget the backticks when the answer is nothing else
    for header, _, body, closed in _blocks(reply):
        if header.lower().split()[:1] != ["show"] or not closed:
            return []
        for line in [header[4:], *body.splitlines()]:
            if word := re.match(r"\s*search\s+(\S.{1,80})$", line):
                wanted.append((f"search {word.group(1).strip()}", None))
            elif found := re.match(r"\s*(\S+?)(?:[\s:]+(\d+)\s*-\s*(\d+))?\s*$", line):
                try:
                    wanted.append((typed_path(found.group(1)), (int(found.group(2)), int(found.group(3))) if found.group(2) else None))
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
    # Models often add an empty line at the ends, lose spaces at the end of lines or shift the whole block. Accept that if there is one match.
    lines, wanted, new = text.splitlines(keepends=True), search.splitlines(), replace.splitlines(keepends=True)
    for end in (0, -1):
        while not wanted[end].strip():
            wanted.pop(end)
            if new and not new[end].strip():
                new.pop(end)
    for clean in (str.rstrip, str.strip):
        target = [clean(line) for line in wanted]
        hits = [i for i in range(len(lines) - len(wanted) + 1) if [clean(line) for line in lines[i:i + len(wanted)]] == target]
        if len(hits) != 1:
            continue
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


def _corrects(later: tuple[str, str], earlier: tuple[str, str]) -> bool:
    """Is the later replacement a new version of the earlier one? Not when that would lose a change that only the earlier one makes."""
    (new, text), (old, first) = later, earlier
    new, old = new.strip(), old.strip()
    if not new or not old:
        return False
    if old in new:
        return old not in text
    before, found, after = old.partition(new)
    return bool(found) and first.strip().startswith(before) and first.strip().endswith(after)


def _replace_all(text: str, pairs: list[tuple[str, str]], path: str) -> str:
    """The replacements in one file, in order. Some models correct themselves in the same answer: then the last version of a place counts."""
    result = text
    for n, (search, replace) in enumerate(pairs):
        try:
            result = _replace_once(result, search, replace, path)
        except EditError:
            others = [pair for pair in pairs[:n] if not _corrects((search, replace), pair)]
            if len(others) == n:
                raise
            return _replace_all(text, others + pairs[n:], path)
    return result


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
                  partly: frozenset[str] | set[str] = frozenset(), finish: Optional[Callable[[dict[str, Optional[str]]], None]] = None) -> dict[str, Optional[str]]:
    """Write the changes and return the new text per file, None for a deleted one.

    `original` holds the files as they were before the task, to notice tests that disappear.

    A file that the model has not been shown may not be replaced or deleted, because that would silently
    throw away code it does not know about. For the same reason a file it saw only `partly` can be changed in places,
    but not replaced.

    `finish` gets the new texts before they are written. It may correct them, or raise an EditError.
    """
    result: dict[str, Optional[str]] = {}
    for change in changes:
        full, old = _inside(root, change.path), read_text(root, change.path)
        if (old or "").strip() and change.pairs and not any(part.strip() for pair in change.pairs for part in pair):
            continue             # an empty block. Models that mention a file they leave alone do not want to empty it
        if os.path.exists(full) and change.path in partly and not change.pairs:
            raise EditError(f"You have seen only parts of {change.path}. Change those with SEARCH/REPLACE, and do not write or delete the whole file.")
        if os.path.exists(full) and change.path not in shown and change.path not in partly:
            raise EditError(f"{change.path} already exists and you have not seen it. It is shown to you now.")
        if change.delete:
            if old is None:
                raise EditError(f"{change.path} cannot be deleted, because it does not exist.")
            result[change.path] = None
        elif change.pairs:
            if not (old or "").strip() and not any(search.strip() for search, _ in change.pairs):
                result[change.path] = "".join(new for _, new in change.pairs)       # nothing was there before
                continue
            if old is None:
                raise EditError(f"{change.path} does not exist. Write the whole file instead of SEARCH/REPLACE.")
            result[change.path] = _replace_all(old, change.pairs, change.path)
        else:
            result[change.path] = change.content
    if finish:
        finish(result)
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

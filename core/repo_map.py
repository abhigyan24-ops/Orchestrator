"""What a model needs to know about a repository before it changes it: which files there are, what is in them,
and which ones matter for the task."""
import ast
import math
import os
import re
from collections import Counter

from core.edits import read_text

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "coverage", "vendor", "target"}
SKIP_FILES = re.compile(r"(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|\.min\.(js|css)|\.map)$")
CODE = (".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
MAX_FILE_BYTES = 200_000
EXCERPT_CHARS = 1500            # less of a file than this says nothing about it
# Files in which a repository tells coding tools how to work in it. The first one counts, the others usually repeat it.
GUIDES = ("AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md", "GEMINI.md", ".cursorrules", "CONTRIBUTING.md")
STOP_WORDS = set("the and for with that this from into add new use make must should when each all any are can not have has file files code test tests".split())


def list_files(root: str) -> list[str]:
    found = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        found += [os.path.relpath(os.path.join(folder, f), root).replace("\\", "/") for f in sorted(files)]
    return found


def outline(path: str, text: str) -> list[str]:
    """The functions and classes of a file, so a model can find its way without reading all of it."""
    if path.endswith(".py"):
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return []
        names = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names.append(f"{node.name}({', '.join(a.arg for a in node.args.args)})")
            elif isinstance(node, ast.ClassDef):
                methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                names.append(f"class {node.name}" + (f": {', '.join(methods[:12])}" if methods else ""))
        return names
    if path.endswith(CODE):
        return [
            f"class {m[1]}" if m[0] == "class" else m[1]
            for m in re.findall(
                r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(function|class|const(?=\s+\w+\s*=\s*(?:async\s*)?(?:\(|function|\w+\s*=>)))\s*\*?\s*(\w+)",
                text, re.MULTILINE)
        ]
    return []


def _words(text: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [w for w in re.findall(r"[a-z][a-z0-9]{2,}", spaced.lower().replace("_", " ")) if w not in STOP_WORDS]


DEFINES = re.compile(r"\b(?:function|class|const|let|var|def|func|fn|interface|type|struct|enum|trait|impl|module|object)\b\s*\*?\s*([\w$]+)")


def _name(path: str, lines: list[str], at: int) -> str:
    """What begins on this line. A comment in front of it does not count."""
    line = next((x for x in lines[at - 1:at + 12] if x.strip() and not re.match(r"\s*(//|/\*|\*|--)", x)), "")
    if found := DEFINES.search(line):
        return found.group(1)
    return line.strip("# {").strip()[:40] if path.endswith((".md", ".css", ".scss")) else ""


def _cuts(path: str, lines: list[str]) -> dict[int, str]:
    """The lines on which something new begins, counted from 1, with its name."""
    cuts: dict[int, str] = {}
    if path.endswith(".py"):
        try:
            tree = ast.parse("\n".join(lines))
        except (SyntaxError, ValueError):
            tree = None
        for node in tree.body if tree else []:
            for part, owner in [(node, ""), *((n, f"{node.name}.") for n in (node.body if isinstance(node, ast.ClassDef) else []))]:
                if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    cuts[min([part.lineno, *(d.lineno for d in part.decorator_list)])] = f"{'class ' if isinstance(part, ast.ClassDef) else ''}{owner}{part.name}"
        if tree:
            return cuts
    # Other languages: whatever starts at the left edge after an empty line or a closing bracket.
    for i, line in enumerate(lines[1:], 2):
        if re.match(r"[\w@#.<\[*/]", line) and re.fullmatch(r"\s*|[\s\])};,]*", lines[i - 2]):
            cuts[i] = _name(path, lines, i)
    return cuts


def _sections(path: str, lines: list[str]) -> list[tuple[int, int, str]]:
    """The whole file in pieces of a few dozen lines: first line, last line, name."""
    cuts, starts = _cuts(path, lines), {1: ""}
    for at, name in sorted(cuts.items()):
        while at > 2 and re.match(r"\s*(#|//|/\*|\*|--)", lines[at - 2]) and at - 1 not in starts:
            at -= 1      # a comment belongs to what comes after it
        starts[at] = name
    result = []
    ordered = sorted(starts)
    for first, following in zip(ordered, [*ordered[1:], len(lines) + 1]):
        name, last = starts[first], following - 1
        while last - first > 80:       # a very long function is cut at an empty line
            middle = next((i for i in range(first + 60, first + 30, -1) if not lines[i - 1].strip()), first + 60)
            result.append((first, middle, name))
            first = middle + 1
        result.append((first, last, name))
    return result


def excerpt(path: str, text: str, query: str, limit: int, wanted: list[tuple[int, int]] = ()) -> str:
    """The parts of a long file that matter for a task. Marked lines stand for what is left out.

    `wanted` are lines that somebody asked for. Lines named in the query, as in an error message, count as well.
    """
    lines = text.split("\n")
    sections = _sections(path, lines)
    named = re.escape(os.path.basename(path))
    spots = [(int(n), int(n)) for n in re.findall(rf"{named}\W{{1,3}}(?:line )?(\d{{1,6}})", query)] + list(wanted)
    words = set(_words(query))
    bags = [Counter(_words("\n".join(lines[a - 1:b]))) for a, b, _ in sections]
    weight = {w: math.log(1 + len(bags) / having) for w in words if (having := sum(1 for bag in bags if w in bag))}

    def score(i: int) -> float:
        first, last, name = sections[i]
        value = sum(weight[w] * bags[i][w] / (bags[i][w] + 1.5) for w in weight if w in bags[i]) + 2 * sum(weight.get(w, 0) for w in set(_words(name)))
        return value + 1000 * any(a <= last and b >= first for a, b in spots) + (500 if i == 0 else 0)      # the first one has the imports

    chosen, left = {}, limit
    for i in sorted(range(len(sections)), key=lambda i: (-score(i), i)):
        first, last, _ = sections[i]
        size = sum(len(line) + 1 for line in lines[first - 1:last])
        if size > left and not chosen:
            while size > left and last > first:
                size -= len(lines[last - 1]) + 1
                last -= 1
        if size <= left - 160 * bool(chosen):
            chosen[i] = last
            left -= size + 160       # room for the line that marks a gap
    parts, at = [], 1

    def gap(until: int) -> None:
        if until >= at:
            names = [n for a, b, n in sections if n and a >= at and b <= until]
            parts.append(f"[... lines {at}-{until} are not shown{': ' + ', '.join(dict.fromkeys(names)) if names else ''}"[:150] + " ...]")

    for i in sorted(chosen):
        first = sections[i][0]
        gap(first - 1)
        parts += lines[first - 1:chosen[i]]
        at = chosen[i] + 1
    gap(len(lines))
    return "\n".join(parts)


def share(sizes: dict[str, int], limit: int) -> dict[str, int]:
    """How much of each file fits. Short files are shown completely, and the long ones get equal parts of the rest.
    When there are too many files, the last ones are left out."""
    paths = list(sizes)
    while paths:
        given, left = {}, limit
        for n, path in enumerate(sorted(paths, key=sizes.get)):
            given[path] = min(sizes[path], left // (len(paths) - n))
            left -= given[path]
        if all(given[p] == sizes[p] or given[p] >= EXCERPT_CHARS for p in paths) or len(paths) == 1:
            return {p: given[p] for p in paths}
        paths.pop()
    return {}


class RepoMap:
    def __init__(self, root: str):
        self.root = root
        self.texts: dict[str, str] = {}
        self.other: list[str] = []
        for path in list_files(root):
            small = os.path.getsize(os.path.join(root, path)) <= MAX_FILE_BYTES
            text = None if SKIP_FILES.search(path) or not small else read_text(root, path)
            if text is None:
                self.other.append(path)
            else:
                self.texts[path] = text

    def rank(self, query: str) -> list[str]:
        """Files by how well they fit the task. Rare words count more, and a match in the path counts most."""
        wanted = set(_words(query))
        bags = {p: Counter(_words(t)) for p, t in self.texts.items()}
        scores = {}
        for word in wanted:
            having = sum(1 for bag in bags.values() if word in bag) or 1
            weight = math.log(1 + len(bags) / having)
            for path, bag in bags.items():
                size = 1 + sum(bag.values()) / 400
                scores[path] = scores.get(path, 0) + weight * (bag[word] / (bag[word] + size)) + (2 * weight if word in _words(path) else 0)
        for path in self.texts:   # a file the task names outright always comes first
            if path in query or (len(os.path.basename(path)) > 4 and os.path.basename(path) in query):
                scores[path] = scores.get(path, 0) + 100
        return sorted((p for p in scores if scores[p] > 0), key=lambda p: (-scores[p], p))

    def overview(self, limit: int, query: str = "") -> str:
        """All files with their outlines. When that is too long, the files that fit the task keep their outline."""
        if not self.texts and not self.other:
            return "(The repository is empty.)"
        order = self.rank(query) + [p for p in self.texts if p]
        lines: dict[str, str] = {p: p for p in [*self.texts, *self.other]}
        used = sum(len(p) + 1 for p in lines)
        if used > limit:
            kept = list(dict.fromkeys([*order, *self.other]))
            while kept and used > limit:
                used -= len(kept.pop()) + 1
            hidden = len(lines) - len(kept)
            return "\n".join(sorted(kept)) + f"\n({hidden} more files are not listed)"
        for path in dict.fromkeys(order):
            text = self.texts[path]
            names = outline(path, text)
            line = f"{path} ({text.count(chr(10)) + 1} lines)" + (f": {'; '.join(names)}"[:400] if names else "")
            if used + len(line) - len(lines[path]) <= limit:
                used += len(line) - len(lines[path])
                lines[path] = line
        return "\n".join(lines[p] for p in sorted(lines))

    def choose(self, asked: list[str], query: str, limit: int) -> list[str]:
        """The files to show: those the scout asked for, then the best matches while they fit. Of a long file only parts are shown."""
        chosen, used = [], 0
        for path in dict.fromkeys([*asked, *self.rank(query)[:8]]):
            text = self.texts.get(path)
            if text is None:
                continue
            size = min(len(text), max(EXCERPT_CHARS, limit // 3))
            if used + size <= limit:
                chosen.append(path)
                used += size
        return chosen

    def guide(self, limit: int = 3000) -> str:
        """What the repository tells coding tools about itself."""
        for path in GUIDES:
            if text := self.texts.get(path, "").strip():
                return f"({path})\n{text[:limit]}" + ("\n[...]" if len(text) > limit else "")
        return ""

    def search(self, word: str, limit: int = 30) -> str:
        """Where a word appears, one line for each place."""
        found = [f"{path}:{n}: {line.strip()[:160]}" for path in self.texts for n, line in enumerate((read_text(self.root, path) or "").split("\n"), 1) if word in line]
        return "\n".join(found[:limit]) + (f"\n({len(found) - limit} more)" if len(found) > limit else "") or "(nowhere)"

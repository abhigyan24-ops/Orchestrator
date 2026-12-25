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
        """The files to show: those the model asked for, then the best matches while they fit."""
        chosen, used = [], 0
        for path in dict.fromkeys([*asked, *self.rank(query)[:8]]):
            text = self.texts.get(path)
            if text is not None and used + len(text) <= limit:
                chosen.append(path)
                used += len(text)
        return chosen

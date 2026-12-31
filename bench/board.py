"""The tasks and the saved results of the scoreboard. The web page and the measuring program both read them from here."""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
PICKER = HERE.parent / "picker" / "report.json"
LABELS = {"opencode": "OpenCode", "codex": "Codex", "claude": "Claude Code", "copilot": "GitHub Copilot", "kiro": "Kiro", "cursor": "Cursor"}


@dataclass
class Task:
    name: str
    title: str = ""
    level: str = ""
    language: str = ""
    text: str = ""
    start: dict[str, str] = field(default_factory=dict)       # the project at the beginning
    solution: dict[str, str] = field(default_factory=dict)    # proves that the task can be solved
    hidden: dict[str, str] = field(default_factory=dict)      # the tests that decide

    @property
    def prompt(self) -> str:
        return f"{self.title}\n\n{self.text}"


def read_task(path: Path) -> Task:
    head, *sections = re.split(r"^=== (start|solution|hidden): (\S+)\n", path.read_text(encoding="utf-8"), flags=re.M)
    facts, _, text = head.partition("\n\n")
    task = Task(path.stem, text=text.strip(), **dict(line.split(": ", 1) for line in facts.splitlines()))
    for kind, name, content in zip(*[iter(sections)] * 3):
        getattr(task, kind)[name] = content
    return task


def all_tasks(folder: str = "tasks") -> list[Task]:
    """`practice` has the tasks for trying out changes of the team. They are not on the scoreboard."""
    return [read_task(path) for path in sorted((HERE / folder).glob("*.md"))]


def overview() -> dict:
    """What the page shows: the tasks, and the participants with the most solved tasks first, the faster one first when equal."""
    tasks = [{"name": t.name, "title": t.title, "level": t.level, "language": t.language} for t in all_tasks()]
    known, rows = {t["name"] for t in tasks}, []
    for path in RESULTS.glob("*.json"):
        row = json.loads(path.read_text(encoding="utf-8"))
        row["results"] = {name: result for name, result in row["results"].items() if name in known}
        if row["results"]:
            solved = [r["seconds"] for r in row["results"].values() if r["solved"]]
            rows.append(row | {"name": path.stem, "solved": len(solved), "seconds": median(r["seconds"] for r in row["results"].values())})
    rows.sort(key=lambda r: (-r["solved"], r["seconds"], r["name"]))
    picker = json.loads(PICKER.read_text(encoding="utf-8")) if PICKER.exists() else None
    return {"tasks": tasks, "rows": rows, "picker": picker}

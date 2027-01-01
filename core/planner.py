"""Turns what the project head answers into a draft, and a draft into tasks in the queue."""
import re
import shutil
import tempfile
from typing import List, Optional

from asyncpg import Connection

from core import context_manager, pm_llm
from core.edits import EditError, typed_path
from core.git_agent import GitAgent
from core.isolation import work_folder
from core.models import Task
from core.repo_map import RepoMap
from core.task_manager import add_task
from core.team import developer_for
from db.connection import transaction


def _text(value) -> str:
    """Models return some fields as a string and sometimes as a list."""
    if isinstance(value, list):
        return "\n".join(f"- {item}" for item in value)
    return str(value or "")


def _complexity(value) -> int:
    try:
        return min(5, max(1, int(value)))
    except (TypeError, ValueError):
        return 1


def _name(task: dict):
    """What dependencies refer to: the key of a draft task, or the title in a plan as the model wrote it."""
    return task.get("key") or task.get("title")


def _parents(task: dict, names: set) -> set:
    """The tasks this one waits for. Models return a list, one title or nothing, and sometimes invent titles."""
    value = task.get("depends_on") or []
    return {t for t in ([value] if isinstance(value, str) else value) if isinstance(t, str) and t in names and t != _name(task)}


def order_by_dependency(plan: List[dict]) -> List[dict]:
    """Put each task after the ones it depends on, and change the order no more than that needs. Raises ValueError for a cycle."""
    names = {_name(t) for t in plan}
    ordered, done, left = [], set(), list(plan)
    while left:
        following = next((t for t in left if _parents(t, names) <= done), None)
        if following is None:
            raise ValueError("The plan has tasks that wait for each other.")
        ordered.append(following)
        done.add(_name(following))
        left.remove(following)
    return ordered


# ---- The draft ----
# A draft is a list of tasks in the order of the work: key, title, category, brief, acceptance_criteria, complexity_score,
# files and depends_on (keys). The key stays the same when the title changes.

MAX_TASKS = 20


def _category(value) -> str:
    role = developer_for(_text(value))
    return "testing" if role == "tester" else role


def _files(value) -> list[str]:
    """The files a task will probably change. A whole folder says too little, and then nothing is known."""
    paths = []
    for name in map(str.strip, _strings(value)[:30]):
        try:
            paths.append(typed_path(name)[:200])
        except EditError:
            return []
        if name.endswith("/") or "*" in name:
            return []
    return list(dict.fromkeys(paths))


def _fields(raw: dict) -> dict:
    """The fields that were really sent, each in its proper form. What is missing is left alone."""
    text = lambda name, limit: _text(raw[name]).replace("\x00", "").strip()[:limit]
    fields = {name: text(name, limit) for name, limit in (("title", 200), ("brief", 4000), ("acceptance_criteria", 2000)) if raw.get(name) is not None}
    if not fields.get("title"):
        fields.pop("title", None)
    if raw.get("category"):
        fields["category"] = _category(raw["category"])
    if raw.get("complexity_score") is not None:
        fields["complexity_score"] = _complexity(raw["complexity_score"])
    if raw.get("files") is not None:
        fields["files"] = _files(raw["files"])
    return fields


def _new_task(key: str, fields: dict) -> dict:
    return {"key": key, "title": "Untitled task", "category": "general", "brief": "", "acceptance_criteria": "",
            "complexity_score": 1, "files": [], "depends_on": []} | fields


def _new_key(used) -> str:
    return f"t{max((int(k[1:]) for k in used if re.fullmatch(r't[0-9]{1,6}', k)), default=0) + 1}"


def _strings(value) -> list[str]:
    return [v for v in ([value] if isinstance(value, str) else value if isinstance(value, list) else []) if isinstance(v, str)]


def _settle(tasks: list[dict], before: dict[str, dict]) -> list[dict]:
    """Repair the dependencies and the order. Whatever waited for a removed task now waits for what that one waited for."""
    here = {t["key"] for t in tasks}

    def existing(key: str, seen: frozenset) -> set:
        if key in here:
            return {key}
        if key in seen or key not in before:
            return set()
        return {k for parent in before[key]["depends_on"] for k in existing(parent, seen | {key})}

    for t in tasks:
        t["depends_on"] = sorted({k for d in t["depends_on"] for k in existing(d, frozenset())} - {t["key"]}, key=lambda k: (len(k), k))
    return order_by_dependency(tasks)


def _waits(tasks: dict[str, dict], key: str, other: str) -> bool:
    """Does this task wait for the other one, directly or through others?"""
    seen, look = set(), [key]
    while look:
        for parent in tasks[look.pop()]["depends_on"]:
            if parent == other:
                return True
            if parent in tasks and parent not in seen:
                seen.add(parent)
                look.append(parent)
    return False


def _arrange(tasks: list[dict], new: set[str], moved: set[str]) -> list[dict]:
    """Two rules that the project head knows but does not always follow. They apply to the tasks it just added or moved.

    Developers write the tests for their own change, so separate test tasks in a plan with code only cost quota.
    Documentation waits for the code, or it would describe something that may never be finished.
    """
    is_code = lambda t: t["category"] not in ("docs", "testing")
    if any(is_code(t) for t in tasks):
        tasks = [t for t in tasks if t["category"] != "testing" or t["key"] not in new]
    late = {t["key"] for t in tasks if not is_code(t)}
    for t in tasks:
        if is_code(t) and t["key"] in new | moved:
            t["depends_on"] = [k for k in t["depends_on"] if k not in late]
    by_key = {t["key"]: t for t in tasks}
    for key in late:
        for t in tasks:
            if is_code(t) and (key in new | moved or t["key"] in new) and t["key"] not in by_key[key]["depends_on"] and not _waits(by_key, t["key"], key):
                by_key[key]["depends_on"].append(t["key"])
    return tasks


def revise(draft: list[dict], answer: dict) -> list[dict]:
    """Apply what the project head answered. It names only tasks that are new, changed or removed, so it cannot lose the others."""
    before = {t["key"]: t for t in draft}
    keys = {t["title"].lower(): t["key"] for t in draft} | {k: k for k in before}
    find = lambda name: keys.get(name) or keys.get(name.strip().lower())
    gone = {find(name) for name in _strings(answer.get("remove"))}
    tasks = {k: t | {"depends_on": list(t["depends_on"])} for k, t in before.items() if k not in gone}
    new, moved, sent = set(), set(), []
    for raw in answer.get("tasks") if isinstance(answer.get("tasks"), list) else []:
        if not isinstance(raw, dict):
            continue
        fields = _fields(raw)
        # Without a key, a title that is already there means that task.
        named = raw["key"] if isinstance(raw.get("key"), str) else ""
        key = named if named in tasks else find(fields.get("title", ""))
        if key in tasks and key not in new:
            tasks[key] |= fields
        elif "title" in fields and len(tasks) < MAX_TASKS:
            key = _new_key([*before, *tasks])
            tasks[key] = _new_task(key, fields)
            new.add(key)
        else:
            continue
        keys[tasks[key]["title"].lower()] = key
        if named:
            keys.setdefault(named, key)
        sent.append((key, raw))
    for key, raw in sent:
        if "depends_on" in raw:
            tasks[key]["depends_on"] = [k for k in map(find, _strings(raw["depends_on"])) if k and k != key]
            if key in before and set(tasks[key]["depends_on"]) != set(before[key]["depends_on"]):
                moved.add(key)
    result = list(tasks.values())
    if order := [k for k in map(find, _strings(answer.get("order"))) if k]:
        result.sort(key=lambda t: order.index(t["key"]) if t["key"] in order else len(order))
    everything = before | {t["key"]: dict(t) for t in result}
    return _settle(_arrange(result, new, moved), everything)


def edit(draft: list[dict], tasks: list[dict]) -> list[dict]:
    """The draft as a person changed it. Their choices stand, only impossible orders are refused."""
    before, result = {t["key"]: t for t in draft}, []
    for raw in tasks[:MAX_TASKS]:
        used = {t["key"] for t in result}
        key = raw.get("key") if raw.get("key") in before and raw.get("key") not in used else _new_key([*before, *used])
        result.append(_new_task(key, _fields({"files": before.get(key, {}).get("files")} | raw)) | {"depends_on": _strings(raw.get("depends_on"))})
    return _settle(result, before)


def _difference(old: list[dict], new: list[dict]) -> str:
    """What changed, worked out from the drafts and not from what the model says it did."""
    was, now = {t["key"]: t for t in old}, {t["key"]: t for t in new}
    quoted = lambda tasks: ", ".join(f"“{t['title']}”" for t in tasks)
    parts = [(name, quoted(tasks)) for name, tasks in (
        ("Added", [t for t in new if t["key"] not in was]),
        ("Changed", [t for t in new if t["key"] in was and t != was[t["key"]]]),
        ("Removed", [t for t in old if t["key"] not in now]),
    ) if tasks]
    if [k for k in was if k in now] != [k for k in now if k in was]:
        return "\n".join([*(f"{name}: {text}" for name, text in parts), "The order changed."])
    return "\n".join(f"{name}: {text}" for name, text in parts)


def read_answer(draft: list[dict], answer: dict) -> tuple[str, bool, list[dict], str]:
    """What the head says, whether that is a question, the new draft, and a note about what changed. ValueError if there is nothing in it."""
    said, question = (_text(answer.get(name)).strip()[:2000] for name in ("reply", "question"))
    tasks = revise(draft, answer)
    if not draft and not tasks and not question:
        question, said = said, ""   # without a plan, whatever it says is something it wants to know
    if not (said or question or tasks != draft):
        raise ValueError("The project head gave an empty answer.")
    note = _difference(draft, tasks) if draft else ""
    if draft and not note and not question:
        note = "The draft stays as it is."
    return "\n\n".join(p for p in (said, question) if p) or ("Here is a draft." if not draft else ""), bool(question), tasks, note


async def _outline(repo_url: Optional[str], query: str, limit: int = 10_000) -> str:
    """What is in the repository, so the plan fits it. Planning also works without."""
    if not repo_url:
        return ""
    folder = tempfile.mkdtemp(prefix="orchestrator_plan_", dir=work_folder())
    try:
        await GitAgent(repo_url, folder).clone_repo()
        return RepoMap(folder).overview(limit, query)
    except (RuntimeError, ValueError, OSError) as e:
        print(f"Planner: could not read the repository: {e}")
        return ""
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def create_tasks(project_id: str, repo_url: Optional[str], request: str, draft: list[dict], conn: Connection) -> List[Task]:
    """Put a draft on the board. The caller's transaction decides that all of it is created, or nothing."""
    created: dict[str, Task] = {}
    for t in order_by_dependency(draft):
        created[t["key"]] = await add_task(
            project_id=project_id,
            title=t["title"],
            category=t["category"],
            brief=t["brief"],
            description=request,   # the original request, in case the plan left out a detail
            acceptance_criteria=t["acceptance_criteria"],
            complexity_score=t["complexity_score"],
            depends_on=sorted(created[k].id for k in t["depends_on"]),
            repo_url=repo_url,
            files=t.get("files", ()),
            conn=conn,
        )
    return list(created.values())


async def plan_feature(project_id: str, description: str, repo_url: Optional[str] = None) -> List[Task]:
    """Plan and create the tasks in one step, for coding tools. People talk to the head first, see core/plans.py."""
    ctx = await context_manager.get_context(project_id)
    plan = await pm_llm.decompose_feature(project_id, description, ctx.model_dump_json() if ctx else "", await _outline(repo_url, description))
    draft = revise([], {"tasks": plan})
    if not draft:
        raise ValueError("The PM model did not return a usable plan.")
    async with transaction() as conn:
        return await create_tasks(project_id, repo_url, description[:4000], draft, conn)

"""One finished plan as a file: the conversation, every step of every task, and what it used.

The replay page (replay/) plays such a file to anybody, without a server behind it. So everything that could be private is
taken out here: keys, addresses of people, the names of connected computers and the folders of the server. A person still
looks at the file before it is published.
"""
import os
import re
from datetime import datetime, timezone

from core import plans
from core.models import TaskStatus
from db.connection import transaction

MAX_TEXT = 8_000
OVER = {TaskStatus.DONE.value, TaskStatus.CANCELLED.value, TaskStatus.FAILED.value, TaskStatus.TESTS_FAILED.value, TaskStatus.PENDING.value}
# What a viewer learns nothing from.
NOISE = re.compile(r"^(Created|Taken by the swarm|In progress|Ready\b|Back in the queue$)")
SECRET_NAMES = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|DATABASE_URL")
PRIVATE = [
    (re.compile(r"\b(gh[pousr]_|github_pat_|sk-|gsk_|AIza|nvapi-|run_|xox[a-z]-|AKIA)[A-Za-z0-9_\-]{8,}"), "[key removed]"),
    (re.compile(r"\b\w+://[^\s/:@]+:[^\s/@]+@"), "[address removed]"),
    (re.compile(r"(?<![\w.+-])[\w.+-]+@(?!example\.)[\w-]+(\.[\w-]+)*\.[A-Za-z]{2,}\b"), "[e-mail removed]"),
    (re.compile(r"(?:[A-Za-z]:)?[\\/][^\s'\":*?<>|]*orchestrator_\w+"), "/work"),
    (re.compile(r"(?:[A-Za-z]:[\\/]Users|/home|/Users)[\\/][^\s\\/'\":]+"), "/home/user"),
]


def clean(text: str, computers: list[str] = ()) -> str:
    """Without anything private, and not longer than somebody would read."""
    for name, value in os.environ.items():
        if SECRET_NAMES.search(name) and len(value) >= 8:
            text = text.replace(value, "[key removed]")
    for pattern, instead in PRIVATE:
        text = pattern.sub(instead, text)
    text = re.sub(r"^(\S+) on .+? started to work$", r"\1 started to work", text)
    text = re.sub(r"^(\S+) on .+ (\([^()]+\) (?:changed|gave) )", r"\1 \2", text)
    for name in sorted(computers, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "a computer", text)
    if len(text) > MAX_TEXT:
        text = f"{text[:MAX_TEXT * 3 // 4]}\n[...]\n{text[-MAX_TEXT // 4:]}"
    return text


async def record(plan_id: int) -> dict:
    plan = await plans.get(plan_id)
    if not plan["approved_at"]:
        raise plans.Conflict("Only an approved plan can be recorded.")
    async with transaction() as c:
        tasks = await c.fetch(
            "SELECT id, title, category, status, complexity_score, pr_url, brief, acceptance_criteria FROM tasks WHERE plan_id = $1 ORDER BY id", plan_id)
        ids = [t["id"] for t in tasks]
        parents = await c.fetch("SELECT task_id, depends_on_id FROM task_dependencies WHERE task_id = ANY($1::int[]) ORDER BY 1, 2", ids)
        history = await c.fetch("SELECT task_id, kind, message, detail, created_at FROM task_events WHERE task_id = ANY($1::int[]) ORDER BY created_at, id", ids)
        calls = await c.fetch(
            "SELECT provider, model, prompt_tokens + completion_tokens AS tokens, created_at FROM llm_calls WHERE task_id = ANY($1::int[]) ORDER BY id", ids)
        computers = [r["name"] for r in await c.fetch("SELECT name FROM runners")]
    if not tasks:
        raise plans.Conflict("The tasks of this plan were created before recordings existed.")
    if any(t["status"] not in OVER for t in tasks):
        raise plans.Conflict("The team is still working on this plan. Save the recording when every task is finished.")

    number = {id_: n for n, id_ in enumerate(ids, 1)}
    start = plan["messages"][0]["created_at"]

    def after(time: datetime) -> int:
        return max(0, round((time - start).total_seconds()))

    steps = [{"at": after(m["created_at"]), "kind": m["author"], "text": clean(m["text"], computers)} for m in plan["messages"]]
    steps.append({"at": after(plan["approved_at"]), "kind": "approved", "text": ""})
    for e in history:
        if e["kind"] == "status" and NOISE.match(e["message"]):
            continue
        so_far = [x for x in calls if x["created_at"] <= e["created_at"]]
        steps.append({
            "at": after(e["created_at"]), "kind": e["kind"], "task": number[e["task_id"]], "title": clean(e["message"], computers),
            "text": clean(e["detail"] or "", computers), "calls": len(so_far), "tokens": sum(x["tokens"] for x in so_far)})
    steps.sort(key=lambda s: s["at"])       # stable, so steps of the same second keep their order
    return {
        "format": 1, "recorded": datetime.now(timezone.utc).date().isoformat(), "project": clean(plan["project_id"], computers),
        "repo": clean(plan["repo_url"] or "", computers),
        "tasks": [{
            "title": clean(t["title"], computers), "category": t["category"], "status": t["status"], "difficulty": t["complexity_score"], "pr": t["pr_url"] or "",
            "text": clean(t["brief"] or "", computers), "done_when": clean(t["acceptance_criteria"] or "", computers),
            "builds_on": [number[p["depends_on_id"]] for p in parents if p["task_id"] == t["id"] and p["depends_on_id"] in number]} for t in tasks],
        "steps": steps, "calls": len(calls), "tokens": sum(x["tokens"] for x in calls),
        "models": sorted({f"{x['provider']}/{x['model']}" for x in calls}),
    }

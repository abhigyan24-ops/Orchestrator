"""How good are the checks that the examiner writes (core/examiner.py)? They should notice mistakes, and leave correct work alone.

So this program plants one small mistake at a time into the correct solution of a task, such as `<` instead of `<=` or a forgotten line.
It keeps those that only some of the hidden tests notice, because a mistake that breaks everything is easy to find. Then it counts
how many of them the examiner's checks notice, and how many of the checks refuse the correct solution.

    python bench/exam.py ask now practice       a model writes checks with the words that the team uses now, twice for each task
    python bench/exam.py ask before practice    the same with the words in bench/exam/before.txt
    python bench/exam.py score                  compares everything that was asked
    python bench/exam.py plant                  plants the mistakes again, which is only needed for new tasks

EXAM_URL, EXAM_MODEL and EXAM_KEY say which model writes, and EXAM_PAUSE how many seconds lie between two questions. Try new words with the
tasks in `practice`. The ones in `tasks` are for one last measurement: words that were fitted to a task prove nothing with it.
"""
import asyncio
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bench.board import Task, all_tasks          # noqa: E402
from bench.run import TEAM_IMAGE, build_team     # noqa: E402
from core import chat, conventions, examiner     # noqa: E402

HERE = ROOT / "bench" / "exam"
MISTAKES, RESULTS = HERE / "mistakes.json", HERE / "results.json"
ANSWERS = Path(os.environ.get("EXAM_ANSWERS") or Path(tempfile.gettempdir()) / "orchestrator_exam")
KEPT = 14                        # mistakes of one task
SWAPS = [(re.compile(old), new) for old, new in (
    (r"<=", "<"), (r">=", ">"), (r"(?<![<=\-])<(?![<=/])", "<="), (r"(?<![>=\-])>(?![>=])", ">="), (r"===", "!=="), (r"!==", "==="),
    (r"(?<![=!<>])==(?!=)", "!="), (r"!=(?!=)", "=="), (r" and ", " or "), (r" or ", " and "), (r"&&", "||"), (r"\|\|", "&&"), (r"\bnot (?!in)", ""),
    (r"\bTrue\b", "False"), (r"\bFalse\b", "True"), (r"\btrue\b", "false"), (r"\bfalse\b", "true"), (r" \+ 1\b", ""), (r" - 1\b", ""),
    (r"(?<=\w) \+ (?=\w)", " - "), (r"(?<=\w) - (?=\w)", " + "), (r"\bmin\(", "max("), (r"\bmax\(", "min("), (r"\bany\(", "all("), (r"\ball\(", "any("),
    (r"Math\.floor", "Math.ceil"), (r"Math\.ceil", "Math.floor"), (r"\.strip\(\)", ""), (r"\.trim\(\)", ""), (r"\.lower\(\)", ""),
    (r"\.toLowerCase\(\)", ""), (r"\bsorted\(", "list("), (r"(?<![\w.])(\d+)(?![\w.])", lambda m: str(int(m[1]) + 1)))]
# Runs inside the container: one folder for each job, and the exit code and the output of each
JOBS = """
import json, os, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
def run(job):
    folder = tempfile.mkdtemp(dir="/tmp")
    try:
        for path, text in job["files"].items():
            if text is not None:
                os.makedirs(os.path.dirname(os.path.join(folder, path)), exist_ok=True)
                open(os.path.join(folder, path), "w", encoding="utf-8", newline="\\n").write(text)
        try:
            done = subprocess.run(["timeout", "-k", "1", "15", *job["command"]], cwd=folder, capture_output=True, text=True, errors="replace", timeout=20,
                                  env=os.environ | {"PYTHONDONTWRITEBYTECODE": "1", "HOME": "/tmp"})
            return job["id"], [done.returncode, (done.stdout + done.stderr)[-6000:]]
        except subprocess.TimeoutExpired:
            return job["id"], [124, "timed out"]
    finally:
        shutil.rmtree(folder, ignore_errors=True)
with ThreadPoolExecutor(8) as pool:
    print(json.dumps(dict(pool.map(run, json.load(sys.stdin)))))
"""


# ---- Running ----

def command(language: str, path: str) -> list[str]:
    if language == "python":
        return ["python", "-m", "pytest", "-q", "--tb=no", "-p", "no:cacheprovider", path]
    return ["node", "--test", "--test-reporter=tap", "--test-timeout=5000", path]


def run(jobs: list[dict]) -> dict[str, tuple[int, str]]:
    found = {}
    for i in range(0, len(jobs), 600):
        done = subprocess.run(["docker", "run", "--rm", "-i", "--init", "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "3g",
                               "--pids-limit", "900", "--entrypoint", "python", TEAM_IMAGE, "-c", JOBS], input=json.dumps(jobs[i:i + 600]).encode(), capture_output=True)
        if done.returncode:
            sys.exit(done.stderr.decode("utf-8", "replace")[-2000:])
        found |= json.loads(done.stdout)
    return found


def counts(output: str) -> tuple[int, int]:
    """How many tests passed and how many failed."""
    total = lambda words: sum(int(a or b) for a, b in re.findall(words, output, re.M))      # noqa: E731
    return total(r"(\d+) passed|^# pass (\d+)"), total(r"(\d+) failed|^# fail (\d+)")


def failing(output: str) -> set[str]:
    return {a or b for a, b in re.findall(r"^FAILED \S+?::(.+?)(?: - .*)?$|^\s*not ok \d+ - (.+)$", output, re.M)}


# ---- Planting mistakes ----

def variants(text: str, language: str):
    """Every version of a file with one small mistake in it: the number of the line, and what it says then."""
    quoted = False
    for number, line in enumerate(text.split("\n")):
        bare = line.strip()
        if language == "python" and bare.count('"""') == 1:
            quoted = not quoted
            continue
        if quoted or not bare or bare.startswith(("#", "//", "*", "/*", '"""', "import ", "from ", "'use strict'")) or "require(" in bare:
            continue
        said = {line}
        for old, new in SWAPS:
            for m in old.finditer(line):
                changed = line[:m.start()] + (new(m) if callable(new) else new) + line[m.end():]
                if changed not in said:
                    said.add(changed)
                    yield number, changed
        if not bare.endswith((":", "{", "(", "[", ",")) and re.search(r"\w", bare) and bare != "pass":
            yield number, line[:len(line) - len(line.lstrip())] + ("pass" if language == "python" else ";")        # a forgotten line


def with_mistake(text: str, mistake: dict) -> str:
    lines = text.split("\n")
    lines[mistake["line"]] = mistake["says"]
    return "\n".join(lines)


def plant() -> None:
    tasks, jobs, about = all_tasks("practice") + all_tasks(), [], {}
    for t in tasks:
        for path, text in t.solution.items():
            for number, says in variants(text, t.language) if text and not path.startswith("tests/") else ():
                about[key := f"{t.name}|{len(about)}"] = mistake = {"path": path, "line": number, "says": says}
                files = t.start | t.solution | {path: with_mistake(text, mistake)} | {f"hidden/{name}": test for name, test in t.hidden.items()}
                jobs.append({"id": key, "command": command(t.language, "hidden" if t.language == "python" else "hidden/*.test.js"), "files": files})
    found, kept = run(jobs), {}
    for t in tasks:
        by_tests: dict[tuple, list] = {}
        for key, (code, output) in found.items():
            good, bad = counts(output)
            if key.startswith(f"{t.name}|") and code not in (0, 124) and good and bad:
                by_tests.setdefault(tuple(sorted(failing(output))), []).append((bad, key))
        # One for each group of hidden tests that notice it, and first those that few tests notice
        kept[t.name] = [about[min(keys)[1]] for _, keys in sorted(by_tests.items(), key=lambda pair: (len(pair[0]), str(pair[0])))][:KEPT]
        print(f"{t.name:14} {len(kept[t.name])} mistakes")
    MISTAKES.write_text(json.dumps(kept, indent=1) + "\n", encoding="utf-8")


# ---- Asking a model ----

def question(t: Task, words: str) -> tuple[list[dict], str]:
    """What examiner.write_checks asks, but with the given words."""
    language = "py" if t.language == "python" else "js"
    path = examiner.PATHS[language]
    project = "\n\n".join(f"=== {p} ===\n{text}" for p, text in t.start.items())
    return [{"role": "system", "content": words.format(path=path, how=examiner.HOW[language])},
            {"role": "user", "content": f"{t.prompt}\n\nThe project before the change:\n{project}\n\nStart the block with ```{t.language} {path}"}], language


async def ask(version: str, folder: str, samples: int = 2) -> None:
    words = examiner.EXAMINER_PROMPT if version == "now" else (HERE / f"{version}.txt").read_text(encoding="utf-8")
    url, model = os.environ["EXAM_URL"], os.environ["EXAM_MODEL"]
    file = ANSWERS / f"{version}_{folder}.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    saved = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    for n in range(samples):
        for t in all_tasks(folder):
            if len(saved.setdefault(t.name, [])) > n:
                continue
            messages, language = question(t, words)
            try:
                answer = await chat.complete("exam", url, os.environ.get("EXAM_KEY", ""), model, messages, 300)
            except chat.Refused as e:
                print(f"{t.name}: {e}. Run the same command again later to go on.")
                continue
            saved[t.name].append(examiner.code_in(answer.text, answer.ended == "stop", language))
            file.write_text(json.dumps(saved, indent=1), encoding="utf-8")
            print(time.strftime("%H:%M"), version, t.name, answer.completion_tokens, "tokens", flush=True)
            await asyncio.sleep(float(os.environ.get("EXAM_PAUSE", "5")))


# ---- Counting ----

def score(name: str) -> dict[str, list[list[int]]]:
    """For each answer: how many mistakes it notices, how many there are, how many checks it has, and how many of those refuse the correct solution."""
    mistakes, jobs, tasks = json.loads(MISTAKES.read_text(encoding="utf-8")), [], {t.name: t for t in all_tasks("practice") + all_tasks()}
    answers = json.loads((ANSWERS / f"{name}.json").read_text(encoding="utf-8"))
    for task, texts in answers.items():
        t, path = tasks[task], examiner.PATHS["py" if tasks[task].language == "python" else "js"]
        for n, code in enumerate(texts):
            with tempfile.TemporaryDirectory() as folder:            # as in core/swarm.py: a program puts the way of loading right
                files = t.start | t.solution | {path: conventions.loaded(folder, path, code, t.start | t.solution)}
            for i, mistake in enumerate([None, *mistakes[task]]):
                changed = {mistake["path"]: with_mistake(t.solution[mistake["path"]], mistake)} if mistake else {}
                jobs.append({"id": f"{task}|{n}|{i}", "command": command(t.language, path), "files": files | changed})
    found, table = run(jobs), {}
    for task, texts in answers.items():
        for n in range(len(texts)):
            code, output = found[f"{task}|{n}|0"]
            (good, bad), wrong = counts(output), failing(output)
            noticed = 0
            for i in range(1, len(mistakes[task]) + 1):
                ended, said = found[f"{task}|{n}|{i}"]
                # A check that also refuses the correct solution notices nothing. And when none of them runs, they say nothing.
                noticed += bool((good or not code) and ended and (failing(said) - wrong or ended == 124 or not any(counts(said))))
            table.setdefault(task, []).append([noticed, len(mistakes[task]), good + bad, bad if good else good + bad or 1])
    return table


def show(results: dict) -> None:
    for name, table in results.items():
        rows = [row for rows in table.values() for row in rows]
        noticed, planted, checks, wrong = map(sum, zip(*rows))
        print(f"{name:18} {len(rows)} answers notice {noticed} of {planted} mistakes ({noticed / planted:.0%}), {wrong} of {checks} checks are wrong ({wrong / checks:.0%})")
    for folder in ("practice", "tasks"):
        if (old := results.get(f"before_{folder}")) and (new := results.get(f"now_{folder}")) and old.keys() == new.keys():
            share = lambda rows: sum(r[0] for r in rows) / sum(r[1] for r in rows)        # noqa: E731
            gains = [share(new[name]) - share(old[name]) for name in old]
            better, worse = sum(g > 0 for g in gains), sum(g < 0 for g in gains)
            print(f"{folder}: now better in {better} tasks and worse in {worse} of {len(gains)}. By pure chance, a gain like this would come out in {luck(gains):.1%} of the cases")


def luck(gains: list[float]) -> float:
    """If the new words changed nothing, each gain could just as well have been a loss. In how many of all such cases is the sum as high as it was?"""
    sums = [sum(signs) for signs in itertools.product(*((g, -g) for g in gains if g))]
    return sum(s >= sum(gains) - 1e-9 for s in sums) / len(sums)


def main(what: str = "", *more: str) -> None:
    if what == "ask":
        asyncio.run(ask(*more[:2], *map(int, more[2:])))
    elif what == "plant":
        build_team()
        plant()
    elif what == "score":
        build_team()
        results = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
        for file in sorted(ANSWERS.glob("*.json")):
            results[file.stem] = score(file.stem)
        RESULTS.write_text(json.dumps(results, separators=(",", ":")).replace('"},', '"},\n') + "\n", encoding="utf-8")
        show(results)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(*sys.argv[1:])

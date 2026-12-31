"""The scoreboard: the same tasks for every coding tool and model, judged by tests that they never see.

    python bench/run.py verify                       check the tasks themselves with the solutions in this repository
    python bench/run.py tool codex                   measure a tool of the runner (docs/RUNNER.md)
    python bench/run.py model groq openai/gpt-oss-120b      measure one model through its API
    python bench/run.py team                         measure the whole team of this repository, with the free keys from .env
    python bench/run.py practice NAME [KEY=value]    try a version of the team on the practice tasks, which are not on the scoreboard
    python bench/run.py judge                        judge the saved answers again, without asking anybody
    python bench/run.py show                         print the scoreboard

A measurement that stops, for example at a limit, goes on where it stopped when the same command runs again.
Needs Docker, like the runner. Results are in bench/results, one file for each participant. See docs/SCOREBOARD.md.
"""
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from bench.board import LABELS, RESULTS, Task, all_tasks, overview  # noqa: E402
from core.edits import WORKER_PROMPT, apply_changes, parse_changes  # noqa: E402

_spec = importlib.util.spec_from_file_location("orchestrator_runner", HERE.parent / "runner" / "run.py")
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)

TEAM_IMAGE = "orchestrator-bench-team"
TEAM_SECONDS = 50 * 60     # a little more than the team gives itself for one task
TEAM_KEYS = ("GROQ_API_KEY", "FALLBACK_PM_KEY", "GEMINI_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "SAMBANOVA_API_KEY", "LLM_PROVIDERS")
ANSWERS = HERE / "answers"            # stays on this computer, so that a changed test does not need new answers
JUDGE = runner.Tool(name="judge", command="true", model="none")     # the container of the runner without any tool in it
JUDGE_SECONDS = 90
PAUSE_SECONDS = 60         # a computer that is only busy does not stand still for this long
GROQ_TOKENS = 8000        # the free plan counts prompt and answer together, per minute
NO_CONNECTION = re.compile(r"cannot reach the network|network ?unreachable|could not load the available models|fetch failed|connection (error|refused|reset|lost)|"
                           r"service unavailable|bad gateway|ENOTFOUND|ECONNRE|ETIMEDOUT|EAI_AGAIN|could not resolve host|stream disconnected", re.I)
API = {
    "groq": ("https://api.groq.com/openai/v1", ("GROQ_API_KEY", "FALLBACK_PM_KEY")),
    "mistral": ("https://api.mistral.ai/v1", ("MISTRAL_API_KEY",)),
    "openrouter": ("https://openrouter.ai/api/v1", ("OPENROUTER_API_KEY",)),
}


class NotMeasured(Exception):
    """A limit, a sign-in or the network. It says nothing about how good somebody is, so it is not a result."""


# ---- Judging ----

def judge(task: Task, changes: dict) -> tuple[bool, str]:
    """Do the hidden tests pass? The project's own tests are put back first, so changing them does not help."""
    own_tests = {name: text for name, text in task.start.items() if name.startswith("tests/")}
    files = task.start | changes | own_tests | {f"hidden/{name}": text for name, text in task.hidden.items()}
    name = f"orchestrator-judge-{uuid.uuid4().hex[:12]}"
    command = "node --test --test-timeout=20000 hidden/*.test.js" if task.language == "javascript" else \
        f"python3 -m pytest -q --tb=short -p no:cacheprovider hidden {' '.join(own_tests)}"      # not the tests that the participant wrote
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for path, text in files.items():
            if text is not None:
                z.writestr(path, text)
    folder = Path(tempfile.mkdtemp(prefix="orchestrator_judge_"))
    try:
        runner.unpack(buffer.getvalue(), folder)
        done = runner.docker("run", "--rm", "--init", "--name", name, "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                             "--pids-limit", "256", "--memory", "1g", "--cpus", "2", "-e", "PYTHONDONTWRITEBYTECODE=1", "-v", f"{folder}:/work:ro",
                             runner.image(JUDGE), "sh", "-c", command, capture_output=True, timeout=JUDGE_SECONDS)
        if done.returncode >= 125:
            raise NotMeasured(f"The container for the tests did not start: {done.stderr[-300:]}")
        return done.returncode == 0, done.stdout + done.stderr[-3000:]
    except subprocess.TimeoutExpired:
        runner.docker("kill", name, capture_output=True)
        return False, "The tests did not end in time."
    finally:
        runner._remove(folder)


def reason(output: str) -> str:
    """One line for the page: which hidden tests failed."""
    names = re.findall(r"^FAILED \S+?::(.+?)(?: - .*)?$|^not ok \d+ - (.+)$", output, re.M)
    names = list(dict.fromkeys(a or b for a, b in names if not b.strip().endswith(".js")))
    return f"Failed: {', '.join(names[:4])}{f' and {len(names) - 4} more' if len(names) > 4 else ''}"[:300] if names else "The tests could not run with this answer."


# ---- Participants. Each returns the changed files, or says why there are none ----

def with_tool(tool, task: Task) -> dict:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for path, text in task.start.items():
            z.writestr(path, text)
    result = runner.work_on(tool, task.prompt, buffer.getvalue())
    if result.get("problem") in ("quota", "login"):
        raise NotMeasured(f"{result['problem']}: {result['summary'][-400:]}")
    if result.get("problem") and NO_CONNECTION.search(result["summary"][-600:]):      # its last words, not a task that is about networks
        raise NotMeasured(f"no connection: {result['summary'][-400:]}")
    if named := re.search(r"^model: (\S+)", result.get("summary", ""), re.M):
        result["uses"] = named.group(1)       # Codex says which model it chose
    return result


def settings_of(name: str) -> str:
    """From the environment or .env. Only the wanted variable is looked at."""
    if os.environ.get(name):
        return os.environ[name]
    file = HERE.parent / ".env"
    found = re.search(rf"^{name}=(.*)$", file.read_text(encoding="utf-8"), re.M) if file.exists() else None
    return found.group(1).strip().strip("'\"") if found else ""


def read_reply(task: Task, reply: str, seconds: float, finished: bool = False) -> dict:
    """The files that a model wants to change. Its answer is read in the same way as the answers of the orchestrator's developers."""
    folder = Path(tempfile.mkdtemp(prefix="orchestrator_answer_"))
    try:
        for path, text in task.start.items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(text, encoding="utf-8", newline="\n")
        files = apply_changes(str(folder), parse_changes(reply, finished), set(task.start), dict(task.start))
        return {"files": files, "seconds": seconds, "reply": reply, "finished": finished}
    except ValueError as e:
        return {"problem": "unusable", "summary": f"{e}", "seconds": seconds, "reply": reply, "finished": finished}
    finally:
        runner._remove(folder)


def with_model(provider: str, model: str, task: Task) -> dict:
    """One request with the same instructions that the developers of the orchestrator get, and no second try."""
    address, names = API[provider]
    key = next((k for k in map(settings_of, names) if k), "")
    if not key:
        raise NotMeasured(f"There is no key for {provider}. Set {names[0]}.")
    files = "\n\n".join(f"=== {path} ===\n{text}" for path, text in task.start.items())
    body = {"model": model, "messages": [{"role": "system", "content": WORKER_PROMPT}, {"role": "user", "content": f"{task.prompt}\n\nFiles:\n{files}"}]}
    if provider == "groq":
        # The same room for an answer as in core/pm_llm.py. Groq's own default is smaller and cuts long answers off.
        body["max_tokens"] = GROQ_TOKENS - sum(len(m["content"]) for m in body["messages"]) * 2 // 7 - 300
    for _ in range(12):
        request = urllib.request.Request(f"{address}/chat/completions", json.dumps(body).encode(), {
            "Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "orchestrator-bench"})
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                choice = json.loads(response.read())["choices"][0]
            break
        except urllib.error.HTTPError as e:
            text = e.read()[:400].decode(errors="replace")
            if "tool_use_failed" in text:      # the model tried to call a tool that does not exist, instead of answering
                return {"problem": "unusable", "summary": "It called a tool that does not exist.", "seconds": time.monotonic() - started}
            wait = float(e.headers.get("retry-after") or 30)
            if e.code not in (429, 500, 502, 503) or wait > 120 or "too large" in text:      # waiting does not make a request smaller
                raise NotMeasured(f"{provider} answered with {e.code}: {text}")
            time.sleep(wait + 1)       # a limit per minute. The wait does not count as working time
        except OSError as e:
            raise NotMeasured(f"{provider} cannot be reached: {e}")
    else:
        raise NotMeasured(f"{provider} is busy: {text}")
    return read_reply(task, choice["message"].get("content") or "", time.monotonic() - started, choice.get("finish_reason") == "stop")


def build_team() -> str:
    """An image with the team as it is on this disk, without .env and everything else that git ignores. Returns its version."""
    def git(*args) -> bytes:
        return subprocess.run(["git", *args], cwd=HERE.parent, check=True, capture_output=True).stdout

    buffer = io.BytesIO()
    # Docker looks at the first 1024 bytes only. Python's own format begins with extra headers, and then Docker sees no archive.
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for name in sorted(set(git("ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0"))):
            # The hidden tests and the solutions stay outside, too.
            if name and Path(name).name != ".env" and not name.startswith(("bench/tasks/", "bench/practice/")) and (HERE.parent / name).is_file():
                tar.add(HERE.parent / name, name)
    runner.say("Building the image for the team ...")
    done = subprocess.run(["docker", "build", "--quiet", "-t", TEAM_IMAGE, "-f", "bench/Dockerfile", "-"], input=buffer.getvalue(), capture_output=True)
    if done.returncode:
        sys.exit(f"The image for the team could not be built:\n{done.stderr.decode(errors='replace')[-2000:]}")
    return git("describe", "--always", "--dirty", "--exclude", "*").decode().strip()


def with_team(task: Task, settings: dict | None = None) -> dict:
    """Plan, code, tests, review and merge in one container, which is thrown away afterwards. So no task learns from another one."""
    job = {"task": {k: getattr(task, k) for k in ("name", "title", "level", "text", "start")}, "keys": {name: value for name in TEAM_KEYS if (value := settings_of(name))} | (settings or {})}
    name = f"orchestrator-team-{uuid.uuid4().hex[:12]}"
    try:
        done = subprocess.run(["docker", "run", "--rm", "-i", "--init", "--name", name, "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                               "--pids-limit", "512", "--memory", "3g", TEAM_IMAGE], input=json.dumps(job) + "\n", capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=TEAM_SECONDS)
    except subprocess.TimeoutExpired:
        runner.docker("kill", name, capture_output=True)
        return {"problem": "timeout", "summary": "", "seconds": TEAM_SECONDS}
    try:
        answer = json.loads(done.stdout.strip().rpartition("\n")[2])
    except ValueError:
        raise NotMeasured(f"The container of the team stopped: {(done.stdout + done.stderr)[-600:]}")
    if answer.get("problem") == "quota":
        steps = "".join(f"\n- {message}" for message, _ in answer.get("story", [])[-4:])
        raise NotMeasured(f"No free model could go on. {answer['summary']}{steps}")
    return answer


# ---- Measuring ----

class Awake:
    """Notices when the computer slept during a task. Its time is wrong then, and a tool that ran out of time did not fail."""

    def __init__(self, tick: float = 5):
        self.tick, self.pause, self.done = tick, 0.0, threading.Event()
        self.last = time.time()
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def look(self) -> None:
        now = time.time()        # the clock on the wall: on Linux the other one stands still during sleep
        self.pause, self.last = max(self.pause, now - self.last), now

    def watch(self) -> None:
        while not self.done.wait(self.tick):
            self.look()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_) -> None:
        self.done.set()
        self.thread.join()
        self.look()


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def note(task: Task, answer: dict) -> dict:
    if "files" in answer:
        solved, output = judge(task, answer["files"])
        why = "" if solved else reason(output)
    else:
        solved, why = False, {"timeout": "Took too long.", "unusable": f"Unusable answer: {answer['summary'][:200]}"}.get(answer["problem"], "Ended without a change.")
        if answer["problem"] == "gave up":
            why = "The team stopped and asked for a person."
    merged = {"merged": answer["merged"]} if "merged" in answer else {}       # what the team did not merge, a person would still see
    return {"solved": solved, "seconds": round(answer["seconds"], 1), "why": why} | merged


def measure(name: str, facts: dict, ask, practice: bool = False) -> None:
    if not runner.is_built(JUDGE):
        runner.build(JUDGE)
    path, answers = (HERE / "practice" / "results" if practice else RESULTS) / f"{name}.json", ANSWERS / ("practice" if practice else "") / f"{name}.json"
    record, saved = load(path) or facts | {"results": {}}, load(answers)
    for task in all_tasks("practice" if practice else "tasks"):
        if task.name in record["results"]:
            continue
        started = time.monotonic()
        try:
            with Awake() as awake:
                answer = ask(task)
            answer.setdefault("seconds", time.monotonic() - started)
            if awake.pause > PAUSE_SECONDS:
                raise NotMeasured(f"The computer slept for {awake.pause / 60:.0f} minutes during this task.")
            result = note(task, answer)
        except NotMeasured as e:
            sys.exit(f"{name}: stopped before {task.name}. {e}\nRun the same command again to go on.")
        record["results"][task.name] = result
        record["model"] = record["model"] or answer.get("uses", "")
        saved[task.name] = answer
        save(answers, saved)
        save(path, record | {"measured": time.strftime("%Y-%m-%d")})
        runner.say(f"{name}: {task.name} {'solved' if result['solved'] else 'NOT solved'} in {result['seconds']} s. {result['why']}")


def verify() -> bool:
    """A task is fair only when its tests fail at the start and pass with a solution. That counts for the practice tasks, too."""
    if not runner.is_built(JUDGE):
        runner.build(JUDGE)

    def check(task):
        before, after = judge(task, {}), judge(task, task.solution)
        return task, not before[0] and after[0], "The tests pass without any change." if before[0] else after[1]

    fine = True
    with ThreadPoolExecutor(3) as pool:
        for task, ok, output in pool.map(check, all_tasks() + all_tasks("practice")):
            fine = fine and ok
            print(f"{'ok ' if ok else 'BAD'} {task.name}" + ("" if ok else f"\n{output}"), flush=True)
    return fine


def judge_again() -> None:
    """With the tests, and the way to read a model's answer, as they are now."""
    tasks = {task.name: task for task in all_tasks()}

    def look(name: str, answer: dict, kind: str) -> dict:
        # The first measurements kept the reply of a usable answer as its summary.
        if kind == "model" and (reply := answer.get("reply") or "files" in answer and answer["summary"]):
            answer = read_reply(tasks[name], reply, answer["seconds"], answer.get("finished", False))
        return note(tasks[name], answer)

    for path in sorted(ANSWERS.glob("*.json")):
        record, answers = load(RESULTS / path.name), load(path)
        with ThreadPoolExecutor(3) as pool:
            again = pool.map(lambda name: look(name, answers[name], record["kind"]), answers)
            for name, new in zip(answers, again):
                if new != record["results"].get(name):
                    print(f"{path.stem}: {name} is now {'solved' if new['solved'] else 'not solved'}. {new['why']}")
                record["results"][name] = new
        save(RESULTS / path.name, record)


def show() -> None:
    board = overview()
    for row in board["rows"]:
        levels = []
        for level in ("easy", "medium", "hard"):
            mine = [row["results"][t["name"]]["solved"] for t in board["tasks"] if t["level"] == level and t["name"] in row["results"]]
            levels.append(f"{level} {sum(mine)}/{len(mine)}")
        print(f"{row['label']:28} {row['solved']:2} of {len(row['results']):2}   {', '.join(levels)}   usually {row['seconds']:.0f} s")


def main(args: list[str]) -> None:
    command, rest = args[0] if args else "", args[1:]
    if command == "verify" and not rest:
        sys.exit(0 if verify() else 1)
    elif command == "tool" and len(rest) == 1:
        tool = runner.one_of(runner.chosen_tools(), rest[0])
        if not runner.is_built(tool):
            runner.build(tool)
        measure(tool.name, {"label": LABELS.get(tool.name, tool.name), "kind": "tool", "model": tool.model if tool.chosen or tool.name == "opencode" else "", "version": tool.package.rpartition("@")[2] if "@" in tool.package else ""},
                lambda task: with_tool(tool, task))
    elif command == "model" and len(rest) == 2 and rest[0] in API:
        provider, model = rest
        measure(re.sub(r"[^a-z0-9.-]+", "-", f"{provider}-{model}".lower()), {"label": model, "kind": "model", "model": f"{provider}/{model}", "version": ""},
                lambda task: with_model(provider, model, task))
    elif command == "team" and not rest:
        measure("team", {"label": "The whole team", "kind": "team", "model": "", "version": build_team()}, with_team)
    elif command == "practice" and rest and re.fullmatch(r"[a-z0-9-]+", rest[0]) and all("=" in r for r in rest[1:]):
        settings = dict(r.split("=", 1) for r in rest[1:])
        measure(rest[0], {"label": rest[0], "kind": "team", "model": "", "version": build_team(), "settings": settings}, lambda task: with_team(task, settings), practice=True)
    elif command == "judge" and not rest:
        judge_again()
    elif command == "show" and not rest:
        show()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        print("\nStopped.")

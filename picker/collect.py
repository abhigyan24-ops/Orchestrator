"""Collects the examples that the picker learns from: which model solves which small programming task?

    python picker/collect.py ask ollama qwen2.5-coder:7b            ask one model all tasks
    python picker/collect.py ask groq openai/gpt-oss-20b --tasks 150    or only the first 150 of the shuffled list
    python picker/collect.py judge                                  run the tests of every answer that has no result yet
    python picker/collect.py show                                   how many tasks each model solved

The tasks are HumanEval (OpenAI, MIT licence) and the checked part of MBPP (Google Research). They are downloaded on first
use and stay on this computer. The repository only keeps who solved which task.
An answer is never run here, only in the container that also judges the scoreboard: no internet, no rights.
Like the scoreboard, asking goes on where it stopped.
"""
import argparse
import gzip
import json
import random
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from bench import run as bench  # noqa: E402

SETS, ANSWERS, DATA = HERE / "sets", HERE / "answers", HERE / "data.json"
SOURCES = {
    "HumanEval.jsonl.gz": "https://github.com/openai/human-eval/raw/master/data/HumanEval.jsonl.gz",
    "sanitized-mbpp.json": "https://raw.githubusercontent.com/google-research/google-research/master/mbpp/sanitized-mbpp.json",
}
ASK = ("You are a Python programmer. Answer with the complete code in one ```python block, with the imports it needs. "
       "No explanation, no tests.")
ANSWER_TOKENS = 1500


def tasks() -> dict[str, dict]:
    """id -> the text a model sees, and the tests it does not see. Always in the same shuffled order."""
    SETS.mkdir(exist_ok=True)
    for name, url in SOURCES.items():
        if not (SETS / name).exists():
            with urllib.request.urlopen(url, timeout=60) as response:
                (SETS / name).write_bytes(response.read())
    found = {}
    for line in gzip.decompress((SETS / "HumanEval.jsonl.gz").read_bytes()).decode("utf-8").splitlines():
        t = json.loads(line)
        found[t["task_id"]] = {
            "text": f"Complete this function:\n\n{t['prompt']}", "start": t["prompt"], "solution": t["prompt"] + t["canonical_solution"],
            "test": f"{t['test']}\ncheck({t['entry_point']})\n"}
    for t in json.loads((SETS / "sanitized-mbpp.json").read_text(encoding="utf-8")):
        # The first test is shown, because the text alone does not say what the function is called.
        found[f"MBPP/{t['task_id']}"] = {
            "text": f"{t['prompt']}\n\nFor example, this has to hold:\n{t['test_list'][0]}", "start": "", "solution": t["code"],
            "test": "\n".join([*t["test_imports"], *t["test_list"]]) + "\n"}
    names = sorted(found)
    random.Random(7).shuffle(names)
    return {name: found[name] for name in names}


# ---- Asking ----

def _post(url: str, body: dict, headers: dict) -> dict:
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", "User-Agent": "orchestrator-bench"} | headers)
    with urllib.request.urlopen(request, timeout=300) as response:
        return json.loads(response.read())


def ask_ollama(model: str, text: str) -> str:
    answer = _post("http://127.0.0.1:11434/api/chat", {
        "model": model, "stream": False, "think": False, "options": {"temperature": 0, "num_ctx": 4096, "num_predict": ANSWER_TOKENS},
        "messages": [{"role": "system", "content": ASK}, {"role": "user", "content": text}]}, {})
    return answer["message"]["content"]


def ask_api(provider: str, model: str, text: str) -> str:
    address, names = bench.API[provider]
    key = next((k for k in map(bench.settings_of, names) if k), "")
    if not key:
        raise bench.NotMeasured(f"There is no key for {provider}. Set {names[0]}.")
    body = {"model": model, "max_tokens": ANSWER_TOKENS * 2, "messages": [{"role": "system", "content": ASK}, {"role": "user", "content": text}]}
    for _ in range(12):
        try:
            return _post(f"{address}/chat/completions", body, {"Authorization": f"Bearer {key}"})["choices"][0]["message"].get("content") or ""
        except urllib.error.HTTPError as e:
            said, wait = e.read()[:300].decode(errors="replace"), float(e.headers.get("retry-after") or 20)
            if "tool_use_failed" in said:
                return ""
            if e.code not in (429, 500, 502, 503) or wait > 120:
                raise bench.NotMeasured(f"{provider} answered with {e.code}: {said}")
            time.sleep(wait + 1)
    raise bench.NotMeasured(f"{provider} is busy.")


def ask(provider: str, model: str, limit: int, at_once: int) -> None:
    file = ANSWERS / (re.sub(r"[^a-z0-9.-]+", "-", f"{provider}-{model}".lower()) + ".json")
    saved = bench.load(file) or {"model": f"{provider}/{model}", "answers": {}}
    open_ = [(name, t) for name, t in list(tasks().items())[:limit] if name not in saved["answers"]]
    started, problem = time.monotonic(), None

    def one(item):
        nonlocal problem
        if problem:
            return
        try:
            saved["answers"][item[0]] = ask_ollama(model, item[1]["text"]) if provider == "ollama" else ask_api(provider, model, item[1]["text"])
        except (bench.NotMeasured, OSError, KeyError) as e:
            problem = e        # a limit or a lost connection. It says nothing about the model
    try:
        with ThreadPoolExecutor(at_once) as pool:
            for n, _ in enumerate(pool.map(one, open_), 1):
                if n % 20 == 0:
                    bench.save(file, saved)
                    print(f"{model}: {len(saved['answers'])} answers, {time.monotonic() - started:.0f} s", flush=True)
    finally:
        bench.save(file, saved)
    print(f"{model}: {len(saved['answers'])} answers.")
    if problem:
        sys.exit(f"Stopped: {problem}\nRun the same command again to go on.")


# ---- Judging ----

# Runs inside the container. Each answer gets a process of its own, which is stopped after a while.
JUDGE = '''
import json, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
def solved(item):
    try:
        done = subprocess.run([sys.executable, "-c", item[1]], capture_output=True, timeout=12, cwd="/tmp")
        return item[0], done.returncode == 0 and b"all tests passed 7319" in done.stdout
    except subprocess.TimeoutExpired:
        return item[0], False
with ThreadPoolExecutor(4) as pool:
    print("RESULT" + json.dumps(dict(pool.map(solved, json.load(open("/work/programs.json")).items()))))
'''


def program(task: dict, answer: str) -> str:
    blocks = re.findall(r"```(?:python|py)?[^\n]*\n(.*?)(?:```|\Z)", answer, re.S)
    code = max(blocks, key=len) if blocks else answer
    # The start of a HumanEval task holds imports and helpers. An answer that leaves them out is still right.
    return f"{task['start']}\n    pass\n\n{code}\n\n{task['test']}\nprint('all tests passed 7319')" if task["start"] else f"{code}\n\n{task['test']}\nprint('all tests passed 7319')"


def judge(programs: dict[str, str]) -> dict[str, bool]:
    if not bench.runner.is_built(bench.JUDGE):
        bench.runner.build(bench.JUDGE)
    folder = Path(tempfile.mkdtemp(prefix="orchestrator_picker_"))
    try:
        (folder / "programs.json").write_text(json.dumps(programs), encoding="utf-8")
        (folder / "judge.py").write_text(JUDGE, encoding="utf-8")
        done = bench.runner.docker(
            "run", "--rm", "--init", "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "256", "--memory", "2g",
            "--cpus", "4", "-e", "PYTHONDONTWRITEBYTECODE=1", "-v", f"{folder}:/work:ro", bench.runner.image(bench.JUDGE), "python3", "/work/judge.py",
            capture_output=True, timeout=1800)
        found = re.search(r"^RESULT(.*)$", done.stdout, re.M)
        if not found:
            sys.exit(f"The container did not finish: {done.stderr[-500:]}")
        return json.loads(found.group(1))
    finally:
        bench.runner._remove(folder)


def judge_all() -> None:
    known, data = tasks(), bench.load(DATA) or {"unfair": [], "solved": {}}
    if not data["solved"]:
        # A task whose own solution fails its tests would teach nonsense.
        data["unfair"] = sorted(name for name, ok in judge({n: program(t, f"```python\n{t['solution']}\n```") for n, t in known.items()}).items() if not ok)
        print(f"{len(data['unfair'])} tasks left out, because their own solution fails: {', '.join(data['unfair'])}")
    for file in sorted(ANSWERS.glob("*.json")):
        record = bench.load(file)
        mine = data["solved"].setdefault(record["model"], {})
        new = {n: program(known[n], a) for n, a in record["answers"].items() if n not in mine and n not in data["unfair"]}
        if new:
            mine |= {n: int(ok) for n, ok in judge(new).items()}
            data["solved"][record["model"]] = dict(sorted(mine.items()))
            bench.save(DATA, data)
    show()


def show() -> None:
    for model, mine in sorted(bench.load(DATA)["solved"].items(), key=lambda x: -sum(x[1].values()) / max(1, len(x[1]))):
        print(f"{model:40} {sum(mine.values()):4} of {len(mine):4}  {sum(mine.values()) / max(1, len(mine)):.0%}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    asking = commands.add_parser("ask")
    asking.add_argument("provider", choices=["ollama", *bench.API])
    asking.add_argument("model")
    asking.add_argument("--tasks", type=int, default=10_000)
    asking.add_argument("--at-once", type=int, default=1)
    commands.add_parser("judge")
    commands.add_parser("show")
    given = parser.parse_args()
    if given.command == "ask":
        ask(given.provider, given.model, given.tasks, given.at_once)
    else:
        {"judge": judge_all, "show": show}[given.command]()

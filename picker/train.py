"""Trains the picker on picker/data.json and says honestly whether it is worth using.

    python picker/train.py            practice: compare ideas on three quarters of the tasks
    python picker/train.py --final    the exam: the last quarter, which no practice run ever looks at. Writes report.json

Needs numpy and scikit-learn on this computer. The server needs neither.

The question: does reading a task tell us more about who will solve it than the pass rate of each model does?
All answers to one task are always on the same side of a split, otherwise the picker could simply remember easy tasks.
"""
import hashlib
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss, roc_auc_score

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from bench.board import RESULTS, all_tasks  # noqa: E402
from picker.collect import tasks  # noqa: E402

FOLDS, WORDS, DRAWS, STRICTNESS = 5, 200, 1000, 0.03
SMALL, STRONG = "groq/openai/gpt-oss-20b", "groq/openai/gpt-oss-120b"
CONDITIONS = re.compile(r"\b(if|unless|except|only|without|must|never|otherwise|when|not|ignore|empty|at least|at most|exactly)\b", re.I)


def words_of(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", text.lower()))


def features(text: str) -> list[float]:
    """What can be seen in a task before anybody starts on it."""
    words = re.findall(r"[a-z]{3,}", text.lower())
    return [
        math.log(len(text) + 1), math.log(len(CONDITIONS.findall(text)) + 1), math.log(len(re.findall(r"\d+", text)) + 1),
        sum(len(w) > 7 for w in words) / (len(words) or 1), math.log(len(set(words)) + 1),
        math.log(text.count("\n") + 1), math.log(len(re.findall(r"[\[({]", text)) + 1)]


def pass_rates(rows) -> dict[str, float]:
    """What the router knows today: how often each model succeeded. Two imagined tries keep small numbers careful."""
    found = defaultdict(list)
    for r in rows:
        found[r["model"]].append(r["solved"])
    return {m: (sum(v) + 1) / (len(v) + 2) for m, v in found.items()}


class Picker:
    """Logistic regression over the pass rate of the model and the text of the task."""

    def fit(self, rows):
        self.rates = pass_rates(rows)
        texts = {r["task"]: r["text"] for r in rows}
        seen = np.array([features(t) for t in texts.values()])
        self.middle, self.spread = seen.mean(0), seen.std(0) + 1e-9
        count = defaultdict(int)
        for text in texts.values():
            for word in words_of(text):
                count[word] += 1
        self.words = sorted((w for w, n in count.items() if 3 <= n <= 0.6 * len(texts)), key=lambda w: (-count[w], w))[:WORDS]
        self.model = LogisticRegression(C=STRICTNESS, max_iter=3000).fit(self.table(rows), [r["solved"] for r in rows])
        return self

    def table(self, rows):
        out = []
        for r in rows:
            rate, words = self.rates.get(r["model"], 0.5), words_of(r["text"])
            f = np.clip((np.array(features(r["text"])) - self.middle) / self.spread, -3, 3)
            # The pass rate gets a large scale, so that the strictness only holds back what is read from the text.
            out.append([10 * math.log(rate / (1 - rate)), *f, *(float(w in words) for w in self.words)])
        return np.array(out)

    def predict(self, rows):
        return self.model.predict_proba(self.table(rows))[:, 1]


def rows() -> list[dict]:
    known, solved = tasks(), json.loads((HERE / "data.json").read_text(encoding="utf-8"))["solved"]
    return [{"task": t, "text": known[t]["text"], "model": m, "solved": ok} for m, mine in solved.items() for t, ok in mine.items()]


def is_exam(task: str) -> bool:
    return int(hashlib.sha256(task.encode()).hexdigest(), 16) % 4 == 0


def inside(data, guess, group) -> float:
    """How well are the tasks of ONE model put in order? 0.5 is guessing: knowing only the model cannot help here."""
    found = defaultdict(list)
    for i, r in enumerate(data):
        found[r["model"], group[i]].append(i)
    total = weight = 0.0
    for at in found.values():
        y = [data[i]["solved"] for i in at]
        rare = min(sum(y), len(y) - sum(y))
        if rare:
            total, weight = total + rare * roc_auc_score(y, guess[at]), weight + rare
    return total / weight


def ceiling(data) -> float:
    """The same number, if the results of the other models on the task were known. Shows how much there is to find."""
    by_task = defaultdict(list)
    for r in data:
        by_task[r["task"]].append(r)
    keep = [r for r in data if len(by_task[r["task"]]) > 1]
    guess = np.array([np.mean([o["solved"] for o in by_task[r["task"]] if o is not r]) for r in keep])
    return inside(keep, guess, [0] * len(keep))


def report(data, picker, plain, group) -> dict:
    y = np.array([r["solved"] for r in data])

    def loss(p):
        return -(y * np.log(p) + (1 - y) * np.log(1 - p))
    gain, by_task = loss(plain) - loss(picker), defaultdict(list)
    for i, r in enumerate(data):
        by_task[r["task"]].append(i)
    sums = np.array([[gain[at].sum(), len(at)] for at in by_task.values()])
    draw = np.random.default_rng(5)
    leads = [(lambda b: b[:, 0].sum() / b[:, 1].sum())(sums[draw.integers(0, len(sums), len(sums))]) for _ in range(DRAWS)]
    return {
        "answers": len(data), "tasks": len(by_task), "models": len({r["model"] for r in data}),
        "error": {"pass rate": log_loss(y, plain), "picker": log_loss(y, picker)},
        # Is the lead more than luck? The tasks are drawn again and again to see how much it moves.
        "lead": {"middle": float(gain.mean()), "low": float(np.percentile(leads, 2.5)), "high": float(np.percentile(leads, 97.5))},
        "order": {"guessing": 0.5, "picker": inside(data, picker, group), "ceiling": ceiling(data)},
        "routing": routing(data, picker)}


def routing(data, guess) -> list[dict]:
    """Give the tasks that look easy to the small model. How many are solved, compared with picking them blindly?"""
    small = {r["task"]: (guess[i], r["solved"]) for i, r in enumerate(data) if r["model"] == SMALL}
    strong = {r["task"]: r["solved"] for r in data if r["model"] == STRONG}
    both = sorted(small.keys() & strong.keys(), key=lambda t: -small[t][0])
    if len(both) < 20:
        return []
    s, g, found = np.array([small[t][1] for t in both]), np.array([strong[t] for t in both]), []
    for share in (0.25, 0.5, 0.75):
        n = round(share * len(both))
        found.append({"to_small": share, "tasks": len(both), "picker": float((s[:n].sum() + g[n:].sum()) / len(both)),
                      "blind": float((n * s.mean() + (len(both) - n) * g.mean()) / len(both))})
    return found


def practice(data) -> dict:
    fold = {t: i % FOLDS for i, t in enumerate(np.random.default_rng(3).permutation(sorted({r["task"] for r in data})))}
    group, p, plain = np.array([fold[r["task"]] for r in data]), np.zeros(len(data)), np.zeros(len(data))
    for k in range(FOLDS):
        test, picker = np.where(group == k)[0], Picker().fit([r for r, g in zip(data, group) if g != k])
        p[test] = picker.predict([data[i] for i in test])
        plain[test] = [picker.rates[data[i]["model"]] for i in test]
    return report(data, p, plain, group)


def on_scoreboard(picker) -> dict:
    """The tasks of the scoreboard are whole projects, not single functions. None of them was used for training."""
    known = {t.name: t.prompt for t in all_tasks()}
    records = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(RESULTS.glob("*.json"))]
    data = [{"task": n, "text": known[n], "model": r["model"], "solved": int(x["solved"])}
            for r in records if r["kind"] == "model" for n, x in r["results"].items()]
    return {"results": len(data), "order": inside(data, picker.predict(data), [0] * len(data))}


def exam(data) -> dict:
    learn, test = [r for r in data if not is_exam(r["task"])], [r for r in data if is_exam(r["task"])]
    picker = Picker().fit(learn)
    plain = np.array([picker.rates[r["model"]] for r in test])
    found = report(test, picker.predict(test), plain, [0] * len(test)) | {"trained_on": len(learn), "scoreboard": on_scoreboard(picker)}
    # Fixed before the exam was opened: the lead must be more than luck, and it must also show on the real kind of task.
    found["used"] = found["lead"]["low"] > 0 and found["scoreboard"]["order"] > 0.6
    return found


def main() -> None:
    data = rows()
    final = "--final" in sys.argv
    found = exam(data) if final else practice([r for r in data if not is_exam(r["task"])])
    text = re.sub(r"-?\d+\.\d{5,}", lambda m: f"{float(m.group()):.4f}", json.dumps(found, indent=1))
    print(text)
    if final:
        (HERE / "report.json").write_text(text + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()

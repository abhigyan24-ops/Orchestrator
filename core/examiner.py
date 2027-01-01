"""The examiner: checks that are written from the task alone, by somebody who has not seen the change.

The writer's own tests share the writer's mistakes, and a reviewer who reads wrong code tends to believe it. So a model gets
the task and the project as it was before, and writes a few small checks. The change has to pass them.

Such a check can be wrong itself, and mostly because of its expected value. So a failed check counts only when a third model,
which does not see the code either, finds the sentence of the task that demands it. That the sentence is really there is
checked here and not believed.
"""
import ast
import re
from typing import Optional

from core.edits import parse_changes
from core.pm_llm import NoModelAvailable, call_llm, parse_json_reply
from core.qa_runner import inspect_test_content

# Measured with bench/exam.py on tasks that were not used to write it: checks made with these words notice 85 percent of planted mistakes,
# and with the ones before 75 percent. See docs/RESEARCH.md.
EXAMINER_PROMPT = """You are the examiner. A colleague is doing the task below. You do not see their work, so that their mistakes do not become yours.
Write checks that show whether the result does what the task says.

- Begin the file with a comment that lists every rule of the task, in a few words each. One sentence can hold several: every example, limit, exception, error, default and "stays as it is" is a rule of its own.
- Then write one small test for each rule, at most 15, with the rule as a comment above it. When there are more, leave out those that nobody would get wrong.
- Prefer the edges: exactly at a limit, one more, one less, empty, a value twice, another order, an input that must stay as it is.
- When a rule is about a list of cases, such as units, signs or wrong inputs, go through all of them in a loop.
- When the task sets a limit for time or size, measure it in the test.
- Take the smallest example that shows the rule, and work out the expected value step by step from the words of the task. When the task leaves something open, do not test it.
- Every test stands alone, with a name of its own, and checks one rule.
- Use only files and names that the task or the project shows, and load them the way the project does.
- Only one code block, with the complete file {path}. {how}"""

HOW = {
    "py": "Use pytest. Functions are called test_...",
    "js": "Use `node:test` and `node:assert`, with test('name', () => ...). Paths like '../lib/x.js' start in the folder tests.",
}
PATHS = {"py": "tests/test_examiner.py", "js": "tests/examiner.test.js"}

ARBITER_PROMPT = """A colleague did the task below. Another one wrote checks from the task without seeing the result, and some of them fail.
You do not see the result either. Decide for each failed check whether the check is right. Often the check is wrong: its expected value is
miscalculated, or it demands something that the task does not say.

For each failed check, first find the exact words of the task that decide it. Then work out from these words, step by step, what has to
come out for the values in the check. Only then compare that with what the check expects.

Answer with JSON only: {"checks": [{"name": "name of the check", "words": "the exact words, copied from the task", "worked_out": "short steps and the result",
"right": true or false}]}"""


def language_of(paths) -> str:
    """The language that the checks have to be written in. Nothing when the change has no code that can be checked this way."""
    ends = [p.lower().rpartition(".")[2] for p in paths]
    return "py" if "py" in ends else "js" if {"js", "cjs", "mjs"} & set(ends) else ""


async def write_checks(task_text: str, project: str, language: str, writer_family: str) -> Optional[tuple[str, str]]:
    """The file with the checks, and who wrote it. None when nobody can, because a change is judged without them as well."""
    path = PATHS[language]
    messages = [
        {"role": "system", "content": EXAMINER_PROMPT.format(path=path, how=HOW[language])},
        {"role": "user", "content": f"{task_text}\n\nThe project before the change:\n{project}\n\nStart the block with ```{'python' if language == 'py' else 'javascript'} {path}"},
    ]
    try:
        try:
            reply = await call_llm(messages, role="examiner", avoid_family=writer_family)
        except NoModelAvailable:
            reply = await call_llm(messages, role="examiner")       # the same family has not seen the change either
    except NoModelAvailable:
        return None
    code = code_in(reply.text, reply.finished, language)
    return (code, reply.model.id) if inspect_test_content(code)[0] else None


def code_in(answer: str, finished: bool, language: str = "") -> str:
    """The checks in an answer. There is only one file, so a block that forgot to name it is good as well."""
    if not finished and language and len(fences := re.findall(r"^```.*\n", answer, re.M)) % 2:
        return _whole_tests(answer[answer.rindex(fences[-1]) + len(fences[-1]):], language)
    try:
        return "\n\n".join(c.content for c in parse_changes(answer, finished) if c.content)
    except ValueError:
        return max(re.findall(r"^```[^\n`]*\n(.*?)" + (r"(?:^```|\Z)" if finished else "^```"), answer, re.M | re.S), key=len, default="")


def _whole_tests(code: str, language: str) -> str:
    """What is left of a file that was cut off in the middle, up to its last complete test."""
    starts = [m.start() for m in re.finditer(r"^(?:@|(?:async )?def |class )" if language == "py" else r"^(?:test|it|describe)(?:\.\w+)?\(", code, re.M)]
    for start in reversed(starts[1:]):
        rest = code[:start].rstrip() + "\n"
        try:
            if language == "py":
                ast.parse(rest)            # a test may begin above its name, with lines such as @pytest.mark.parametrize
            return rest
        except SyntaxError:
            continue
    return ""


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w%.,:+*/<>=-]+", " ", text.lower()).split())


def is_quoted(words: str, task_text: str) -> bool:
    """Are these words really in the task? Signs and spaces may differ, and a gap may be marked with dots."""
    pieces = [p for part in re.split(r"\.\.\.|…", words) if (p := _plain(part).strip(" .,:"))]
    return bool(pieces) and sum(map(len, pieces)) >= 8 and all(p in _plain(task_text) for p in pieces)


async def confirm(task_text: str, code: str, output: str, failed: list[str], examiner_family: str) -> Optional[dict[str, str]]:
    """Which failed checks are right, each with its reason. None when nobody could decide."""
    messages = [
        {"role": "system", "content": ARBITER_PROMPT},
        {"role": "user", "content": f"{task_text}\n\nThe checks:\n{code}\n\nFailed: {', '.join(failed)}\n\nOutput:\n{output[-4000:]}"},
    ]
    try:
        try:
            reply = await call_llm(messages, role="arbiter", require_json=True, avoid_family=examiner_family)
        except NoModelAvailable:
            reply = await call_llm(messages, role="arbiter", require_json=True)
        verdicts = parse_json_reply(reply.text).get("checks")
    except (NoModelAvailable, ValueError):
        return None
    right = {}
    for v in verdicts if isinstance(verdicts, list) else []:
        if isinstance(v, dict) and v.get("right") is True and is_quoted(str(v.get("words") or ""), task_text):
            name = next((f for f in failed if f == v.get("name") or f in str(v.get("name")) or str(v.get("name")) in f), "") if v.get("name") else ""
            if name:
                right[name] = f"{v['words']} ({v.get('worked_out') or 'no steps given'})"
    return right

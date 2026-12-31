"""The examiner: checks that are written from the task alone, by somebody who has not seen the change.

The writer's own tests share the writer's mistakes, and a reviewer who reads wrong code tends to believe it. So a model gets
the task and the project as it was before, and writes a few small checks. The change has to pass them.

Such a check can be wrong itself, and mostly because of its expected value. So a failed check counts only when a third model,
which does not see the code either, finds the sentence of the task that demands it. That the sentence is really there is
checked here and not believed.
"""
import re
from typing import Optional

from core.edits import parse_changes
from core.pm_llm import NoModelAvailable, call_llm, parse_json_reply
from core.qa_runner import inspect_test_content

EXAMINER_PROMPT = """You are the examiner. A colleague is doing the task below. You do not see their work, so that their mistakes do not become yours.
Write checks that show whether the result does what the task says.

- Go through the task sentence by sentence. Write one small test for each rule, at most 8. Put the sentence as a comment above it.
- Prefer the edges: exactly at a limit, one more, one less, empty, a value twice, another order, an input that must stay as it is.
- Work out every expected value step by step from the words of the task. When the task leaves something open, do not test it.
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
        code = "\n\n".join(c.content for c in parse_changes(reply.text, reply.finished) if c.content)
    except (NoModelAvailable, ValueError):
        return None
    return (code, reply.model.id) if inspect_test_content(code)[0] else None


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

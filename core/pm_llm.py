"""Calls to language models. Which model gets a call is decided in core/router.py."""
import asyncio
import contextvars
import json
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Optional

import litellm

from core import events
from core.router import Model, router
from core.team import ROLES
from db.connection import transaction

litellm.telemetry = False
litellm.suppress_debug_info = True

LLM_TIMEOUT_SECONDS = 90      # overloaded models hang, and another provider is usually free
ANSWER_TOKENS = 3000          # room kept for the answer when a model is chosen
BRIEF_TOKENS = 1000           # enough for a verdict, an analysis or a list of files
MAX_MODELS_PER_CALL = 8
BACKUP_AFTER_SECONDS = 20     # then a second provider is asked as well, and the first good answer counts
SHORT_WAIT_SECONDS = 90       # free plans have limits per minute. Waiting for those costs less than starting the task again

# Calls that hang must not take the threads that git and the tests need. On a small server there are only five of those.
_threads = ThreadPoolExecutor(32, "model")

# Who is thinking right now, for the control room: key -> {role, model, task_id}
at_work: dict[object, dict] = {}
# Calls that lost against a faster model. They run to their end, so that their cost and their errors are recorded.
_late: set[asyncio.Task] = set()
# The task a call belongs to, so that its cost shows up in the task's history.
current_task: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar("current_task", default=None)


class NoModelAvailable(RuntimeError):
    """No model could answer. `temporary` is True when waiting is likely to help. The rest says what kind of request it was."""

    def __init__(self, message: str, temporary: bool, *request):
        super().__init__(message)
        self.temporary, self.request = temporary, request or (0,)       # what router.free_in() wants to know


@dataclass
class Reply:
    text: str
    model: Model
    call_id: Optional[int] = None
    finished: bool = False       # the model ended by itself. False when the answer was cut off, or when nobody knows


def answer_room(role: str) -> int:
    """Tokens that an answer of this role needs."""
    return BRIEF_TOKENS if role in ROLES and ROLES[role].brief else ANSWER_TOKENS


def estimate_tokens(messages: list[dict]) -> int:
    return sum(len(m["content"]) for m in messages) * 2 // 7   # about 3.5 characters per token in code


def parse_json_reply(text: str) -> dict:
    """Read a JSON object from a reply, with or without a Markdown code fence around it."""
    match = re.search(r"\{.*\}", re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL), re.DOTALL)
    if not match:
        raise ValueError("The reply contains no JSON object.")
    return json.loads(match.group(0), strict=False)


def said(message: str) -> str:
    """The provider's own sentence, without the frame that LiteLLM puts around it and without the number of the account."""
    sentence = re.search(r'"message":\s*"((?:[^"\\]|\\.)*)"', message)
    return re.sub(r" in organization `[^`]*`( service tier `[^`]*`)?", "", sentence[1] if sentence else message)[:300]


def retry_after(error: Exception) -> Optional[float]:
    """How long the provider asks us to wait, from the header or from the message."""
    headers = getattr(getattr(error, "response", None), "headers", None) or {}
    try:
        return float(headers["retry-after"])
    except (KeyError, TypeError, ValueError):
        pass
    match = re.search(r"(?:try again in|retry in|retryDelay\W+)\s*(?:(\d+)h)?\s*(?:(\d+)m(?!s))?\s*(?:([\d.]+)s)?", str(error))
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (float(g or 0) for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds


# These models think before they answer, and both share one limit. The amount of thinking can be chosen.
THINKS = re.compile(r"gpt-oss")


def _complete(model: Model, messages: list[dict], require_json: bool, tokens: int, brisk: bool = False):
    """One blocking request to one model. `brisk`: with little thinking, so that there is room for the answer."""
    provider = router.providers[model.provider]
    options = {"messages": messages, "timeout": LLM_TIMEOUT_SECONDS, "api_key": provider.key, "num_retries": 0}
    if model.provider == "ollama":
        # Ollama's own API is used because the OpenAI-compatible one silently cuts long prompts.
        options |= {"model": f"ollama_chat/{model.name}", "num_ctx": model.context, "timeout": 600,
                    "max_tokens": 4096,   # small models sometimes never stop
                    "api_base": re.sub(r"/v1/?$", "", os.environ["PRIMARY_PM_URL"].strip())}
    elif provider.base_url:
        options |= {"model": f"openai/{model.name}", "api_base": provider.base_url}
    else:
        options["model"] = f"{model.provider}/{model.name}"
    if provider.request_limit:
        # Groq counts the reserved answer against the limit per minute.
        options["max_tokens"] = min(max(1000, router.limit(model) - tokens - 300), router.answer_limit(model))
    if brisk and THINKS.search(model.name):
        options["extra_body"] = {"reasoning_effort": "low"}
    if require_json:
        try:
            return litellm.completion(**options, response_format={"type": "json_object"})
        except (litellm.BadRequestError, litellm.UnsupportedParamsError) as e:
            if isinstance(e, litellm.ContextWindowExceededError):
                raise
            # Not every free model has a JSON mode. The prompt asks for JSON as well.
    return litellm.completion(**options)


async def _log(role: str, model: Model, started: float, usage=None, error: str = "") -> Optional[int]:
    router.spent(model, (getattr(usage, "prompt_tokens", 0) or 0) + (getattr(usage, "completion_tokens", 0) or 0))
    try:
        async with transaction() as c:
            return await c.fetchval(
                """
                INSERT INTO llm_calls (task_id, role, provider, model, ok, prompt_tokens, completion_tokens, duration_ms, error)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id
                """,
                current_task.get(), role, model.provider, model.name, not error,
                getattr(usage, "prompt_tokens", 0) or 0, getattr(usage, "completion_tokens", 0) or 0,
                int((time.monotonic() - started) * 1000), error[:1000] or None,
            )
    except Exception as e:
        print(f"LLM: could not log the call: {e}")
        return None


class _Failed(Exception):
    """One model did not give a usable answer."""

    def __init__(self, message: str, temporary: bool):
        super().__init__(message)
        self.temporary = temporary


# "Request too large ... on output tokens per minute (OTPM): Limit 1000, Requested 3098."
SHORTER = re.compile(r"request too large.*output tokens per minute.*?limit:? (\d+)", re.I | re.S)


class _Again(Exception):
    """An answer that is worth asking for once more."""

    def __init__(self, message: str, usage=None):
        super().__init__(message)
        self.usage = usage


async def _ask(model: Model, messages: list[dict], role: str, require_json: bool, tokens: int, answer: int, brisk: bool = False) -> Reply:
    """One call to one model. The router and the log learn how it went, even when nobody waits for the answer any more.

    Two mistakes have nothing to do with a limit, so the model is asked once more at once (`brisk`) and does not have to rest: it thought
    until too little was left for the answer, or it called a tool although there is none.
    """
    started = time.monotonic()
    try:
        response = await asyncio.get_running_loop().run_in_executor(_threads, _complete, model, messages, require_json, tokens, brisk)
        text = response.choices[0].message.content
        cut_off = THINKS.search(model.name) and (getattr(response.choices[0], "finish_reason", "") == "length" or not (text or "").strip())
        if cut_off and not brisk:
            raise _Again("The answer was cut off, because the model thought for too long.", getattr(response, "usage", None))
        if not (text or "").strip():
            raise ValueError("The model returned an empty answer.")
    except Exception as e:
        message = str(e)
        if not brisk and (isinstance(e, _Again) or "model called a tool" in message):
            await _log(role, model, started, getattr(e, "usage", None), message)
            router.started(model)
            more = [] if isinstance(e, _Again) else [{"role": "user", "content": "There are no tools here. Do not call one. Write your answer as text."}]
            return await _ask(model, [*messages, *more], role, require_json, tokens, answer, brisk=True)
        # Groq reports a request that can never fit as if there were too many of them. Waiting does not make it smaller.
        too_large = isinstance(e, litellm.ContextWindowExceededError) or "request too large" in message.lower()
        status = 413 if too_large else int(getattr(e, "status_code", 0) or 0)
        router.failed(model, status, message, retry_after(e))
        await _log(role, model, started, error=message)
        if (shorter := SHORTER.search(message)) and router.shorten(model, int(shorter[1])) and router.answer_limit(model) >= answer:
            print(f"LLM: {model.id} may write only {shorter[1]} tokens at a time. Asking again for a shorter answer.")
            router.started(model)
            return await _ask(model, messages, role, require_json, tokens, answer, brisk)
        print(f"LLM: {model.id} failed ({status or type(e).__name__}).")
        raise _Failed(f"{model.id}: {said(message)}", status in (0, 429) or status >= 500)
    router.succeeded(model)
    # LiteLLM says "stop" for every answer of Ollama, also for one that was cut off.
    finished = getattr(response.choices[0], "finish_reason", "") == "stop" and model.provider != "ollama"
    return Reply(text, model, await _log(role, model, started, getattr(response, "usage", None)), finished)


def _forget(call: asyncio.Task) -> None:
    _late.discard(call)
    if not call.cancelled():
        call.exception()   # read, so that Python does not warn about it


async def call_llm(
    messages: list[dict], role: str, require_json: bool = False, light: bool = False,
    avoid_family: str = "", last: tuple[str, ...] = (),
) -> Reply:
    """Ask the best model that is free right now, and move on to the next one when it fails.

    When all of them rest only for a moment, that moment is waited for. If it takes longer, the smallest models may do the work
    of a strong one, but they never judge: their approval says little, and a merge depends on it.
    """
    await router.ready()
    left, tiny = SHORT_WAIT_SECONDS, light
    while True:
        try:
            return await _ask_around(messages, role, require_json, light, avoid_family, last, tiny)
        except NoModelAvailable as e:
            pause = router.free_in(*e.request)
            if e.temporary and pause and pause + 1 <= left:
                print(f"LLM: every model for the {role} rests for {pause:.0f} seconds. Waiting for that.")
                left -= pause + 1
                await asyncio.sleep(pause + 1)
                continue
            judges = role in ROLES and ROLES[role].judges
            if tiny or judges or not any(map(router.is_tiny, router.candidates(e.request[0], avoid_family=avoid_family, answer=answer_room(role)))):
                raise
            tiny = True


async def _ask_around(
    messages: list[dict], role: str, require_json: bool, light: bool, avoid_family: str, last: tuple[str, ...], tiny: bool,
) -> Reply:
    """Every free model once, best first.

    A model that takes long gets company: a model of another provider is asked too, and the first good answer wins.
    Never more than two at a time, and both count towards the quota.
    """
    tokens = estimate_tokens(messages)
    needed = tokens + (BRIEF_TOKENS if light else ANSWER_TOKENS)
    answer = answer_room(role)
    candidates = router.candidates(needed, light, avoid_family, last, role, tiny, answer)
    errors, temporary = [], router.next_free_in() is not None
    waiting, troubles, asked = list(candidates), Counter(), 0
    running: dict[asyncio.Task, Model] = {}
    seats: dict[asyncio.Task, object] = {}
    since: dict[asyncio.Task, float] = {}

    def begin(model: Model) -> None:
        nonlocal asked
        asked += 1
        waiting.remove(model)
        router.started(model)
        call = asyncio.create_task(_ask(model, messages, role, require_json, tokens, answer))
        running[call], seats[call], since[call] = model, object(), time.monotonic()
        at_work[seats[call]] = {"role": role, "model": model.id, "task_id": current_task.get()}
        events.changed()

    def leave(call: asyncio.Task) -> None:
        running.pop(call)
        at_work.pop(seats.pop(call), None)
        events.changed()

    def following() -> Optional[Model]:
        # After a failure another provider comes first, because models of one provider often fail together.
        busy = {m.provider for m in running.values()}
        free = [m for m in waiting if m.provider not in busy]
        return min(free, key=lambda m: troubles[m.provider]) if free and asked < MAX_MODELS_PER_CALL else None

    try:
        while True:
            if not running:
                if not (model := following()):
                    break
                begin(model)
            patience = None
            if len(running) == 1 and following():
                patience = max(0.0, since[next(iter(running))] + BACKUP_AFTER_SECONDS - time.monotonic())
            done, _ = await asyncio.wait(running, timeout=patience, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                print(f"LLM: {next(iter(running.values())).id} takes long. Asking another provider as well.")
                begin(following())
                continue
            for call in done:
                model = running[call]
                leave(call)
                try:
                    return call.result()
                except _Failed as e:
                    troubles[model.provider] += 1
                    errors.append(str(e))
                    temporary = temporary or e.temporary
    finally:
        for call in list(running):
            leave(call)
            _late.add(call)
            call.add_done_callback(_forget)
    if not candidates:
        errors.append(
            "no other model family is available" if avoid_family and router.candidates(needed, light, tiny=tiny, answer=answer)
            else f"every model{'' if tiny else ' that is strong enough'} is resting after a limit" if temporary
            else f"no configured model can take about {needed} tokens"
        )
    # Waiting helps only when there is a model that could take this request later.
    request = (needed, avoid_family, tiny, answer)
    raise NoModelAvailable("No model could answer: " + "; ".join(errors), temporary and router.free_in(*request) is not None, *request)


HEAD_PROMPT = """You are the project head of a small software team. Split a feature request into tasks for your team.

Your team, by category:
- frontend: pages, components, styles
- backend: APIs and business logic
- database: schemas, migrations, queries
- cloud: Docker, CI, deployment, configuration
- testing: extra tests for code that already exists
- docs: README files and guides
- general: anything else

Rules:
1. As few tasks as possible, at most 10. Each one is a complete, testable change that fits in one pull request.
   A small request stays one task. When a task would change much more than 100 lines, split it into parts that work on their own.
2. Every developer writes the tests for their own task. Do not create separate tasks for that.
3. Look at the repository outline. Extend what is there instead of building it again, and name the files that matter.
4. Repeat every number, name, limit and condition of the request in the brief or the criteria of the task it belongs to.
5. complexity_score: 1 or 2 is work for a junior developer, 3 to 5 needs a senior. Prefer several small tasks to one hard task.
6. depends_on lists the exact titles of the tasks that must be finished first. Tasks that do not need each other's result must not
   depend on each other. No cycles.
7. files lists every file that a task will probably change or add, its tests too. Tasks with different files are worked on at the
   same time. Leave it empty if you cannot tell.
8. If the request does not say what should change, such as "make it better", do not invent work. Return no tasks, and in "question"
   ask for what is missing, with two or three concrete suggestions that fit this repository.

Answer with JSON only:
{"tasks": [{"title": "at most 80 characters", "category": "one of the categories", "brief": "what to build and where, 2 to 4 sentences",
"acceptance_criteria": ["2 to 4 facts that can be checked"], "complexity_score": 1, "files": ["path/to/file"], "depends_on": []}], "question": ""}"""


async def decompose_feature(project_id: str, feature_description: str, project_context: str, outline: str = "") -> list[dict]:
    """Ask the project head for a plan. Returns the tasks as the model wrote them."""
    reply = await call_llm([
        {"role": "system", "content": HEAD_PROMPT},
        {"role": "user", "content": (
            f"Project: {project_id}\n\nWhat is known about the project:\n{project_context or 'Nothing yet.'}\n\n"
            f"Repository outline:\n{outline or 'Not available.'}\n\nFeature:\n{feature_description}"
        )},
    ], role="head", require_json=True)
    answer = parse_json_reply(reply.text)
    tasks = answer.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("The plan contains no list of tasks.")
    tasks = [t for t in tasks if isinstance(t, dict) and t.get("title")][:10]
    if not tasks:
        question = str(answer.get("question") or "").strip()
        raise ValueError(f"The project head needs more detail. {question or 'Say what should change, and how you will notice that it works.'}")
    return tasks


TALK_PROMPT = HEAD_PROMPT[:HEAD_PROMPT.index("8. If the request")] + """8. Create no work that nobody asked for.

You are talking with the person who wants the feature. Nothing is built before they approve your draft.
- If you cannot tell what should change, or if a wrong guess would lead to the wrong feature, ask ONE short question with two or three
  concrete suggestions that fit this repository, and return no tasks. Small open points do not need a question: decide, and say so in "reply".
- Otherwise return the tasks.
- If there is a current draft, answer only with what is different. "tasks" holds new tasks, and changed tasks with their "key" and
  the changed fields. "remove" holds the keys of tasks that should go. Never repeat unchanged tasks. The person may have edited the
  draft, so keep their wording unless they ask for something else.
- If they only want to know something, answer in "reply" and change nothing.
- "reply" is one to three short sentences in the language of the person, without Markdown.

Answer with JSON only:
{"reply": "what you say to the person", "question": "", "tasks": [{"key": "only for a task of the current draft", "title": "at most 80 characters",
"category": "one of the categories", "brief": "what to build and where, 2 to 4 sentences", "acceptance_criteria": ["2 to 4 facts that can be checked"],
"complexity_score": 1, "files": ["path/to/file"], "depends_on": ["keys or exact titles"]}], "remove": [], "order": ["all keys, only if the order should change"]}"""
ENOUGH_QUESTIONS = 3


async def talk_to_head(project_id: str, known: str, outline: str, conversation: str, draft: list[dict],
                       questions: int = 0, last: tuple[str, ...] = ()) -> Reply:
    """One turn of the conversation about a feature. The head sees the outline and a compact history, never the code."""
    parts = [f"Project: {project_id}", f"What is known about the project:\n{known or 'Nothing yet.'}",
             f"Repository outline:\n{outline or 'Not available.'}", f"Conversation:\n{conversation}"]
    if draft:
        parts.append(f"Current draft:\n{json.dumps(draft, ensure_ascii=False)}")
    elif questions >= ENOUGH_QUESTIONS:
        parts.append("You have asked enough questions. Make a plan now, and name your assumptions in \"reply\".")
    return await call_llm([{"role": "system", "content": TALK_PROMPT}, {"role": "user", "content": "\n\n".join(parts)}],
                          role="head", require_json=True, last=last)


async def resolve_escalation(task_id: int, task_brief: str, current_state: str, blocker_description: str, project_context: str) -> str:
    """
    Calls the PM LLM to unblock an agent that has called escalate_to_pm.
    """
    system_prompt = """You are a senior project manager supervising a team of autonomous AI coding agents. 
One of your agents has encountered a blocker and escalated the task to you.

Your job is to read the context, analyze the blocker, and provide a concrete, actionable "Strategy Pivot" to unblock the agent. 
Do not write code for them. Tell them exactly *what* they should do next, where to look, or how to rethink the problem.

Keep your response direct, technical, and under 3 paragraphs."""

    user_prompt = f"""Task #{task_id} Brief:
{task_brief}

Project Context:
{project_context}

Agent's Current State:
{current_state}

Agent's Blocker Description:
{blocker_description}

Provide the strategy pivot to unblock the agent:"""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt}
    ]
    
    print(f"PM LLM: Resolving escalation for task {task_id}...")
    return (await call_llm(messages, role="head")).text

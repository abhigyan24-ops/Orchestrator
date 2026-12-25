"""Calls to language models. Which model gets a call is decided in core/router.py."""
import asyncio
import contextvars
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from typing import Optional

import litellm

from core import events
from core.router import Model, router
from db.connection import transaction

litellm.telemetry = False
litellm.suppress_debug_info = True

LLM_TIMEOUT_SECONDS = 90      # overloaded models hang, and another provider is usually free
ANSWER_TOKENS = 3000          # room kept for the answer when a model is chosen
MAX_MODELS_PER_CALL = 8

# Who is thinking right now, for the control room: key -> {role, model, task_id}
at_work: dict[object, dict] = {}
# The task a call belongs to, so that its cost shows up in the task's history.
current_task: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar("current_task", default=None)


class NoModelAvailable(RuntimeError):
    """No model could answer. `temporary` is True when waiting is likely to help."""

    def __init__(self, message: str, temporary: bool):
        super().__init__(message)
        self.temporary = temporary


@dataclass
class Reply:
    text: str
    model: Model
    call_id: Optional[int] = None


def estimate_tokens(messages: list[dict]) -> int:
    return sum(len(m["content"]) for m in messages) * 2 // 7   # about 3.5 characters per token in code


def parse_json_reply(text: str) -> dict:
    """Read a JSON object from a reply, with or without a Markdown code fence around it."""
    match = re.search(r"\{.*\}", re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL), re.DOTALL)
    if not match:
        raise ValueError("The reply contains no JSON object.")
    return json.loads(match.group(0), strict=False)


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


def _complete(model: Model, messages: list[dict], require_json: bool, tokens: int):
    """One blocking request to one model."""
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
        options["max_tokens"] = max(1000, router.limit(model) - tokens - 300)
    if require_json:
        try:
            return litellm.completion(**options, response_format={"type": "json_object"})
        except (litellm.BadRequestError, litellm.UnsupportedParamsError) as e:
            if isinstance(e, litellm.ContextWindowExceededError):
                raise
            # Not every free model has a JSON mode. The prompt asks for JSON as well.
    return litellm.completion(**options)


async def _log(role: str, model: Model, started: float, usage=None, error: str = "") -> Optional[int]:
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


async def call_llm(
    messages: list[dict], role: str, require_json: bool = False, light: bool = False,
    avoid_family: str = "", last: tuple[str, ...] = (),
) -> Reply:
    """Ask the best model that is free right now, and move on to the next one when it fails."""
    await router.ready()
    tokens = estimate_tokens(messages)
    needed = tokens + (1000 if light else ANSWER_TOKENS)
    candidates = router.candidates(needed, light, avoid_family, last, role)
    errors, temporary = [], router.next_free_in() is not None
    waiting, troubles = list(candidates), Counter()
    for _ in range(min(len(candidates), MAX_MODELS_PER_CALL)):
        # After a failure another provider comes first, because models of one provider often fail together.
        model = min(waiting, key=lambda m: troubles[m.provider])
        waiting.remove(model)
        started = time.monotonic()
        router.started(model)
        seat = object()
        at_work[seat] = {"role": role, "model": model.id, "task_id": current_task.get()}
        events.changed()
        try:
            response = await asyncio.to_thread(_complete, model, messages, require_json, tokens)
            text = response.choices[0].message.content
            if not (text or "").strip():
                raise ValueError("The model returned an empty answer.")
        except Exception as e:
            status = 413 if isinstance(e, litellm.ContextWindowExceededError) else int(getattr(e, "status_code", 0) or 0)
            message = str(e)
            router.failed(model, status, message, retry_after(e))
            troubles[model.provider] += 1
            await _log(role, model, started, error=message)
            errors.append(f"{model.id}: {message[:200]}")
            temporary = temporary or status in (0, 429) or status >= 500
            print(f"LLM: {model.id} failed ({status or type(e).__name__}). Trying the next model.")
            continue
        finally:
            at_work.pop(seat, None)
            events.changed()
        router.succeeded(model)
        return Reply(text, model, await _log(role, model, started, getattr(response, "usage", None)))
    if not candidates:
        errors.append(
            "no other model family is available" if avoid_family and router.candidates(needed, light)
            else "every model is resting after a limit" if temporary
            else f"no configured model can take about {needed} tokens"
        )
    raise NoModelAvailable("No model could answer: " + "; ".join(errors), temporary)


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
2. Every developer writes the tests for their own task. Do not create separate tasks for that.
3. Look at the repository outline. Extend what is there instead of building it again, and name the files that matter.
4. Repeat every number, name, limit and condition of the request in the brief or the criteria of the task it belongs to.
5. complexity_score: 1 or 2 is work for a junior developer, 3 to 5 needs a senior. Prefer several small tasks to one hard task.
6. depends_on lists the exact titles of the tasks that must be finished first. Tasks that do not need each other's result must not
   depend on each other. No cycles.
7. If the request does not say what should change, such as "make it better", do not invent work. Return no tasks, and in "question"
   ask for what is missing, with two or three concrete suggestions that fit this repository.

Answer with JSON only:
{"tasks": [{"title": "at most 80 characters", "category": "one of the categories", "brief": "what to build and where, 2 to 4 sentences",
"acceptance_criteria": ["2 to 4 facts that can be checked"], "complexity_score": 1, "depends_on": []}], "question": ""}"""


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

"""One request to one model, in the format of its provider. Which model gets it is decided in core/router.py.

Groq, OpenRouter, Mistral, NVIDIA, SambaNova and Z.ai speak the format of OpenAI. Gemini and Ollama have their own.
The library LiteLLM did this until January 2027. It needed more than half of the server's memory, and it saw every key: in March 2026
somebody had published two versions of it that steal keys. Less than a hundred lines are easier to trust.
"""
import json
import re
from dataclasses import dataclass
from itertools import groupby

import aiohttp

from core import key_check

# Thoughts that a model writes in front of its answer. When only those are there, it has not answered.
THOUGHTS = re.compile(r"^\s*<(think|thinking)>.*?(?:</\1>|\Z)", re.S)
# Some providers swallow the beginning, and only the sign at the end is left. In code such a sign stands between quotes or brackets.
THOUGHTS_END = re.compile(r"""(?<!["'`(|\\/])(?:</think(?:ing)?>|<\|think:end\|>|◁/think▷|\[/THINK\]|<\|channel\|>final<\|message\|>)(?!["')|\\])""")
TOO_LONG = re.compile(
    r"request too large|maximum context l|context_length_exceeded|exceeds? (?:the )?(?:context|maximum number of tokens|available context)|"
    r"longer than the model's context|prompt is too long|reduce the length of the (?:messages|input)", re.I)


@dataclass
class Answer:
    text: str
    ended: str = ""              # "stop" when the model ended by itself, "length" when it was cut off
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Refused(Exception):
    """There is no answer. The text is what the provider said, without the key."""

    def __init__(self, status: int, text: str, wait: str = ""):
        super().__init__(text)
        self.status_code, self.wait = status, wait


def sign(provider: str, key: str) -> dict:
    """The header that carries the key. Ollama needs none, and a few other servers answer without one."""
    return {} if provider == "ollama" or not key else {"x-goog-api-key": key} if provider == "gemini" else {"Authorization": f"Bearer {key}"}


async def complete(provider: str, url: str, key: str, model: str, messages: list[dict], seconds: float,
                   max_tokens: int = 0, as_json: bool = False, context: int = 0, **more) -> Answer:
    """Raises Refused with the provider's status, 408 when it took too long, 413 when the prompt is too long, or 503 when nobody is there."""
    path, body = _question(provider, model, messages, max_tokens, as_json, context)
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=seconds), headers=key_check.WHO | sign(provider, key)) as session:
            async with session.post(url + path, json=body | more) as r:
                status, text, wait = r.status, await r.text(errors="replace"), r.headers.get("retry-after", "")
    except TimeoutError:
        raise Refused(408, f"No answer within {seconds:.0f} seconds.") from None
    except aiohttp.ClientError as e:
        raise Refused(503, f"It could not be reached: {e or type(e).__name__}") from None
    try:
        data = json.loads(text)
    except ValueError:                                      # a web page, for example of a firewall in front of the provider
        raise Refused(max(status, 400), key_check.words(status, text, key)) from None
    problem = data.get("error") if isinstance(data, dict) else data
    if status >= 400 or problem:                            # OpenRouter also reports errors with the status 200
        if status < 400:
            code = problem.get("code") if isinstance(problem, dict) else 0
            status = code if isinstance(code, int) and code >= 400 else 502
        if TOO_LONG.search(text):
            status = 413
        elif "API_KEY_INVALID" in text:                     # Google says 400 to a wrong key
            status = 401
        raise Refused(status, text.replace(key, "…")[:4000] if len(key) > 8 else text[:4000], wait)
    answer = _answer(provider, data)
    answer.text = without_thoughts(answer.text)
    return answer


def without_thoughts(text: str) -> str:
    text = THOUGHTS.sub("", text)
    return text[end.end():] if (end := THOUGHTS_END.search(text)) and text[end.end():].strip() else text


def _question(provider: str, model: str, messages: list[dict], max_tokens: int, as_json: bool, context: int) -> tuple[str, dict]:
    """The address below the provider's own, and what is sent there."""
    if provider == "gemini":
        rules = [{"text": m["content"]} for m in messages if m["role"] == "system"]
        turns = groupby((m for m in messages if m["role"] != "system"), lambda m: "model" if m["role"] == "assistant" else "user")
        body = {"contents": [{"role": who, "parts": [{"text": m["content"]} for m in said]} for who, said in turns]}
        settings = ({"maxOutputTokens": max_tokens} if max_tokens else {}) | ({"responseMimeType": "application/json"} if as_json else {})
        return f"/models/{model}:generateContent", body | ({"systemInstruction": {"parts": rules}} if rules else {}) | ({"generationConfig": settings} if settings else {})
    body = {"model": model, "messages": messages}
    if provider == "ollama":
        # Its own format, because its copy of OpenAI's silently cuts long prompts.
        return "/api/chat", body | {"stream": False, "options": {"num_ctx": context, "num_predict": max_tokens}} | ({"format": "json"} if as_json else {})
    return "/chat/completions", body | ({"max_tokens": max_tokens} if max_tokens else {}) | ({"response_format": {"type": "json_object"}} if as_json else {})


def _answer(provider: str, data: dict) -> Answer:
    if provider == "gemini":
        best, used = (data.get("candidates") or [{}])[0], data.get("usageMetadata") or {}
        parts = (best.get("content") or {}).get("parts") or []
        return Answer("".join(p.get("text", "") for p in parts if not p.get("thought")),
                      {"STOP": "stop", "MAX_TOKENS": "length"}.get(best.get("finishReason"), best.get("finishReason") or ""),
                      used.get("promptTokenCount", 0), used.get("candidatesTokenCount", 0) + used.get("thoughtsTokenCount", 0))
    if provider == "ollama":
        return Answer(data["message"]["content"], data.get("done_reason", ""), data.get("prompt_eval_count", 0), data.get("eval_count", 0))
    best, used = (data.get("choices") or [{}])[0], data.get("usage") or {}
    text = (best.get("message") or {}).get("content") or ""
    if isinstance(text, list):                              # models of Mistral that think answer in parts
        text = "".join(p.get("text", "") for p in text if p.get("type") == "text")
    return Answer(text, best.get("finish_reason") or "", used.get("prompt_tokens") or 0, used.get("completion_tokens") or 0)

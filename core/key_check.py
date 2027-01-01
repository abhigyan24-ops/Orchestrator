"""Asks the provider about a key, so that nobody has to guess why it does not work."""
import html
import json
import re

import aiohttp

# Where a wrong key is refused. OpenRouter, NVIDIA and SambaNova show their list of models to anybody.
ASK = {
    "groq": ("Groq", "https://api.groq.com/openai/v1/models"),
    "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/models"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1/key"),
    "mistral": ("Mistral", "https://api.mistral.ai/v1/models"),
    "nvidia": ("NVIDIA", "https://integrate.api.nvidia.com/v1"),
    "sambanova": ("SambaNova", "https://api.sambanova.ai/v1"),
    "github pat": ("GitHub", "https://api.github.com/user"),
}
BY_QUESTION = ("nvidia", "sambanova")     # only a question to a model shows whether the key works
WHO = {"User-Agent": "orchestrator/1.0"}  # some providers turn away programs that do not say what they are


class Refused(ValueError):
    pass


def clean(key: str) -> str:
    """Without what gets copied along: spaces, line breaks, invisible characters, quotes."""
    return re.sub(r"[^\x21-\x7e]", "", key).strip("\"'`")


def words(status: int, text: str, key: str = "") -> str:
    """What a provider answered, in one short line and without the key. Of a web page only its words are left."""
    try:
        found = json.loads(text)
        while isinstance(found, (dict, list)):
            found = (found or [""])[0] if isinstance(found, list) else next((found[k] for k in ("message", "detail", "error", "title", "msg") if found.get(k)), "")
    except ValueError:
        found = html.unescape(re.sub(r"<(script|style)\b.*?</\1\s*>|<[^>]*>", " ", text, flags=re.S | re.I))
    found = " ".join(str(found).split())
    return f"{status} {found.replace(key, '…') if key else found}".strip()[:160]


def verdict(name: str, status: int, text: str) -> str:
    """
    "good" or "wrong" when the provider looked at the key. "blocked" when its front door turned this server away
    before that: such an answer is a web page and not JSON, and it says nothing about the key. Otherwise "unknown".
    """
    if status == 200:
        return "good"
    if status not in (401, 403) and not (name == "gemini" and status == 400):
        return "unknown"
    try:
        json.loads(text)
    except ValueError:
        return "blocked" if status == 403 else "wrong"
    return "wrong"


async def ask(name: str, key: str) -> tuple[str, str]:
    """The verdict of a provider about a key, and a sentence about it for people."""
    label, url = ASK[name]
    try:
        status, text = await _ask(name, url, key)
    except (aiohttp.ClientError, TimeoutError, ValueError, LookupError):
        return "unknown", f"{label} could not be asked whether the key works."
    kind, answer = verdict(name, status, text), words(status, text, key)
    return kind, {
        "good": f"{label} accepted the key.",
        "wrong": f"{label} does not accept this key. Its answer: “{answer}”.",
        "blocked": f"{label} turns this server away before it looks at the key, so the key may be fine. Its answer: “{answer}”.",
        "unknown": f"{label} did not say whether the key works. Its answer: “{answer}”.",
    }[kind]


async def check(tool: str, key: str) -> tuple[str, str]:
    """For a key that somebody wants to save: the cleaned key and a sentence for them. Raises Refused when the provider does not accept it."""
    name = tool.strip().lower()
    if name not in ASK:
        return key, ""
    key = clean(key)
    if not key:
        raise Refused("This is not a key. Copy the whole key and paste it again.")
    kind, said = await ask(name, key)
    if kind == "wrong":
        raise Refused(f"{said} So it was not saved. Most services show the whole key only once, right after you create it. "
                      "Create a new one, copy it from that window, and try again. A brand-new key can need a few minutes.")
    return key, said if kind == "good" else f"The key is saved. {said}"


async def _ask(name: str, url: str, key: str) -> tuple[int, str]:
    headers = WHO | ({"x-goog-api-key": key} if name == "gemini" else {"Authorization": f"Bearer {key}"})
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), headers=headers) as session:
        if name not in BY_QUESTION:
            async with session.get(url) as r:
                return r.status, await r.text()
        from core.router import NOT_FOR_CODE
        async with session.get(f"{url}/models") as r:
            if r.status != 200:
                return r.status, await r.text()
            models = [m["id"] for m in (await r.json())["data"] if not NOT_FOR_CODE.search(m["id"])]
        # A small model answers fastest. One model may be switched off or closed to this account, so a second one is asked.
        small = sorted(models, key=lambda m: not re.search(r"flash|lightning|lite|mini|small|nano|4b|8b", m, re.I))
        status, text = 0, ""
        for model in small[:2]:
            async with session.post(f"{url}/chat/completions", json={"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]}) as r:
                status, text = r.status, await r.text()
            if status in (200, 401, 429):
                break
        return 200 if status == 429 else status, text       # a used-up quota belongs to a key that is accepted

"""Asks the provider about a key before it is saved, so that nobody has to guess why it does not work."""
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


class Refused(ValueError):
    pass


def clean(key: str) -> str:
    """Without what gets copied along: spaces, line breaks, invisible characters, quotes."""
    return re.sub(r"[^\x21-\x7e]", "", key).strip("\"'`")


async def check(tool: str, key: str) -> tuple[str, str]:
    """The cleaned key and what the provider said about it. Raises Refused when it does not accept the key."""
    name = tool.strip().lower()
    if name not in ASK:
        return key, ""
    label, url = ASK[name]
    key = clean(key)
    if not key:
        raise Refused("This is not a key. Copy the whole key and paste it again.")
    try:
        status = await _ask(name, url, key)
    except (aiohttp.ClientError, TimeoutError, ValueError, LookupError):
        status = 0
    if status in (401, 403) or (name == "gemini" and status == 400):
        raise Refused(f"{label} does not accept this key, so it was not saved. Most services show the whole key only once, right after you "
                      "create it. Create a new one, copy it from that window, and try again. A brand-new key can need a few minutes.")
    if status == 200:
        return key, f"{label} accepted the key."
    return key, f"The key is saved, but {label} could not be asked whether it works" + (f" (error {status})." if status else ".")


async def _ask(name: str, url: str, key: str) -> int:
    headers = {"x-goog-api-key": key} if name == "gemini" else {"Authorization": f"Bearer {key}"}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), headers=headers) as session:
        if name not in BY_QUESTION:
            async with session.get(url) as r:
                return r.status
        from core.router import NOT_FOR_CODE
        async with session.get(f"{url}/models") as r:
            models = [m["id"] for m in (await r.json())["data"] if not NOT_FOR_CODE.search(m["id"])]
        # A small model answers fastest. Not every model in the list is running, so a second one may be needed.
        small = sorted(models, key=lambda m: not re.search(r"flash|lightning|lite|mini|small|nano|4b|8b", m, re.I))
        status = 0
        for model in small[:2]:
            async with session.post(f"{url}/chat/completions", json={"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]}) as r:
                status = r.status
            if status in (200, 401, 403, 429):
                break
        return 200 if status == 429 else status       # a used-up quota belongs to a key that is accepted

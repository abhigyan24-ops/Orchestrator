"""Asks the provider about a key, so that nobody has to guess why it does not work."""
import asyncio
import html
import json
import re

import aiohttp

# Where a wrong key is refused. OpenRouter, NVIDIA and SambaNova show their list of models to anybody, and Z.ai's does not name its free ones.
ASK = {
    "groq": ("Groq", "https://api.groq.com/openai/v1/models"),
    "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/models"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1/key"),
    "mistral": ("Mistral", "https://api.mistral.ai/v1/models"),
    "nvidia": ("NVIDIA", "https://integrate.api.nvidia.com/v1"),
    "sambanova": ("SambaNova", "https://api.sambanova.ai/v1"),
    "zai": ("Z.ai", "https://api.z.ai/api/paas/v4"),
    "github pat": ("GitHub", "https://api.github.com/user"),
}
BY_QUESTION = ("nvidia", "sambanova", "zai")     # only a question to a model shows whether the key works
MODELS_ASKED = 4                          # at the same time. Free models can hang, or be closed to an account
SECONDS = 20
NO_MONEY = re.compile(r"(?:insufficient|not enough) (?:credit|balance|funds)", re.I)
PAYMENT = re.compile(rf"payment method|{NO_MONEY.pattern}|add (?:more )?credits", re.I)
WHO = {"User-Agent": "orchestrator/1.0"}  # some providers turn away programs that do not say what they are


class Refused(ValueError):
    pass


def clean(key: str) -> str:
    """Without what gets copied along: spaces, line breaks, invisible characters, quotes."""
    return re.sub(r"[^\x21-\x7e]", "", key).strip("\"'`")


def words(status: int, text: str, key: str = "") -> str:
    """What a provider answered, in one short line and without the key. Of a web page only its title is left, or its words when it has none."""
    try:
        found = json.loads(text)
        while isinstance(found, (dict, list)):
            found = (found or [""])[0] if isinstance(found, list) else next((found[k] for k in ("message", "detail", "error", "title", "msg") if found.get(k)), "")
    except ValueError:
        text = text[:10_000]                                       # the search would take minutes in a huge page
        title = re.search(r"<title[^>]*>([^<]*[^<\s])", text, re.I)
        found = html.unescape(title[1] if title else re.sub(r"<(script|style)\b.*?</\1\s*>|<[^>]*>", " ", text, flags=re.S | re.I))
    found = " ".join(str(found).split())
    return f"{status} {found.replace(key, '…') if key else found}".strip()[:160]


def verdict(name: str, status: int, text: str) -> str:
    """
    "good" or "wrong" when the provider looked at the key, and "unpaid" when it knows the key but wants money first.
    "blocked" when its front door turned this server away before that: such an answer is a web page and not JSON,
    and it says nothing about the key. Otherwise "unknown".
    """
    if status == 402 or (status in (400, 401, 403) and PAYMENT.search(text)) or (status == 429 and NO_MONEY.search(text)):
        return "unpaid"
    if status in (200, 429):              # a used-up quota belongs to a key that is accepted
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
    except (aiohttp.ClientError, TimeoutError, ValueError, LookupError) as e:
        if isinstance(e, TimeoutError) and name in BY_QUESTION:
            return "unknown", f"{label} did not answer within {SECONDS} seconds. It refuses a wrong key at once, so this one is probably fine, and its models are only slow right now."
        return "unknown", f"{label} could not be asked whether the key works."
    kind, answer = verdict(name, status, text), words(status, text, key)
    number = re.search(r"Ray ID:\s*(?:<[^>]*>\s*)*([0-9a-f]{16})", text)          # its support can look up with it why this happened
    return kind, {
        "good": f"{label} accepted the key, but it is busy or its free quota is used up right now. Its answer: “{answer}”." if status == 429
                else f"{label} accepted the key{', and one of its models answered' if name in BY_QUESTION else ''}.",
        "wrong": f"{label} does not accept this key. Its answer: “{answer}”.",
        "unpaid": f"{label} knows the key, but its models only answer after you add a payment method there. You do not have to: "
                  f"the team leaves {label} out and uses the others. Its answer: “{answer}”.",
        "blocked": f"{label} turns this server away before it looks at the key, so the key may be fine. Its answer: “{answer}”."
                   + (f" The support of {label} can look up the reason with this number: {number[1]}." if number else ""),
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
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=SECONDS), headers=headers) as session:
        if name not in BY_QUESTION:
            async with session.get(url) as r:
                return r.status, await r.text()
        from core.router import KNOWN_FREE, NOT_FOR_CODE
        if name in KNOWN_FREE:
            models = [m.name for m in KNOWN_FREE[name]]     # never a model that costs money
        else:
            async with session.get(f"{url}/models") as r:
                if r.status != 200:
                    return r.status, await r.text()
                models = [m["id"] for m in (await r.json())["data"] if not NOT_FOR_CODE.search(m["id"])]

        async def say_hi(model: str) -> tuple[int, str]:
            async with session.post(f"{url}/chat/completions", json={"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]}) as r:
                return r.status, await r.text()
        small = sorted(models, key=lambda m: not re.search(r"flash|lightning|lite|mini|small|nano|4b|8b", m, re.I))      # they answer fastest
        calls, no = [asyncio.create_task(say_hi(m)) for m in small[:MODELS_ASKED]], []
        try:
            for call in asyncio.as_completed(calls, timeout=SECONDS):
                try:
                    status, text = await call
                except aiohttp.ClientError:
                    continue
                if status in (200, 401) or verdict(name, status, text) == "blocked":
                    return status, text
                no.append((status, text))                   # this model may only be busy, switched off, cost money, or be closed to this account
        except TimeoutError:
            if "good" not in (verdict(name, *n) for n in no):
                raise                                       # a busy model is enough to know that the key works
        finally:
            for call in calls:
                call.cancel()
        return min(no, key=lambda n: {"good": 0, "unpaid": 1}.get(verdict(name, *n), 2))      # none of them answered. A ValueError when none could be reached

"""Chooses which language model does which job.

Free tiers change their models often and limit how much you may send, so nothing here is a fixed chain:
1. Discover: ask each provider that has a key which models it offers right now.
2. Rank: start from a rough guess about each model family, then let measured results take over.
3. Spread: each role prefers other families, and a model loses points as its free quota for today is used up.
4. Route: skip models that are resting after a rate limit or whose limits are too small for the prompt.
"""
import asyncio
import os
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Optional

import aiohttp

from core import chat, key_check
from core.team import ROLES
from db.connection import transaction

REFRESH_SECONDS = 6 * 3600
KEY_REFUSED = "The provider refused the key"
UNPAID = "It wants a payment method before its models answer, so the team leaves it out"


@dataclass(frozen=True)
class Model:
    provider: str
    name: str
    context: int = 32_000        # most tokens in one request, prompt and answer together
    created: int = 0

    @property
    def id(self) -> str:
        return f"{self.provider}/{self.name}"

    @property
    def family(self) -> str:
        return family(self.name)


# Z.ai leaves its free models out of the list that it gives out: what is in there costs money. So they are known by name.
# Its price list says which are free: https://docs.z.ai/guides/overview/pricing (January 2027)
KNOWN_FREE = {"zai": [Model("zai", "glm-4.7-flash", 202_752), Model("zai", "glm-4.5-flash", 131_072)]}


@dataclass
class Provider:
    name: str
    label: str
    key_envs: tuple[str, ...]
    pin_envs: tuple[str, ...]    # variables that name a preferred model
    signup: str
    request_limit: int = 0       # a cap per request below the model's own context, 0 for none
    daily: int = 200             # free requests a day, only used to spread the work
    shared: bool = False         # the daily number counts for all models together
    daily_tokens: int = 0        # some also count the tokens of a day, for each model. 0 when nobody says so
    base_url: str = ""           # where its API is
    key: str = ""
    problem: str = ""            # why the provider cannot be used right now
    models: list[Model] = field(default_factory=list)


def _providers() -> list[Provider]:
    return [
        # Groq's free plan allows 8,000 tokens a minute, so one larger request can never succeed.
        Provider("groq", "Groq", ("FALLBACK_PM_KEY", "GROQ_API_KEY"), ("FALLBACK_PM_MODEL",),
                 "https://console.groq.com/keys", request_limit=int(os.environ.get("GROQ_REQUEST_LIMIT", "8000")), daily=100, daily_tokens=200_000,
                 base_url="https://api.groq.com/openai/v1"),
        Provider("gemini", "Google Gemini", ("GEMINI_API_KEY",), ("GEMINI_PM_MODEL",),
                 "https://aistudio.google.com/apikey", base_url="https://generativelanguage.googleapis.com/v1beta"),
        Provider("openrouter", "OpenRouter", ("OPENROUTER_API_KEY",),
                 ("OPENROUTER_PM_MODEL", "OPENROUTER_SENTINEL_MODEL"), "https://openrouter.ai/settings/keys", daily=50, shared=True,
                 base_url="https://openrouter.ai/api/v1"),
        Provider("mistral", "Mistral", ("MISTRAL_API_KEY",), ("MISTRAL_PM_MODEL",),
                 "https://console.mistral.ai/api-keys", daily=500, base_url="https://api.mistral.ai/v1"),
        # For development and evaluation, not for production.
        Provider("nvidia", "NVIDIA", ("NVIDIA_API_KEY",), ("NVIDIA_PM_MODEL",), "https://build.nvidia.com",
                 base_url="https://integrate.api.nvidia.com/v1"),
        # 20 requests a day per model: a good reviewer or a last resort.
        Provider("sambanova", "SambaNova", ("SAMBANOVA_API_KEY",), ("SAMBANOVA_PM_MODEL",),
                 "https://cloud.sambanova.ai/apis", daily=20, base_url="https://api.sambanova.ai/v1"),
        # Only two small models are free, one request at a time. See KNOWN_FREE.
        Provider("zai", "Z.ai", ("ZAI_API_KEY",), ("ZAI_PM_MODEL",), "https://z.ai/manage-apikey/apikey-list", base_url="https://api.z.ai/api/paas/v4"),
        Provider("ollama", "Ollama (this computer)", (), ("PRIMARY_PM_MODEL", "PRIMARY_SENTINEL_MODEL"),
                 "https://ollama.com/download"),
    ]


# Starting guesses only, from 1 to 10. They decide the order until there are results to go by.
STRENGTH = [
    (r"gemini.*helium", 9.5), (r"glm-4\.\d-flash", 7), (r"gemini.*(?:pro|hydrogen)|glm|kimi", 9), (r"gemini.*flash-lite", 6),
    (r"gemini.*flash|nemotron.*ultra|intellect", 8.5), (r"nemotron.*lightning", 6), (r"particle", 7.5),
    (r"gpt-oss-120b|deepseek|mistral-large|devstral|codestral|qwen[34]|minimax", 8), (r"mistral-medium|nemotron|step-", 7),
    (r"gpt-oss|gemma|mistral-small|qwen", 6),
]
NOT_FOR_CODE = re.compile(
    r"embed|whisper|tts|guard|moderation|orpheus|image|audio|ocr|vision|-vl|omni|robotics|live|toolcall|voxtral|"
    r"moondream|llava|transcri|translat|clip|video|detect|decision|decider|pii|gliner|cosmos|calibration|starcoder|imagen|veo|lyria|aqa|computer-use|banana", re.I
)


def family(name: str) -> str:
    """glm, gemini, qwen ... Two models of one family tend to make the same mistakes."""
    match = re.search(r"[a-z]+", name.split("/")[-1].lower())
    return match.group(0) if match else name.lower()


def strength(name: str) -> float:
    name = name.lower()
    score = next((s for pattern, s in STRENGTH if re.search(pattern, name)), 5.0)
    size = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)b(?![a-z])", name)
    if size and float(size.group(1)) < 10:
        score = min(score, 3 + float(size.group(1)) / 10 + (0.2 if "coder" in name else 0))
    version = re.search(r"(\d+(?:\.\d+)?)", name.split("/")[-1])
    return score + (min(float(version.group(1)), 10) * 0.05 if version else 0)


class Router:
    def __init__(self):
        self.providers: dict[str, Provider] = {}
        self._loaded_at = 0.0
        self._lock = asyncio.Lock()
        self._resting: dict[str, tuple[float, str]] = {}   # model or provider id -> (until, reason)
        self._strikes: dict[str, int] = {}
        self._slow_until: dict[str, float] = {}            # provider -> until when its models are asked last
        self._answer_limit: dict[str, int] = {}            # model id -> most tokens in one answer, see shorten()
        self._record: dict[str, tuple[int, int]] = {}      # model id -> (passed, tried)
        self.waiting: dict[int, tuple] = {}                # task that waits for quota -> what no model could take, see free_in()
        self._tokens: dict[str, deque] = defaultdict(deque)  # model id -> time and tokens of the calls of the last 24 hours
        self._calls: dict[str, deque] = defaultdict(deque) # model or provider id -> times of the calls of the last 24 hours

    # ---- Discover ----

    async def ready(self, force: bool = False) -> None:
        """Load the providers when that has not happened yet, or not for a while."""
        async with self._lock:
            if self.providers and not force and time.monotonic() - self._loaded_at < REFRESH_SECONDS:
                return
            stored = await self._stored_keys()
            allowed = {p.strip().lower() for p in os.environ.get("LLM_PROVIDERS", "").split(",") if p.strip()}
            found = [p for p in _providers() if not allowed or p.name in allowed]
            for p in found:
                # What somebody saved on the Keys page counts first. Otherwise an old key in the server settings would silently win.
                p.key = stored.get(p.name) or next((os.environ[e].strip() for e in p.key_envs if os.environ.get(e, "").strip()), "")
                if p.name in self.providers and self.providers[p.name].key != p.key:
                    self._resting.pop(p.name, None)     # the old key was refused, the new one was not tried yet
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), headers=key_check.WHO) as session:
                await asyncio.gather(*(self._discover(session, p) for p in found))
            self.providers = {p.name: p for p in found}
            await self._load_record()
            self._loaded_at = time.monotonic()
            for p in found:
                print(f"Router: {p.label}: {len(p.models)} usable models. {p.problem}".rstrip())

    async def _stored_keys(self) -> dict[str, str]:
        """Keys that were added on the Keys page. The tool name has to be the provider's name."""
        from core.encryption import decrypt_key
        async with transaction() as c:
            rows = await c.fetch(
                "SELECT lower(tool_name) AS name, api_key FROM api_credentials "
                "WHERE tool_type = 'api_based' ORDER BY user_id = 'owner', sequence_order DESC, id DESC"     # the last one counts: what the Keys page shows
            )
        keys = {}
        for row in rows:
            name = {"google": "gemini", "google gemini": "gemini"}.get(row["name"], row["name"])
            if name in {p.name for p in _providers()} - {"ollama"}:
                try:
                    keys[name] = key_check.clean(decrypt_key(row["api_key"]))
                except Exception:
                    print(f"Router: the stored {name} key cannot be decrypted. Was ENCRYPTION_KEY changed?")
        return keys

    async def _discover(self, session: aiohttp.ClientSession, p: Provider) -> None:
        pinned = [os.environ[e].strip() for e in p.pin_envs if os.environ.get(e, "").strip()]
        pinned = [re.sub(rf"^{p.name}/", "", name) for name in pinned]
        if p.name == "ollama":
            await self._discover_ollama(session, p, pinned)
            return
        if not p.key:
            p.problem = "No key."
            return
        try:
            p.models = [m for m in await self._list_models(session, p) if not NOT_FOR_CODE.search(m.name)]
        except Exception as e:
            p.problem = f"Could not load the model list: {e or type(e).__name__}"
            p.models = [Model(p.name, name) for name in pinned]
            return
        for name in pinned:
            if name not in {m.name for m in p.models}:
                print(f"Router: {p.label} does not offer '{name}' any more. Using the models it has now.")
        if not p.models:
            p.problem = "It offers no free text model right now."

    async def _discover_ollama(self, session, p: Provider, pinned: list[str]) -> None:
        url = os.environ.get("PRIMARY_PM_URL", "").strip()
        if not url:
            p.problem = "PRIMARY_PM_URL is not set."
            return
        p.key = "local"
        context = int(os.environ.get("LOCAL_CONTEXT_TOKENS", "16384"))
        p.base_url = re.sub(r"/(v1/?)?$", "", url)
        try:
            async with session.get(f"{p.base_url}/api/tags") as resp:
                installed = [m["name"] for m in (await resp.json())["models"] if usable_local_model(m)]
        except Exception:
            p.problem = f"Ollama does not answer at {re.sub(r'//[^/@]*@', '//', p.base_url)}."       # there can be a password in the address
            return
        p.models = [Model(p.name, name, context) for name in installed]
        if not p.models:
            p.problem = "No model that can write code is installed. Run: ollama pull qwen2.5-coder:7b"

    async def _list_models(self, session, p: Provider) -> list[Model]:
        url = f"{p.base_url}/models{'?pageSize=200' if p.name == 'gemini' else ''}"
        async with session.get(url, headers={} if p.name == "openrouter" else chat.sign(p.name, p.key)) as resp:      # OpenRouter's list is public
            if resp.status in (400, 401, 403):
                text = await resp.text()
                what = "it turns this server away before it looks at the key" if key_check.verdict(p.name, resp.status, text) == "blocked" else "the key was refused"
                raise RuntimeError(f"{what} ({key_check.words(resp.status, text, p.key)}).")
            if p.name in KNOWN_FREE:
                return KNOWN_FREE[p.name]                   # the list was only asked for to see whether the key is accepted
            if resp.status != 200:
                raise RuntimeError(f"error {resp.status}.")
            data = await resp.json()
        return parse_model_list(p.name, data)

    async def _load_record(self) -> None:
        async with transaction() as c:
            rows = await c.fetch(
                "SELECT provider || '/' || model AS id, COUNT(*) FILTER (WHERE outcome = 'passed') AS passed, "
                "COUNT(*) AS tried FROM llm_calls WHERE outcome IS NOT NULL "
                "AND created_at > NOW() - INTERVAL '60 days' GROUP BY 1"
            )
            calls = await c.fetch(
                "SELECT provider, model, EXTRACT(EPOCH FROM NOW() - created_at)::float AS age, prompt_tokens + completion_tokens AS tokens FROM llm_calls "
                "WHERE created_at > NOW() - INTERVAL '24 hours' ORDER BY created_at"
            )
        self._record = {r["id"]: (r["passed"], r["tried"]) for r in rows}
        self._calls.clear()
        self._tokens.clear()
        for r in calls:
            at = time.monotonic() - r["age"]
            self._note_call(r["provider"], f"{r['provider']}/{r['model']}", at)
            self._tokens[f"{r['provider']}/{r['model']}"].append((at, r["tokens"] or 0))

    # ---- Rank and route ----

    def guess(self, model: Model) -> float:
        guess = strength(model.name)
        return min(guess, 4.1) if model.provider == "ollama" else guess      # "llama3.1:latest" does not say that it is a small one

    def is_tiny(self, model: Model) -> bool:
        """Under about 10 billion parameters. Good enough to find a file, not to judge a change."""
        return self.guess(model) < 5

    def score(self, model: Model) -> float:
        """The guess about the family, moved up or down by up to 4 points as results come in."""
        passed, tried = self._record.get(model.id, (0, 0))
        measured = ((passed + 1) / (tried + 2) - 0.5) * 8 * min(1.0, tried / 8)
        return self.guess(model) + measured

    def _note_call(self, provider: str, model_id: str, at: float) -> None:
        for key in (provider, model_id):
            self._calls[key].append(at)

    def started(self, model: Model) -> None:
        self._note_call(model.provider, model.id, time.monotonic())

    def spent(self, model: Model, tokens: int) -> None:
        self._tokens[model.id].append((time.monotonic(), tokens))

    def tokens_today(self, model: Model) -> tuple[int, int]:
        """Tokens in the last 24 hours, and how many are free. Often these run out long before the requests do."""
        provider = self.providers.get(model.provider)
        if provider is None or not provider.daily_tokens:
            return 0, 0
        spent = self._tokens[model.id]
        while spent and spent[0][0] < time.monotonic() - 86_400:
            spent.popleft()
        return sum(tokens for _, tokens in spent), provider.daily_tokens

    def used_today(self, model: Model) -> tuple[int, int]:
        """Requests in the last 24 hours, and how many are free. For a shared quota, those of the whole provider."""
        provider = self.providers.get(model.provider)
        if provider is None or provider.name == "ollama":
            return 0, 0
        calls = self._calls[model.provider if provider.shared else model.id]
        while calls and calls[0] < time.monotonic() - 86_400:
            calls.popleft()
        return len(calls), provider.daily

    def pressure(self, model: Model) -> float:
        """Points a model loses because of recent use. This is what spreads the work over all providers."""
        used, daily = self.used_today(model)
        if not daily:
            return 0.0
        tokens, free = self.tokens_today(model)
        share = max(used / daily, tokens / free if free else 0)
        minute = sum(1 for at in list(self._calls[model.id])[-20:] if at > time.monotonic() - 60)
        return 4 * min(1.5, share) + 0.4 * minute

    def limit(self, model: Model) -> int:
        provider = self.providers.get(model.provider)
        cap = provider.request_limit if provider else 0
        return min(model.context, cap) if cap else model.context

    def rests_for(self, model: Model) -> float:
        """Seconds until a model may be asked again, 0 for right now."""
        return max(0.0, *(self._resting.get(k, (0, ""))[0] - time.monotonic() for k in (model.id, model.provider)))

    def is_resting(self, model: Model) -> bool:
        return self.rests_for(model) > 0

    def answer_limit(self, model: Model) -> int:
        """Most tokens that one answer of this model may have."""
        return min(self.limit(model), self._answer_limit.get(model.id, self.limit(model)))

    def shorten(self, model: Model, tokens: int) -> bool:
        """The provider allows shorter answers than we thought. It says so only when it refuses one. False when that was known."""
        known, self._answer_limit[model.id] = self.answer_limit(model), tokens
        return tokens < known

    def _able(self, tokens: int, avoid_family: str, tiny: bool, answer: int = 0) -> list[Model]:
        """Models that could take such a request, resting or not. Without `tiny`, the smallest only count when the team has no others."""
        models = [m for p in self.providers.values() for m in p.models
                  if self.limit(m) >= tokens and self.answer_limit(m) >= answer and m.family != avoid_family]
        return models if tiny else [m for m in models if not self.is_tiny(m)] or models

    def candidates(self, tokens: int = 0, light: bool = False, avoid_family: str = "",
                   last: tuple[str, ...] = (), role: str = "", tiny: bool = True, answer: int = 0) -> list[Model]:
        """Models that can take a request of this size, best first.

        tokens: prompt and answer together. answer: the part of it that the answer needs.
        light: small jobs go to small models, so the strong ones keep their quota for writing code.
        avoid_family: the reviewer must not share the writer's blind spots.
        last: models that already failed at this task come after all others.
        """
        models = [m for m in self._able(tokens, avoid_family, tiny, answer) if not self.is_resting(m)]
        likes = ROLES[role].likes if role in ROLES else ()

        def order(m: Model):
            fit = -abs(self.score(m) - 6.3) if light else self.score(m)
            slow = self._slow_until.get(m.provider, 0) > time.monotonic()
            return (m.id in last, slow, -(fit + (1.2 if m.family in likes else 0) - self.pressure(m)), m.id)
        return sorted(models, key=order)

    def prompt_budget(self) -> int:
        """The largest prompt, in tokens, that the best models can take. A third stays free for the answer."""
        best = self.candidates()[:3]
        return max((self.limit(m) for m in best), default=8000) * 2 // 3

    def rest(self, key: str, seconds: float, reason: str) -> None:
        self._resting[key] = (time.monotonic() + seconds, reason)

    def key_was_tested(self, name: str, kind: str) -> None:
        """Somebody had the key of a provider tested, see key_check.ask."""
        if kind == "wrong":
            self.rest(name, 3600, KEY_REFUSED)
        elif kind == "unpaid":
            self.rest(name, 24 * 3600, UNPAID)
        elif kind == "good":
            self._resting.pop(name, None)

    def succeeded(self, model: Model) -> None:
        self._strikes.pop(model.id, None)
        self._slow_until.pop(model.provider, None)

    def failed(self, model: Model, status: int, message: str, retry_after: Optional[float]) -> None:
        """Decide how long a model stays out after an error."""
        self._strikes[model.id] = strikes = self._strikes.get(model.id, 0) + 1
        if status == 408 or "timed out" in message.lower() or "timeout" in message.lower():
            # An overloaded provider lets every request hang, whichever model it is for. Waiting costs more than a limit.
            self.rest(model.id, min(3600, 900 * strikes), "It did not answer in time")
            self._slow_until[model.provider] = time.monotonic() + 900
            return
        if status == 429 and (re.search(r"limit: 0(?![.\d])", message) or key_check.NO_MONEY.search(message)):
            self.rest(model.id, 24 * 3600, "The free plan does not include this model")
        elif status == 429:
            whole_account = "free-models-per" in message   # OpenRouter's limit for all free models together
            wait = retry_after or min(3600, 60 * 2 ** (strikes - 1))
            self.rest(model.provider if whole_account else model.id, wait, "Rate limit reached")
        elif status == 401:
            self.rest(model.provider, 3600, KEY_REFUSED)
        elif status == 402 or key_check.PAYMENT.search(message):
            self.rest(model.provider, 24 * 3600, UNPAID)        # the same for every model, so the others need not be asked
        elif status == 403:
            self.rest(model.id, 3600, "The provider refused the request")
        elif status == 404 or "unknown model" in message.lower():     # Z.ai says 400 to that
            self.rest(model.id, 12 * 3600, "The model is not available")
        elif status != 413:   # 413 only means that this one prompt was too long
            self.rest(model.id, min(1800, 60 * strikes), "The last request failed")

    def next_free_in(self) -> Optional[float]:
        """Seconds until the next resting model is back, or None when nothing is resting."""
        now = time.monotonic()
        waits = [until - now for until, _ in self._resting.values() if until > now]
        return min(waits) if waits else None

    def free_in(self, tokens: int = 0, avoid_family: str = "", tiny: bool = True, answer: int = 0) -> Optional[float]:
        """Seconds until a model can take such a request, 0 for right now. None when there is no model for it at all."""
        return min(map(self.rests_for, self._able(tokens, avoid_family, tiny, answer)), default=None)

    def can_go_on(self, task_id: int) -> bool:
        """Is there quota now for what this task waited for? After a restart nobody knows, so it is tried."""
        if task_id in self.waiting and self.free_in(*self.waiting[task_id]):
            return False
        self.waiting.pop(task_id, None)
        return True

    async def rate(self, call_id: Optional[int], model_id: str, outcome: str) -> None:
        """Remember what became of the code a model wrote."""
        passed, tried = self._record.get(model_id, (0, 0))
        self._record[model_id] = (passed + (outcome == "passed"), tried + 1)
        if call_id:
            async with transaction() as c:
                await c.execute("UPDATE llm_calls SET outcome = $1 WHERE id = $2", outcome, call_id)

    def overview(self) -> list[dict]:
        now = time.monotonic()
        result = []
        for p in self.providers.values():
            models = []
            for m in sorted(p.models, key=self.score, reverse=True):
                until, reason = max(self._resting.get(m.id, (0, "")), self._resting.get(p.name, (0, "")))
                passed, tried = self._record.get(m.id, (0, 0))
                (used, daily), (tokens, free_tokens) = self.used_today(m), self.tokens_today(m)
                models.append({
                    "used_today": used, "daily": daily, "tokens_today": tokens, "daily_tokens": free_tokens,
                    "name": m.name, "family": m.family, "score": round(self.score(m), 1), "limit": self.limit(m),
                    "passed": passed, "tried": tried, "rests_for": max(0, round(until - now)), "reason": reason if until > now else "",
                })
            until, reason = self._resting.get(p.name, (0, ""))
            problem = p.problem or (f"{reason}." if reason in (KEY_REFUSED, UNPAID) and until > now else "")
            result.append({"name": p.name, "label": p.label, "has_key": bool(p.key), "problem": problem, "signup": p.signup, "models": models})
        return result


def usable_local_model(m: dict) -> bool:
    """Big enough to follow instructions, small enough for a home computer (LOCAL_MODEL_MAX_GB)."""
    if re.search(r"-r1|qwq|thinking", m["name"].lower()):
        return False    # they think for minutes per answer on a home graphics card, and cannot be told not to
    size = (m.get("size") or 0) / 1e9
    return 1.8 <= size <= float(os.environ.get("LOCAL_MODEL_MAX_GB", "6")) and not NOT_FOR_CODE.search(m["name"])


def parse_model_list(provider: str, data: dict) -> list[Model]:
    if provider == "gemini":
        return [
            Model("gemini", m["name"].removeprefix("models/"), m.get("inputTokenLimit") or 32_000)
            for m in data.get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", []) and m["name"].startswith("models/gemini")
            # Only what is free in Google's price list (January 2027). Carbon, Neon and Pro are not, and a key with billing would pay for them.
            and re.search(r"flash|hydrogen|helium", m["name"])
            # These are second names for models that are in the list anyway.
            and not re.search(r"-pro\b|-latest$|customtools|gemini-2\.5-flash$", m["name"])
        ]
    models = []
    for m in data.get("data", []):
        if provider == "openrouter" and (not m["id"].endswith(":free") or m["id"].startswith("~")):
            continue   # never a paid model, and no aliases of models that are in the list anyway
        if provider == "mistral" and not (m.get("capabilities") or {}).get("completion_chat", True):
            continue
        context = m.get("context_length") or m.get("context_window") or m.get("max_context_length") or 32_000
        models.append(Model(provider, m["id"], context, m.get("created") or 0))
    return models


router = Router()

import asyncio

import pytest

from core import chat, pm_llm, router as router_module
from core.router import Model, Router, family, parse_model_list, strength

STRONG, SMALL, OTHER = Model("nvidia", "z-ai/glm-5", 100_000), Model("groq", "openai/gpt-oss-20b", 100_000), Model("gemini", "gemini-3.8-flash", 100_000)


def make(*models, monkeypatch=None, **caps):
    r = Router()
    for name in {m.provider for m in models}:
        r.providers[name] = router_module.Provider(
            name, name, (), (), "", request_limit=caps.get(name, 0), key="k", base_url="http://x", models=[m for m in models if m.provider == name])
    r._loaded_at = float("inf")
    if monkeypatch:
        monkeypatch.setattr(pm_llm, "router", r)
    return r


def test_strong_models_write_and_small_ones_help():
    r = make(STRONG, SMALL, OTHER)
    assert r.candidates()[0] == STRONG
    assert r.candidates(light=True)[0] == SMALL


def test_a_reviewer_comes_from_another_family():
    twin = Model("sambanova", "GLM-5.3")
    assert [m for m in make(STRONG, twin, OTHER).candidates(avoid_family="glm")] == [OTHER]
    assert family("nvidia/nemotron-3-ultra") == "nemotron" and family("qwen2.5-coder:7b") == "qwen"


def test_a_long_prompt_skips_models_that_cannot_take_it():
    r = make(STRONG, SMALL, groq=8000)
    assert r.candidates(tokens=20_000) == [STRONG]
    assert SMALL in r.candidates(tokens=5000)


def test_results_change_the_order():
    r = make(STRONG, OTHER)
    r._record = {STRONG.id: (0, 10), OTHER.id: (9, 10)}
    assert r.candidates()[0] == OTHER


def test_a_model_that_failed_at_this_task_goes_last():
    assert make(STRONG, OTHER, SMALL).candidates(last=(STRONG.id,))[-1] == STRONG


def test_small_sizes_are_not_taken_for_strong_models():
    assert strength("qwen2.5-coder:7b") < strength("qwen3.8-27b") < strength("glm-5.3")


def test_only_free_text_models_are_used():
    data = {"data": [
        {"id": "a/glm-5:free", "context_length": 9}, {"id": "a/glm-5", "context_length": 9}, {"id": "~a/latest:free"},
    ]}
    assert parse_model_list("openrouter", data) == [Model("openrouter", "a/glm-5:free", 9)]
    gemini = {"models": [
        {"name": "models/gemini-3-flash", "inputTokenLimit": 5, "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-3.1-pro-preview", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-helium", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-4-carbon", "supportedGenerationMethods": ["generateContent"]},          # costs money
        {"name": "models/gemini-5-new", "supportedGenerationMethods": ["generateContent"]},             # nobody knows yet
        {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},         # answers as 3.5 Flash-Lite since December 2026
        {"name": "models/embedding-1", "supportedGenerationMethods": ["embedContent"]},
    ]}
    assert parse_model_list("gemini", gemini) == [Model("gemini", "gemini-3-flash", 5), Model("gemini", "gemini-helium")]
    order = ["gemini-helium", "z-ai/glm-5.3:free", "gemini-4-hydrogen", "gemini-3.8-flash", "glm-4.7-flash", "gemini-3.5-flash-lite", "never-heard-of-it"]
    assert sorted(reversed(order), key=router_module.strength, reverse=True) == order
    assert router_module.NOT_FOR_CODE.search("nvidia/nemotron-3.5-embed-8b") and not router_module.NOT_FOR_CODE.search("nvidia/nemotron-3.5-lightning-30b-a3b")


def answer(text, ended=""):
    return chat.Answer(text, ended, prompt_tokens=10, completion_tokens=5)


class Error(Exception):
    def __init__(self, status, text=""):
        super().__init__(text)
        self.status_code = status


@pytest.mark.asyncio
async def test_a_failing_model_rests_and_the_next_one_answers(db_conn, monkeypatch):
    r, asked = make(STRONG, OTHER, monkeypatch=monkeypatch), []

    async def completion(model, **options):
        asked.append(model)
        if "glm" in model:
            raise Error(429, "Please try again in 2m30.5s")
        return answer("hello")

    monkeypatch.setattr(chat, "complete", completion)
    messages = [{"role": "user", "content": "hi"}]
    assert (await pm_llm.call_llm(messages, "head")).text == "hello"
    assert (await pm_llm.call_llm(messages, "head")).model == OTHER
    assert asked == ["z-ai/glm-5", "gemini-3.8-flash", "gemini-3.8-flash"]
    assert 140 < r.next_free_in() < 151
    rows = await db_conn.fetch("SELECT provider, ok, prompt_tokens FROM llm_calls ORDER BY id")
    assert [tuple(x) for x in rows] == [("nvidia", False, 0), ("gemini", True, 10), ("gemini", True, 10)]


@pytest.mark.asyncio
async def test_when_nothing_is_left_the_error_says_whether_waiting_helps(monkeypatch):
    make(STRONG, monkeypatch=monkeypatch)

    async def completion(**options):
        raise Error(429)

    monkeypatch.setattr(chat, "complete", completion)
    for _ in range(2):   # the second time the model is resting and is not even asked
        with pytest.raises(pm_llm.NoModelAvailable) as e:
            await pm_llm.call_llm([{"role": "user", "content": "hi"}], "head")
        assert e.value.temporary
    make(monkeypatch=monkeypatch)
    with pytest.raises(pm_llm.NoModelAvailable) as e:
        await pm_llm.call_llm([{"role": "user", "content": "hi"}], "head")
    assert not e.value.temporary


@pytest.mark.asyncio
async def test_a_limit_per_minute_is_waited_for_and_a_long_one_is_not(monkeypatch):
    make(STRONG, monkeypatch=monkeypatch)
    monkeypatch.setattr(pm_llm, "SHORT_WAIT_SECONDS", 5)
    messages, waits = [{"role": "user", "content": "hi"}], ["0.1s", "0.1s"]

    async def completion(**options):
        if waits:
            raise Error(429, f"Please try again in {waits.pop()}")
        return answer("hello")

    monkeypatch.setattr(chat, "complete", completion)
    assert (await pm_llm.call_llm(messages, "head")).text == "hello" and waits == []
    waits.append("10m")
    with pytest.raises(pm_llm.NoModelAvailable) as e:
        await asyncio.wait_for(pm_llm.call_llm(messages, "head"), 5)
    assert e.value.temporary and e.value.request[0] >= pm_llm.ANSWER_TOKENS


TOO_LARGE = "Request too large for model `x` in organization `y` service tier `on_demand` on "


@pytest.mark.asyncio
async def test_a_model_that_may_only_write_little_gets_the_short_jobs(db_conn, monkeypatch):
    """Groq's free plan allows one model 1,000 answer tokens a minute. The team kept asking for more, and finished work waited for its review forever."""
    talker, writer = Model("groq", "qwen/qwen3.8-27b", 100_000), Model("groq", "openai/gpt-oss-120b", 100_000)
    asked, messages = [], [{"role": "user", "content": "hi"}]

    async def completion(model, max_tokens, **options):
        asked.append((model.split("/")[-1], max_tokens))
        if "qwen" in model and max_tokens > 1000:
            raise Error(413, TOO_LARGE + "output tokens per minute (OTPM): Limit 1000, Requested 3098. Reduce max_tokens and try again.")
        return answer("fine")

    async def who(role, avoid_family=""):
        asked.clear()
        return (await pm_llm.call_llm(messages, role, avoid_family=avoid_family)).model

    monkeypatch.setattr(chat, "complete", completion)
    r = make(talker, writer, monkeypatch=monkeypatch, groq=8000)
    assert await who("reviewer", "gpt") == talker and asked == [("qwen3.8-27b", 7700), ("qwen3.8-27b", 1000)]      # at once, without a pause
    assert r.used_today(talker)[0] == 2                                                                            # both count towards the quota
    assert await who("reviewer", "gpt") == talker and asked == [("qwen3.8-27b", 1000)]
    assert await who("backend") == writer and asked == [("gpt-oss-120b", 7700)]                                    # code needs more room
    # When a developer finds out, the model stays free for the review.
    r = make(talker, writer, monkeypatch=monkeypatch, groq=8000)
    assert await who("backend") == writer and [name for name, _ in asked] == ["qwen3.8-27b", "gpt-oss-120b"]
    assert not r.is_resting(talker) and await who("reviewer", "gpt") == talker and asked == [("qwen3.8-27b", 1000)]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["", "```python app.py\nx ="])
async def test_a_model_that_thought_until_the_end_is_asked_to_think_less(db_conn, monkeypatch, first):
    writer, asked = Model("groq", "openai/gpt-oss-120b", 100_000), []

    async def completion(**options):
        asked.append(options.get("reasoning_effort"))
        return answer("done", "stop") if asked[-1] else answer(first, "length")

    r = make(writer, monkeypatch=monkeypatch)
    monkeypatch.setattr(chat, "complete", completion)
    reply = await pm_llm.call_llm([{"role": "user", "content": "hi"}], "backend")
    assert (reply.text, reply.finished) == ("done", True) and asked == [None, "low"]
    assert not r.is_resting(writer) and r.used_today(writer)[0] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["openai/gpt-oss-20b", "qwen/qwen3.8-27b"])
async def test_a_model_that_calls_a_tool_is_told_that_there_is_none(db_conn, monkeypatch, name):
    writer, asked = Model("groq", name, 100_000), []

    async def completion(**options):
        asked.append(options["messages"])
        if len(asked) == 1:
            raise Error(400, "Tool choice is none, but model called a tool")
        return answer("done")

    r = make(writer, monkeypatch=monkeypatch)
    monkeypatch.setattr(chat, "complete", completion)
    assert (await pm_llm.call_llm([{"role": "user", "content": "hi"}], "backend")).text == "done"
    assert "no tools" in asked[1][-1]["content"] and len(asked[0]) == 1 and not r.is_resting(writer)


@pytest.mark.asyncio
async def test_a_second_failure_counts_once(db_conn, monkeypatch):
    writer, asked, failures = Model("groq", "openai/gpt-oss-120b", 100_000), [], []

    async def completion(**options):
        asked.append(options)
        return answer("", "length")

    r = make(writer, monkeypatch=monkeypatch)
    monkeypatch.setattr(r, "failed", lambda model, *rest: failures.append(model))
    monkeypatch.setattr(chat, "complete", completion)
    with pytest.raises(pm_llm.NoModelAvailable):
        await pm_llm.call_llm([{"role": "user", "content": "hi"}], "backend")
    assert len(asked) == 2 and failures == [writer]


@pytest.mark.asyncio
async def test_a_request_that_can_never_fit_is_not_waited_for(monkeypatch):
    asked = []

    async def completion(**options):
        asked.append(options)
        raise Error(413, TOO_LARGE + "tokens per minute (TPM): Limit 8000, Requested 9000, please reduce your message size and try again.")

    r = make(STRONG, monkeypatch=monkeypatch)
    monkeypatch.setattr(chat, "complete", completion)
    with pytest.raises(pm_llm.NoModelAvailable, match="too large") as e:
        await pm_llm.call_llm([{"role": "user", "content": "hi"}], "backend")
    assert not e.value.temporary and len(asked) == 1 and not r.is_resting(STRONG)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason,finished", [("stop", True), ("length", False), ("", False)])
async def test_an_answer_says_whether_it_was_cut_off(monkeypatch, reason, finished):
    make(STRONG, monkeypatch=monkeypatch)

    async def completion(**options):
        return answer("hello", reason)

    monkeypatch.setattr(chat, "complete", completion)
    assert (await pm_llm.call_llm([{"role": "user", "content": "hi"}], "backend")).finished == finished


@pytest.mark.asyncio
async def test_a_refused_key_is_named_and_not_waited_for(monkeypatch):
    make(STRONG, monkeypatch=monkeypatch)

    async def completion(**options):
        raise Error(401, "This key is not valid")

    monkeypatch.setattr(chat, "complete", completion)
    with pytest.raises(pm_llm.NoModelAvailable, match="This key is not valid") as e:
        await pm_llm.call_llm([{"role": "user", "content": "hi"}], "backend")
    assert not e.value.temporary


@pytest.mark.asyncio
async def test_the_smallest_models_never_judge_while_the_team_has_better_ones(monkeypatch):
    tiny = Model("groq", "allam-2-7b", 100_000)
    r = make(STRONG, tiny, monkeypatch=monkeypatch)
    monkeypatch.setattr(pm_llm, "SHORT_WAIT_SECONDS", 5)

    async def completion(**options):
        return answer("fine")

    monkeypatch.setattr(chat, "complete", completion)

    async def who(role, **options):
        return (await pm_llm.call_llm([{"role": "user", "content": "hi"}], role, **options)).model

    r.rest(STRONG.id, 0.1, "limit")
    assert await who("scout", light=True) == tiny and await who("backend") == STRONG      # a moment is worth waiting for
    r.rest(STRONG.id, 600, "limit")
    assert await who("backend") == tiny                                                   # its tests and its review still follow
    with pytest.raises(pm_llm.NoModelAvailable, match="strong enough") as e:
        await who("reviewer")
    r.waiting[1] = e.value.request
    assert e.value.temporary and not r.can_go_on(1) and 590 < r.free_in(*e.value.request) <= 600
    make(tiny, monkeypatch=monkeypatch)
    assert await who("reviewer") == tiny                                                  # somebody has to do it


def test_when_a_model_is_free_for_a_request():
    r = make(STRONG, OTHER)
    assert r.free_in() == 0 and r.free_in(10 ** 9) is None
    r.rest(STRONG.id, 100, "limit")
    assert r.free_in() == 0 and 90 < r.free_in(avoid_family=OTHER.family) <= 100
    r.waiting = {1: (0, OTHER.family, True), 2: (0, "", True)}
    assert [r.can_go_on(n) for n in (1, 2, 3)] == [False, True, True] and list(r.waiting) == [1]
    r.rest(STRONG.provider, 300, "key")          # whichever is longer counts
    assert 290 < r.free_in(avoid_family=OTHER.family) <= 300


def test_the_reason_of_a_refusal_is_not_cut_off():
    text = '{"error":{"message":"%soutput tokens per minute (OTPM): Limit 1000, Requested 3098.","type":"tokens"}}\n'
    assert pm_llm.said(text % TOO_LARGE) == "Request too large for model `x` on output tokens per minute (OTPM): Limit 1000, Requested 3098."
    assert pm_llm.said("Connection refused") == "Connection refused" and len(pm_llm.said("x" * 900)) == 300


def test_wait_times_are_read_from_messages():
    assert pm_llm.retry_after(Error(429, "Please try again in 7m12s.")) == 432
    assert pm_llm.retry_after(Error(429, "Please retry in 34.5s")) == 34.5
    assert pm_llm.retry_after(Error(429, '"retryDelay": "20s"')) == 20
    assert pm_llm.retry_after(Error(429, "slow down")) is None


def test_one_refused_key_rests_the_whole_provider():
    twin = Model("nvidia", "moonshotai/kimi-k3")
    r = make(STRONG, twin, OTHER)
    r.failed(STRONG, 401, "", None)
    assert r.candidates() == [OTHER]
    r = make(STRONG, OTHER)
    r.failed(STRONG, 413, "", None)
    assert r.candidates()[0] == STRONG


def test_a_provider_that_hangs_is_asked_last_for_a_while():
    twin = Model("nvidia", "moonshotai/kimi-k3")
    r = make(STRONG, twin, OTHER)
    r.failed(STRONG, 408, "No answer within 90 seconds.", None)
    assert r.candidates() == [OTHER, twin]
    r.succeeded(twin)
    assert r.candidates()[0] == twin


def test_work_is_spread_over_the_providers():
    models = [Model(p, n, 100_000) for p, n in (("nvidia", "glm-5"), ("gemini", "gemini-3.8-flash"), ("groq", "gpt-oss-120b"), ("mistral", "devstral-2"))]
    r, used = make(*models), []
    for role in ("head", "frontend", "backend", "database", "reviewer", "analyst", "fixer", "cloud") * 5:
        model = r.candidates(role=role)[0]
        r.started(model)
        used.append(model.provider)
    assert {p for p in used} == {"nvidia", "gemini", "groq", "mistral"}
    assert max(map(used.count, set(used))) <= 18


def test_the_tokens_of_a_day_count_as_well():
    """Groq stops gpt-oss-120b after 200,000 tokens, when half of its requests are still left."""
    r = make(STRONG, OTHER)
    r.providers["nvidia"].daily, r.providers["nvidia"].daily_tokens = 100, 200_000
    before = r.score(STRONG) - r.pressure(STRONG)
    r._note_call("nvidia", STRONG.id, __import__("time").monotonic() - 3600)
    r.spent(STRONG, 150_000)
    assert r.score(STRONG) - r.pressure(STRONG) == before - 3 and r.tokens_today(OTHER) == (0, 0)
    r._tokens[STRONG.id][0] = (__import__("time").monotonic() - 90_000, 150_000)
    assert r.tokens_today(STRONG) == (0, 200_000)
    assert [m["daily_tokens"] for p in r.overview() if p["name"] == "nvidia" for m in p["models"]] == [200_000]


def test_a_small_daily_quota_is_saved():
    r = make(STRONG, OTHER)
    r.providers["nvidia"].daily = 20
    before = r.score(STRONG) - r.pressure(STRONG)
    for _ in range(10):
        r._note_call("nvidia", STRONG.id, __import__("time").monotonic() - 3600)
    assert r.used_today(STRONG) == (10, 20) and r.score(STRONG) - r.pressure(STRONG) == before - 2


def test_every_task_finds_a_specialist():
    from core import team
    assert [team.developer_for(c) for c in ("db", "UI", "infra", "testing", "docs", "whatever")] == ["database", "frontend", "cloud", "tester", "docs", "general"]
    assert team.title("backend", True) == "Junior backend developer" and team.title("fixer", False) == "Bug fixer"


def test_local_models_that_can_write_code():
    installed = [("qwen2.5-coder:7b", 4.7), ("llama3.1:latest", 4.9), ("llama3.2:1b", 1.3), ("moondream:latest", 1.9), ("big:70b", 40), ("deepseek-r1:8b", 5.2), ("nomic-embed-text", 2)]
    assert [n for n, gb in installed if router_module.usable_local_model({"name": n, "size": gb * 1e9})] == ["qwen2.5-coder:7b", "llama3.1:latest"]


@pytest.mark.parametrize("status,message,hours,reason", [
    (429, "Quota exceeded for metric: free_tier_requests, limit: 0, model: x", 24, "The free plan does not include this model"),
    (429, '{"error":{"code":"1113","message":"Insufficient balance or no resource package. Please recharge."}}', 24, "The free plan does not include this model"),
    (400, '{"error":{"code":"1211","message":"Unknown Model, please check the model code."}}', 12, "The model is not available"),
    (404, "", 12, "The model is not available")])
def test_a_model_that_will_not_answer_today_rests_for_long(status, message, hours, reason):
    """The other models of its provider go on, because this says nothing about them."""
    twin = Model(STRONG.provider, "deepseek-4", 100_000)
    r = make(STRONG, twin, OTHER)
    r.failed(STRONG, status, message, 5)
    assert STRONG not in r.candidates() and {twin, OTHER} == set(r.candidates()) and hours * 3600 - 9 < r.next_free_in() <= hours * 3600
    assert [m["reason"] for p in r.overview() for m in p["models"] if m["name"] == STRONG.name] == [reason]


@pytest.mark.asyncio
async def test_after_a_failure_another_provider_is_asked(db_conn, monkeypatch):
    many = [Model("gemini", f"gemini-3.{i}-flash", 100_000) for i in range(9)]
    make(*many, SMALL, monkeypatch=monkeypatch)
    asked = []

    async def completion(model, **options):
        asked.append(model)
        if "gemini" in model:
            raise Error(503)
        return answer("hello")

    monkeypatch.setattr(chat, "complete", completion)
    assert (await pm_llm.call_llm([{"role": "user", "content": "hi"}], "head")).model == SMALL and len(asked) == 2


# ---- A second model when the first one takes long ----

def play(monkeypatch, *models, after=0.05, **behaviour):
    """Each model waits for some seconds, and then answers or fails. Returns the router and the names in the order they were asked."""
    r, asked = make(*models, monkeypatch=monkeypatch), []
    monkeypatch.setattr(pm_llm, "BACKUP_AFTER_SECONDS", after)

    async def completion(model, **options):
        name = next(n for n in behaviour if n in model)
        asked.append(name)
        seconds, result = behaviour[name]
        await asyncio.sleep(seconds)
        if isinstance(result, Exception):
            raise result
        return answer(result)

    monkeypatch.setattr(chat, "complete", completion)
    return r, asked


async def late_calls():
    await asyncio.gather(*pm_llm._late, return_exceptions=True)
    await asyncio.sleep(0)


ASK = ([{"role": "user", "content": "hi"}], "head")


async def test_a_slow_model_gets_company_and_both_calls_count(db_conn, monkeypatch):
    twin = Model("nvidia", "moonshotai/kimi-k3", 100_000)
    r, asked = play(monkeypatch, STRONG, twin, OTHER, glm=(0.6, "slow"), kimi=(0, "same provider"), gemini=(0, "fast"))
    monkeypatch.setattr(r, "candidates", lambda *a, **k: [STRONG, twin, OTHER])
    reply = await pm_llm.call_llm(*ASK)
    assert (reply.text, asked) == ("fast", ["glm", "gemini"])          # another provider, not the twin
    assert not pm_llm.at_work and len(pm_llm._late) == 1
    assert r.used_today(STRONG)[0] == r.used_today(OTHER)[0] == 1
    await late_calls()
    assert not pm_llm._late
    rows = await db_conn.fetch("SELECT provider, ok, prompt_tokens FROM llm_calls ORDER BY provider")
    assert [tuple(x) for x in rows] == [("gemini", True, 10), ("nvidia", True, 10)]   # the late one is in the log, too


async def test_a_quick_model_is_not_doubled(monkeypatch):
    _, asked = play(monkeypatch, STRONG, OTHER, after=5, glm=(0, "quick"), gemini=(0, "x"))
    assert (await pm_llm.call_llm(*ASK)).text == "quick" and asked == ["glm"]


async def test_when_the_backup_fails_the_slow_answer_still_counts(monkeypatch):
    _, asked = play(monkeypatch, STRONG, OTHER, glm=(0.4, "slow"), gemini=(0, Error(503)))
    assert (await pm_llm.call_llm(*ASK)).text == "slow" and asked == ["glm", "gemini"] and not pm_llm._late


async def test_a_time_out_of_the_late_model_is_still_noticed(monkeypatch):
    r, _ = play(monkeypatch, STRONG, OTHER, glm=(0.3, Error(408, "timed out")), gemini=(0, "fast"))
    assert (await pm_llm.call_llm(*ASK)).text == "fast"
    await late_calls()
    assert r.is_resting(STRONG)


async def test_never_more_than_two_models_at_once(monkeypatch):
    third = Model("mistral", "devstral-2", 100_000)
    r, asked = play(monkeypatch, STRONG, OTHER, third, glm=(0.5, "a"), gemini=(0.5, "b"), devstral=(0, "c"))
    monkeypatch.setattr(r, "candidates", lambda *a, **k: [STRONG, OTHER, third])
    assert (await pm_llm.call_llm(*ASK)).text in "ab" and asked == ["glm", "gemini"]
    await late_calls()


async def test_a_key_saved_on_the_page_counts_before_the_server_settings(db_pool, monkeypatch):
    from core.encryption import encrypt_key
    from db.connection import get_connection
    monkeypatch.setenv("LLM_PROVIDERS", "mistral")
    monkeypatch.setenv("MISTRAL_API_KEY", "old")
    r, tried = router_module.Router(), []

    async def listing(session, provider):
        tried.append(provider.key)
        return []
    monkeypatch.setattr(r, "_list_models", listing)
    await r.ready(force=True)
    r.failed(Model("mistral", "m"), 401, "", None)
    async with get_connection() as c:
        await c.execute("INSERT INTO api_credentials (tool_name, account_label, api_key, sequence_order, status, tool_type, user_id) "
                        "VALUES ('mistral', 'main', $1, 1, 'available', 'api_based', 'owner')", encrypt_key(" new\n"))
    await r.ready(force=True)
    assert tried == ["old", "new"]
    assert "mistral" not in r._resting, "the new key is tried at once"

"""The requests to the model providers, against a small server that plays them."""
import asyncio
import json

import aiohttp.test_utils
import pytest
from aiohttp import web

from core import chat

KEY = "invented-key-123"
ASK = [{"role": "system", "content": "You are a tester."}, {"role": "user", "content": "Say hi"}]
OPENAI = {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "hello"}}], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}


async def talk(provider="groq", reply=OPENAI, status=200, messages=ASK, seconds=5, key=KEY, model="m/1", headers=None, **options):
    """Asks the played provider. Returns its request and the answer, or what was raised."""
    seen = {}

    async def handle(request):
        seen.update(path=request.path, headers=request.headers, body=await request.json())
        if reply is None:
            await asyncio.sleep(seconds + 5)
        return web.Response(text=reply if isinstance(reply, str) else json.dumps(reply), status=status, headers=headers)

    app = web.Application()
    app.router.add_post("/{rest:.*}", handle)
    async with aiohttp.test_utils.TestServer(app) as server:
        try:
            result = await chat.complete(provider, str(server.make_url("/v1")), key, model, messages, seconds, **options)
        except chat.Refused as e:
            result = e
    return seen, result


@pytest.mark.parametrize("provider", ["groq", "openrouter", "mistral", "nvidia", "sambanova"])
async def test_most_providers_speak_like_openai(provider):
    seen, answer = await talk(provider, max_tokens=900, as_json=True, reasoning_effort="low")
    assert seen["path"] == "/v1/chat/completions" and seen["headers"]["Authorization"] == f"Bearer {KEY}"
    assert seen["body"] == {"model": "m/1", "messages": ASK, "max_tokens": 900, "response_format": {"type": "json_object"}, "reasoning_effort": "low"}
    assert answer == chat.Answer("hello", "stop", 7, 3)
    seen, _ = await talk(provider)
    assert seen["body"] == {"model": "m/1", "messages": ASK}


async def test_gemini():
    reply = {"candidates": [{"content": {"role": "model", "parts": [{"text": "a thought", "thought": True}, {"text": "hel"}, {"text": "lo"}]}, "finishReason": "MAX_TOKENS"}],
             "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3, "thoughtsTokenCount": 5}}
    more = [*ASK, {"role": "assistant", "content": "hi"}, {"role": "user", "content": "one"}, {"role": "user", "content": "two"}]
    seen, answer = await talk("gemini", reply, messages=more, model="gemini-9-flash", max_tokens=50, as_json=True)
    assert seen["path"] == "/v1/models/gemini-9-flash:generateContent" and seen["headers"]["x-goog-api-key"] == KEY and "Authorization" not in seen["headers"]
    assert seen["body"] == {
        "systemInstruction": {"parts": [{"text": "You are a tester."}]},
        "contents": [{"role": "user", "parts": [{"text": "Say hi"}]}, {"role": "model", "parts": [{"text": "hi"}]}, {"role": "user", "parts": [{"text": "one"}, {"text": "two"}]}],
        "generationConfig": {"maxOutputTokens": 50, "responseMimeType": "application/json"}}
    assert answer == chat.Answer("hello", "length", 7, 8)
    seen, answer = await talk("gemini", {"promptFeedback": {"blockReason": "OTHER"}}, messages=ASK[1:])
    assert seen["body"] == {"contents": [{"role": "user", "parts": [{"text": "Say hi"}]}]} and answer.text == ""


async def test_ollama():
    reply = {"message": {"role": "assistant", "content": "hello"}, "done_reason": "length", "prompt_eval_count": 7, "eval_count": 3}
    seen, answer = await talk("ollama", reply, context=16384, max_tokens=4096, as_json=True)
    assert seen["path"] == "/v1/api/chat" and "Authorization" not in seen["headers"]
    assert seen["body"] == {"model": "m/1", "messages": ASK, "stream": False, "format": "json", "options": {"num_ctx": 16384, "num_predict": 4096}}
    assert answer == chat.Answer("hello", "length", 7, 3)


@pytest.mark.parametrize("content,text", [
    ("<think>\n```python app.py\nno\n```\n</think>\n\nyes", "\n\nyes"), ("<think>I never stop", ""), ("x = '<think>a</think>'", "x = '<think>a</think>'"), (None, ""),
    ("We need it. Maybe:\n```python app.py\nno\n```\nGood.</think>\nyes", "\nyes"), ("Let's answer.<|think:end|>```python app.py\nyes\n```", "```python app.py\nyes\n```"),
    ("hm<|channel|>final<|message|>yes", "yes"), ("all said</think>\n ", "all said</think>\n "), ('END = "</think>"  # the sign', 'END = "</think>"  # the sign'), ("`</think>` ends it", "`</think>` ends it"),
    ([{"type": "thinking", "thinking": [{"type": "text", "text": "hm"}]}, {"type": "text", "text": "yes"}], "yes")])
async def test_thoughts_are_no_answer(content, text):
    _, answer = await talk(reply={"choices": [{"finish_reason": None, "message": {"content": content}}]})
    assert answer == chat.Answer(text)


@pytest.mark.parametrize("status,reply,expected", [
    (429, {"error": {"message": "Please try again in 7m12s."}}, 429),
    (200, {"error": {"message": "Rate limit exceeded: free-models-per-day", "code": 429}}, 429),               # OpenRouter
    (200, {"error": "something else"}, 502),
    (400, {"error": {"code": 400, "details": [{"reason": "API_KEY_INVALID"}]}}, 401),                          # Google
    (400, {"error": {"message": "The input token count (9) exceeds the maximum number of tokens allowed (5)."}}, 413),
    (429, {"error": {"message": "Request too large for model `x` on tokens per minute (TPM): Limit 8000, Requested 9000"}}, 413),
    (400, {"error": {"message": "This model's maximum context length is 4096 tokens."}}, 413),
    (403, "<html><style>a{}</style><h1>Attention Required!</h1> blocked</html>", 403),
    (200, "<html>Please sign in to this wifi</html>", 400),
    (500, [{"error": "no"}], 500),
])
async def test_a_refusal_says_what_kind_it_is(status, reply, expected):
    _, error = await talk(status=status, reply=reply)
    assert isinstance(error, chat.Refused) and error.status_code == expected and "<" not in str(error)


async def test_a_refusal_keeps_the_waiting_time_and_hides_the_key():
    _, error = await talk(status=429, reply={"error": {"message": f"slow down, {KEY}"}}, headers={"Retry-After": "12"})
    assert error.wait == "12" and KEY not in str(error) and "slow down" in str(error)
    from core.pm_llm import retry_after
    assert retry_after(error) == 12


async def test_nobody_waits_forever():
    _, error = await talk(reply=None, seconds=0.2)
    assert error.status_code == 408 and str(error) == "No answer within 0 seconds."
    with pytest.raises(chat.Refused) as e:
        await chat.complete("groq", "http://127.0.0.1:9", KEY, "m", ASK, 5)
    assert e.value.status_code == 503


async def test_a_model_without_a_json_mode_is_asked_again(monkeypatch):
    from core import pm_llm
    from core.router import Model, Provider
    monkeypatch.setitem(pm_llm.router.providers, "nvidia", Provider("nvidia", "NVIDIA", (), (), "", key=KEY, base_url="http://x"))
    asked = []

    async def complete(as_json=False, **options):
        asked.append(as_json)
        if as_json:
            raise chat.Refused(answers.pop(0), "no")
        return chat.Answer("{}")

    monkeypatch.setattr(chat, "complete", complete)
    answers = [400, 413]
    assert (await pm_llm._complete(Model("nvidia", "m"), ASK, True, 10)).text == "{}" and asked == [True, False]
    with pytest.raises(chat.Refused):                       # a prompt that is too long does not get shorter
        await pm_llm._complete(Model("nvidia", "m"), ASK, True, 10)
    assert asked == [True, False, True]

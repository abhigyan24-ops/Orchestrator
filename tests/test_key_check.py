"""A key is tested before it is saved, and the page says what is wrong. The providers are played by a small server of our own."""
import asyncio

import aiohttp
import httpx
import pytest
from aiohttp import web

from core import key_check
from core.encryption import decrypt_key, encrypt_key
from core.router import KNOWN_FREE, Provider, Router, router as model_router
from db.connection import get_connection

DOOR = "<!DOCTYPE html><html><head><title>Attention Required! | Cloudflare</title><style>p { color: red }</style></head><body><p>Sorry, you have been&nbsp;blocked</p><script>x()</script>{}</body></html>"
GOOD = "good-key-with-a-usual-length-1234"


@pytest.fixture
async def provider(monkeypatch):
    """Accepts only the key GOOD. Lists its models to anybody, as some providers do."""
    answer = {"status": 200, "door": False, "asked": [], "hangs": (), "models": ["big", "small-embed", "closed-mini", "quick-mini"], "text": None, "says": {}, "questions": []}

    async def handle(request):
        answer["asked"].append(request.headers["User-Agent"])
        if answer["door"]:
            return web.Response(text=DOOR.replace("{}", answer["text"] or ""), status=403, content_type="text/html")
        if request.path == "/open/models":
            return web.json_response({"data": [{"id": m} for m in answer["models"]]})
        key = request.headers.get("x-goog-api-key") or request.headers.get("Authorization", "").removeprefix("Bearer ")
        if key != GOOD:
            return web.json_response({"error": {"message": f"Invalid key {key}"}}, status=400 if "x-goog-api-key" in request.headers else 401)
        model = (await request.json())["model"] if request.method == "POST" else ""
        answer["questions"].append(model)
        if model in answer["hangs"]:
            await asyncio.sleep(2)
        if model in answer["says"]:
            status, text = answer["says"][model]
            return web.json_response({"error": {"code": "0", "message": text}}, status=status)
        if model == "closed-mini":
            return web.json_response({"detail": "Not for this account"}, status=403)
        return web.json_response({"error": {"message": answer["text"]}} if answer["text"] else {}, status=answer["status"])
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    monkeypatch.setattr(key_check, "ASK", {n: (label, url + ("/open" if n in key_check.BY_QUESTION else "/list")) for n, (label, _) in key_check.ASK.items()})
    yield answer
    await runner.cleanup()


@pytest.fixture
async def page(monkeypatch, db_pool):
    from app import app

    async def nothing(force=False):
        pass
    monkeypatch.setattr(model_router, "ready", nothing)
    monkeypatch.setattr(model_router, "providers", {})
    monkeypatch.setattr(model_router, "_resting", {})
    monkeypatch.setenv("MCP_AUTH_TOKEN", "token")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", headers={"Authorization": "Bearer token"}) as c:
        yield c


async def saved(tool="mistral"):
    async with get_connection() as c:
        return [decrypt_key(r["api_key"]) for r in await c.fetch("SELECT api_key FROM api_credentials WHERE tool_name = $1", tool)]


@pytest.mark.parametrize("name", list(key_check.ASK))
async def test_every_provider_tells_a_wrong_key_from_a_right_one(provider, name):
    with pytest.raises(key_check.Refused, match=r"does not accept this key\. Its answer: “40[01] Invalid key …”\. So it was not saved"):
        await key_check.check(name, "wrong")
    key, said = await key_check.check(name, f' "{GOOD}\u200b"\r\n')
    assert key == GOOD and said.endswith("accepted the key, and one of its models answered." if name in key_check.BY_QUESTION else "accepted the key.")
    assert set(provider["asked"]) == {"orchestrator/1.0"}, "a program says what it is"


@pytest.mark.parametrize("name", list(key_check.ASK))
async def test_a_server_that_is_turned_away_says_nothing_about_the_key(provider, name):
    provider["door"] = True
    key, said = await key_check.check(name, GOOD)
    assert key == GOOD and said.startswith("The key is saved.") and "turns this server away before it looks at the key" in said
    assert "“403 Attention Required! | Cloudflare”" in said, "only the title of the page"


async def test_a_model_that_hangs_does_not_hide_the_answer(provider, monkeypatch):
    """NVIDIA and SambaNova: only a question to a model shows whether a key works, and free models are often busy."""
    monkeypatch.setattr(key_check, "SECONDS", 1)
    provider["hangs"] = ("quick-mini", "closed-mini")
    assert await key_check.ask("nvidia", GOOD) == ("good", "NVIDIA accepted the key, and one of its models answered.")
    provider["hangs"] = ("quick-mini", "big")
    kind, said = await key_check.ask("nvidia", GOOD)
    assert kind == "unknown" and "did not answer within 1 seconds" in said and "this one is probably fine" in said, "one model is closed, and the others think about it"
    assert (await key_check.ask("nvidia", "wrong"))[0] == "wrong"
    provider["models"] = ["closed-mini"]
    assert (await key_check.ask("nvidia", GOOD))[0] == "wrong", "every model that could be asked refuses it"


BROKE, GONE = (429, "Insufficient balance or no resource package. Please recharge."), (400, "Unknown Model, please check the model code.")
BUSY = 429, "Rate limit reached for requests"
NEW, OLD = (m.name for m in KNOWN_FREE["zai"])


@pytest.mark.parametrize("says,hangs,kind,words", [
    ({}, (), "good", "and one of its models answered."), ({OLD: BROKE}, (), "good", "and one of its models answered."), ({OLD: GONE}, (), "good", "and one of its models answered."),
    ({OLD: BUSY}, (), "good", "and one of its models answered."), ({OLD: BUSY, NEW: BUSY}, (), "good", "but it is busy or its free quota is used up right now. Its answer: “429 Rate limit"),
    ({OLD: BUSY}, (NEW,), "good", "but it is busy"), ({OLD: BROKE, NEW: BUSY}, (), "good", "but it is busy"),
    ({OLD: BROKE}, (NEW,), "unknown", "this one is probably fine"), ({OLD: BROKE, NEW: BROKE}, (), "unpaid", "“429 Insufficient balance"),
    ({OLD: GONE, NEW: BROKE}, (), "unpaid", "“429 Insufficient balance"), ({OLD: GONE, NEW: GONE}, (), "unknown", "“400 Unknown Model")])
async def test_zai_is_asked_for_its_free_models_only(provider, monkeypatch, says, hangs, kind, words):
    """One of them may be busy, cost money one day, or be gone. That says nothing about the other."""
    monkeypatch.setattr(key_check, "SECONDS", 1)
    provider["says"], provider["hangs"] = says, hangs
    found, said = await key_check.ask("zai", GOOD)
    assert found == kind and words in said and sorted(provider["questions"]) == [OLD, NEW]


@pytest.mark.parametrize("key,status,names", [(GOOD, 200, [NEW, OLD]), (GOOD, 404, [NEW, OLD]), ("wrong", 200, [])])
async def test_free_models_that_the_list_does_not_name(provider, key, status, names):
    """What is in Z.ai's own list costs money. It is only asked for because it refuses a wrong key."""
    provider["status"] = status
    p = Provider("zai", "Z.ai", (), (), "", key=key, base_url=key_check.ASK["mistral"][1])
    async with aiohttp.ClientSession(headers=key_check.WHO) as session:
        await Router()._discover(session, p)
    assert [m.name for m in p.models] == names and bool(p.problem) == (not names)


@pytest.mark.parametrize("status", [402, 403])
async def test_a_key_that_first_wants_money_is_said_and_left_out(provider, status):
    provider["status"], provider["text"] = status, "A payment method is required. Add one at https://example.com/billing to continue."
    kind, said = await key_check.ask("sambanova", GOOD)
    assert kind == "unpaid" and "knows the key" in said and "You do not have to" in said and f"“{status} A payment method is required" in said
    assert (await key_check.check("sambanova", GOOD))[0] == GOOD


async def test_support_gets_a_number_to_look_up(provider):
    provider["door"], provider["text"] = True, "Cloudflare Ray ID: <strong class='x'>9a1b2c3d4e5f6071</strong>"
    assert (await key_check.ask("mistral", GOOD))[1].endswith("can look up the reason with this number: 9a1b2c3d4e5f6071.")


async def test_a_used_up_quota_is_no_wrong_key_and_an_outage_is_said(provider, monkeypatch):
    provider["status"] = 429
    assert "NVIDIA accepted the key, but it is busy or its free quota is used up" in (await key_check.check("nvidia", GOOD))[1]
    provider["status"] = 500
    assert "The key is saved. Mistral did not say whether the key works. Its answer: “500" in (await key_check.check("mistral", GOOD))[1]
    monkeypatch.setitem(key_check.ASK, "mistral", ("Mistral", "http://127.0.0.1:1"))
    assert "could not be asked" in (await key_check.check("mistral", GOOD))[1]
    with pytest.raises(key_check.Refused, match="not a key"):
        await key_check.check("mistral", " \u200b\n")
    assert await key_check.check("cursor", "my account") == ("my account", "")


@pytest.mark.parametrize("text,line", [
    ('{"detail": [{"loc": ["x"], "msg": "Field required"}]}', "403 Field required"), ('{"detail": []}', "403"), ("error code: 1020", "403 error code: 1020"),
    ("", "403"), ('{"message": "No SECRET here"}', "403 No … here"), ('"x"', "403 x"), ("<b>" * 9 + "a" * 999, "403 " + "a" * 156),
    ("<title>\n 502 &amp; no SECRET </title><p>nginx</p>", "403 502 & no …"), ("<title></title><style>x</style><h1>Bad</h1> <p>gateway</p>", "403 Bad gateway")])
def test_an_answer_becomes_one_short_line(text, line):
    assert key_check.words(403, text, "SECRET") == line


async def test_a_refused_key_does_not_replace_a_working_one(provider, page):
    new = {"tool_name": "mistral", "account_label": "main"}
    r = await page.post("/api/credentials", json=new | {"api_key": GOOD + " \n"})
    assert r.json()["message"] == "Mistral accepted the key." and await saved() == [GOOD]
    r = await page.post("/api/credentials", json=new | {"api_key": "secret-wrong"})
    assert r.status_code == 400 and "secret-wrong" not in r.text and await saved() == [GOOD]


async def test_the_page_shows_only_the_end_of_a_key(provider, page):
    await page.post("/api/credentials", json={"tool_name": "mistral", "account_label": "main", "api_key": GOOD})
    await page.post("/api/credentials", json={"tool_name": "cursor", "account_label": "main", "api_key": "short"})
    r = await page.get("/api/credentials")
    assert {k["tool_name"]: k["ends"] for k in r.json()} == {"mistral": "1234", "cursor": ""}
    assert GOOD not in r.text and "api_key" not in r.text and "short" not in r.text


async def test_a_saved_key_can_be_tested_again(provider, page):
    from core.router import KEY_REFUSED, UNPAID, Model
    mistral = Provider("mistral", "Mistral", (), (), "", key=GOOD, models=[Model("mistral", "devstral")])
    model_router.providers["mistral"] = mistral

    async def test(name="mistral"):
        r = await page.post("/api/credentials/test", json={"tool_name": name})
        return r.json().get("kind", r.status_code), (await page.get("/api/models")).json()["providers"][0]["problem"]
    assert await test() == ("good", "")
    mistral.key = "revoked"
    assert await test() == ("wrong", f"{KEY_REFUSED}.")
    assert model_router.is_resting(mistral.models[0]), "the team does not try it in vain"
    provider["door"] = True
    assert (await test())[0] == "blocked"
    provider["door"], mistral.key, provider["status"] = False, GOOD, 402
    assert await test() == ("unpaid", f"{UNPAID}.") and model_router.is_resting(mistral.models[0])
    provider["status"] = 200
    assert await test() == ("good", "") and not model_router.is_resting(mistral.models[0])
    for name in ("GitHub PAT", "groq", "cursor"):
        assert (await test(name))[0] == 404
    await page.post("/api/credentials", json={"tool_name": "GitHub PAT", "account_label": "main", "api_key": GOOD})
    assert (await test("GitHub PAT"))[0] == "good"


async def test_what_the_page_shows_is_what_the_team_uses(db_pool):
    """A row of somebody else is not on the page, so it must not win in silence."""
    async with get_connection() as c:
        for user, label, key in (("somebody", "a", "hidden"), ("owner", "b", "shown\u200b")):
            await c.execute("INSERT INTO api_credentials (tool_name, account_label, api_key, sequence_order, tool_type, user_id) VALUES ('mistral', $1, $2, 1, 'api_based', $3)",
                            label, encrypt_key(key), user)
    assert await Router()._stored_keys() == {"mistral": "shown"}


@pytest.mark.parametrize("door,problem", [(True, "it turns this server away before it looks at the key (403 Attention"), (False, "the key was refused (401 Invalid key …).")])
async def test_the_list_of_models_says_which_of_both_it_is(provider, monkeypatch, door, problem):
    provider["door"] = door
    p = Provider("nvidia", "NVIDIA", (), (), "", key="wrong", base_url=key_check.ASK["mistral"][1])
    async with aiohttp.ClientSession(headers=key_check.WHO) as session:
        await Router()._discover(session, p)
    assert p.problem.startswith(f"Could not load the model list: {problem}") and not p.models

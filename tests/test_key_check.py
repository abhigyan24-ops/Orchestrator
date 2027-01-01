"""A key is tested before it is saved. The providers are played by a small server of our own."""
import httpx
import pytest
from aiohttp import web

from core import key_check
from core.router import router as model_router
from db.connection import get_connection


@pytest.fixture
async def provider(monkeypatch):
    """Accepts only the key "good". Lists its models to anybody, as some providers do."""
    asked, answer = [], {"status": 200}

    async def handle(request):
        asked.append(request.path)
        if request.path == "/open/models":
            return web.json_response({"data": [{"id": "big"}, {"id": "small-embed"}, {"id": "asleep-mini"}, {"id": "quick-mini"}]})
        key = request.headers.get("x-goog-api-key") or request.headers.get("Authorization", "").removeprefix("Bearer ")
        if key != "good":
            return web.json_response({"error": {"message": f"Invalid key {key}"}}, status=400 if "x-goog-api-key" in request.headers else 401)
        if request.method == "POST" and (await request.json())["model"] == "asleep-mini":
            return web.json_response({}, status=404)
        return web.json_response({}, status=answer["status"])
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    monkeypatch.setattr(key_check, "ASK", {n: (label, url + ("/open" if n in key_check.BY_QUESTION else "/list")) for n, (label, _) in key_check.ASK.items()})
    yield asked, answer
    await runner.cleanup()


@pytest.mark.parametrize("name", list(key_check.ASK))
async def test_every_provider_tells_a_wrong_key_from_a_right_one(provider, name):
    with pytest.raises(key_check.Refused, match=r"does not accept this key, so it was not saved\. Its answer: “40[01] Invalid key …”"):
        await key_check.check(name, "wrong")
    key, said = await key_check.check(name, ' "good\u200b"\r\n')
    assert key == "good" and said.endswith("accepted the key.")


async def test_a_used_up_quota_is_no_wrong_key_and_an_outage_is_said(provider, monkeypatch):
    provider[1]["status"] = 429
    assert "accepted" in (await key_check.check("nvidia", "good"))[1]
    provider[1]["status"] = 500
    assert "could not be asked whether it works (error 500)" in (await key_check.check("mistral", "good"))[1]
    monkeypatch.setitem(key_check.ASK, "mistral", ("Mistral", "http://127.0.0.1:1"))
    assert "could not be asked" in (await key_check.check("mistral", "good"))[1]
    with pytest.raises(key_check.Refused, match="not a key"):
        await key_check.check("mistral", " \u200b\n")
    assert await key_check.check("cursor", "my account") == ("my account", "")


async def test_a_refused_key_does_not_replace_a_working_one(provider, db_pool, monkeypatch):
    from app import app
    from core.encryption import decrypt_key

    async def nothing(force=False):
        pass
    monkeypatch.setattr(model_router, "ready", nothing)
    monkeypatch.setenv("MCP_AUTH_TOKEN", "token")

    async def saved():
        async with get_connection() as c:
            return [decrypt_key(r["api_key"]) for r in await c.fetch("SELECT api_key FROM api_credentials WHERE tool_name = 'mistral'")]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test", headers={"Authorization": "Bearer token"}) as c:
        new = {"tool_name": "mistral", "account_label": "main"}
        r = await c.post("/api/credentials", json=new | {"api_key": "good \n"})
        assert r.json()["message"] == "Mistral accepted the key." and await saved() == ["good"]
        r = await c.post("/api/credentials", json=new | {"api_key": "secret-wrong"})
        assert r.status_code == 400 and "secret-wrong" not in r.text and await saved() == ["good"]

"""The list on the Keys page that says what protects the server."""
import asyncio
import json

import aiohttp
import httpx
import pytest
from aiohttp import web

from core import isolation, security, settings
from mcp_server import auth

STRONG = "an-invented-token-with-many-characters"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(security, "_weak", (0.0, []))
    monkeypatch.setattr(auth, "refused", {"keys": 0, "since": 0})
    for name in ("PRIMARY_PM_URL", "DASHBOARD_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MCP_AUTH_TOKEN", STRONG)


def finds(monkeypatch, *weak, error=None):
    asked = []

    async def ask(packages):
        asked.append(packages)
        if error:
            raise error
        return list(weak)
    monkeypatch.setattr(security, "_ask_osv", ask)
    return asked


def test_the_token(monkeypatch):
    assert security._sign_in()["state"] == "good" and "Nobody has tried" in security._sign_in()["text"]
    auth.refused["keys"] = 1
    assert "1 wrong key was tried" in security._sign_in()["text"]
    monkeypatch.setenv("MCP_AUTH_TOKEN", "short")
    assert security._sign_in()["state"] == "bad" and "short" not in security._sign_in()["text"]


@pytest.mark.parametrize("password,state", [("", "good"), ("admin", "bad"), ("long-enough-to-be-safe", "good")])
def test_the_status_page(monkeypatch, password, state):
    monkeypatch.setenv("DASHBOARD_PASSWORD", password)
    assert security._status_page()["state"] == state


@pytest.mark.parametrize("token,state", [("", "good"), ("github_pat_abc", "good"), ("ghp_abc", "look"), ("gho_abc", "look")])
def test_the_github_token(token, state):
    assert security._github(token)["state"] == state


@pytest.mark.parametrize("address", ["", "http://localhost:11434/v1", "http://127.0.0.1:11434", "http://192.168.1.7:11434", "http://host.docker.internal:11434"])
async def test_ollama_at_home_is_not_on_the_list(monkeypatch, address):
    monkeypatch.setattr(security, "_stranger_gets", None)            # so nobody knocks there
    monkeypatch.setenv("PRIMARY_PM_URL", address)
    assert await security._ollama() is None


@pytest.mark.parametrize("address", ["https://some-name.ngrok-free.app/v1", "http://8.8.8.8:11434/", "https://me:secret@some-name.ngrok-free.app"])
@pytest.mark.parametrize("found,state", [("models", "bad"), ("refused", "good"), ("nothing", "good")])
async def test_ollama_on_the_internet_is_tried_without_the_password(monkeypatch, address, found, state):
    asked = []

    async def knock(url):
        asked.append(url)
        return found
    monkeypatch.setattr(security, "_stranger_gets", knock)
    monkeypatch.setenv("PRIMARY_PM_URL", address)
    item = await security._ollama()
    assert item["state"] == state and "secret" not in f"{item}{asked}" and asked[0] in ("https://some-name.ngrok-free.app", "http://8.8.8.8:11434")


@pytest.mark.parametrize("status,text,found", [
    (200, '{"models":[{"name":"qwen2.5-coder:7b"}]}', "models"), (200, ' { "models": [] }', "models"), (401, "", "refused"), (403, '{"models":[]}', "refused"),
    (404, "<!DOCTYPE html><html>The endpoint some-name.ngrok-free.app is offline.</html>", "nothing"), (200, "<html>Sign in</html>", "nothing"), (502, "", "nothing"),
    (200, None, "nothing")])
async def test_what_a_stranger_gets(monkeypatch, status, text, found):
    async def tags(request):
        if text is None:
            await asyncio.sleep(1)
        return web.Response(status=status, text=text or "")
    monkeypatch.setattr(security, "KNOCK_SECONDS", 0.5)
    app = web.Application()
    app.router.add_get("/api/tags", tags)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        assert await security._stranger_gets(f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}") == found
    finally:
        await runner.cleanup()
    assert await security._stranger_gets("http://127.0.0.1:1") == "nothing" and await security._stranger_gets("no address") == "nothing"


@pytest.mark.parametrize("lock,closed,state", [(True, True, "good"), (False, True, "look"), (False, False, "bad")])
def test_the_lock(monkeypatch, lock, closed, state):
    monkeypatch.setattr(isolation, "can_lock", lambda: lock)
    monkeypatch.setattr(isolation, "closed", lambda: closed)
    assert security._tests()["state"] == state


async def test_weak_packages_are_looked_up_once_a_day(monkeypatch):
    asked = finds(monkeypatch, "old 1.0")
    for _ in range(2):
        found = await security._packages()
        assert found["state"] == "bad" and "old 1.0" in found["text"]
    assert len(asked) == 1 and ("aiohttp", aiohttp.__version__) in asked[0]


async def test_when_the_list_does_not_answer_it_is_asked_again(monkeypatch):
    asked = finds(monkeypatch, error=aiohttp.ClientError())
    for _ in range(2):
        assert (await security._packages())["state"] == "look"
    assert len(asked) == 2


async def test_the_page_shows_problems_first_and_no_key(db_pool, monkeypatch):
    from app import app
    from core.encryption import encrypt_key
    from db.connection import get_connection
    finds(monkeypatch)
    monkeypatch.setenv("DASHBOARD_PASSWORD", "admin")
    await settings.put("auto_merge", False)
    async with get_connection() as c:
        await c.execute("INSERT INTO api_credentials (tool_name, account_label, api_key, sequence_order, status, tool_type, user_id) "
                        "VALUES ('GitHub PAT', 'main', $1, 1, 'available', 'api_based', 'owner')", encrypt_key("ghp_inventedinvented"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as web:
        assert (await web.get("/api/security")).status_code == 401
        items = (await web.get("/api/security", headers={"Authorization": f"Bearer {STRONG}"})).json()
    states = [i["state"] for i in items]
    assert states == sorted(states, key=("bad", "look", "good").index) and states[0] == "bad"
    assert {i["title"]: i["state"] for i in items} | {"The team's code": "-"} == {
        "Status page": "bad", "GitHub token": "look", "Sign-in": "good", "Stored keys": "good", "Merging": "good", "Packages of other people": "good", "The team's code": "-"}
    assert not any(secret in json.dumps(items) for secret in (STRONG, "ghp_inv", "admin"))

"""The door: who gets in, what happens to somebody who tries one key after another, and what strangers see."""
import httpx
import pytest
from fastapi.testclient import TestClient

from app import app
from mcp_server import auth

NO_DATABASE = True
TOKEN = "invented-token-that-is-long-enough-to-be-safe"
HELLO = {"jsonrpc": "2.0", "method": "initialize", "id": 1,
         "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}}
MCP = {"Accept": "application/json, text/event-stream"}


def key(text):
    return {"Authorization": f"Bearer {text}"}


@pytest.fixture
def client(monkeypatch):
    """The real app without its start and its database. `/api/swarm/status` needs neither."""
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    return TestClient(app)


def test_only_the_right_token_opens(client):
    path = "/api/swarm/status"
    assert client.get(path, headers=key(TOKEN)).status_code == 200
    assert client.get(path, headers=key("wrong")).status_code == 401
    assert client.get(path, headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401
    answer = client.get(path)
    assert answer.status_code == 401 and "Authorization: Bearer" in answer.json()["detail"]


@pytest.mark.parametrize("path", ["/api/swarm/status", "/mcp", "/api/runner/next"])
def test_a_token_in_the_address_opens_nothing(client, path):
    """It would end up in the logs of the server and in the history of the browser."""
    assert client.get(f"{path}?token={TOKEN}").status_code == 401 and client.post(f"{path}?token={TOKEN}", json=HELLO).status_code == 401


def test_a_server_without_a_token_lets_nobody_in(client, monkeypatch):
    monkeypatch.delenv("MCP_AUTH_TOKEN")
    for given in ("", "x", TOKEN):
        answer = client.get("/api/swarm/status", headers=key(given))
        assert answer.status_code == 401 and "MCP_AUTH_TOKEN is not set" in answer.json()["detail"]


def test_mcp_answers_behind_the_door(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    from contextlib import asynccontextmanager
    from fastapi import FastAPI
    from fastmcp import FastMCP
    from app import door
    sub = FastMCP("test").http_app(path="/mcp", transport="streamable-http")

    @asynccontextmanager
    async def lifespan(_):
        async with sub.lifespan(sub):
            yield
    small = FastAPI(lifespan=lifespan)
    small.middleware("http")(door)
    small.mount("/", sub)
    with TestClient(small) as c:
        assert c.post("/mcp", json=HELLO, headers=MCP).status_code == 401
        answer = c.post("/mcp", json=HELLO, headers=MCP | key(TOKEN))
        assert answer.status_code == 200 and "2024-11-05" in answer.text


# ---- One key after another ----

def tries(client, n, path="/api/swarm/status", **more):
    return [client.get(path, headers=key(f"guess-{i}") | more).status_code for i in range(n)]


def test_who_tries_many_keys_has_to_wait(client, monkeypatch):
    assert tries(client, auth.WRONG_KEYS + 2) == [401] * auth.WRONG_KEYS + [429, 429]
    answer = client.get("/api/swarm/status", headers=key("guess-again"))
    assert "Too many wrong keys" in answer.json()["detail"] and 0 < int(answer.headers["retry-after"]) <= auth.WAIT_SECONDS + 1
    assert client.get("/api/swarm/status", headers=key(TOKEN)).status_code == 200, "nobody can lock the owner out"
    monkeypatch.setenv("MCP_AUTH_TOKEN", "short")
    assert client.get("/api/swarm/status", headers=key("short")).status_code == 429, "a short token could be guessed, so even the right one waits"
    monkeypatch.setattr(auth, "WAIT_SECONDS", -1)
    assert client.get("/api/swarm/status", headers=key("short")).status_code == 200


def test_the_same_old_key_counts_once(client):
    """A forgotten browser tab asks again and again."""
    assert {client.get("/api/swarm/status", headers=key("old")).status_code for _ in range(40)} == {401}


def test_the_password_of_the_status_page_cannot_be_tried_out(client, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "sunshine")
    codes = [client.get("/dashboard", auth=("admin", f"guess-{i}")).status_code for i in range(auth.WRONG_KEYS + 1)]
    assert codes == [401] * auth.WRONG_KEYS + [429]
    assert client.get("/dashboard", auth=("admin", "sunshine")).status_code == 429


def test_strangers_are_told_apart_by_their_address(client, monkeypatch):
    other = {"CF-Connecting-IP": "203.0.113.9"}
    tries(client, auth.WRONG_KEYS)
    assert tries(client, 1, **other) == [429], "anybody can write this header"
    monkeypatch.setenv("RENDER", "true")
    assert tries(client, 1, **other) == [401], "there, Cloudflare writes it"
    homes = [auth.address(httpx_request(ip)) for ip in ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", "2001:db8:1:3::1", "invented")]
    assert homes == ["2001:db8:1:2::/64", "2001:db8:1:2::/64", "2001:db8:1:3::/64", "unknown"]


def httpx_request(ip):
    from fastapi import Request
    return Request({"type": "http", "headers": [(b"cf-connecting-ip", ip.encode())], "client": ("10.0.0.1", 1)})


def test_only_so_many_addresses_are_remembered(client, monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.setattr(auth, "ADDRESSES", 3)
    for i in range(9):
        tries(client, 1, **{"CF-Connecting-IP": f"203.0.113.{i}"})
    assert list(auth._wrong) == ["203.0.113.6", "203.0.113.7", "203.0.113.8"]


# ---- What strangers see ----

@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/tasks", "/api/runner/jobs/1/result", "/mcp"])
async def test_nothing_that_a_stranger_sends_is_read(monkeypatch, path):
    """FastAPI reads a whole request before it looks at the key. A few huge ones would fill the memory of a small server."""
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    sent = []

    async def endless():
        for i in range(1000):
            sent.append(i)
            yield b"x" * 65_536
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as c:
        assert (await c.post(path, content=endless())).status_code == 401
    assert sent == []


def test_there_is_no_map_of_the_addresses(client):
    assert {client.get(path).status_code for path in ("/docs", "/redoc", "/openapi.json")} == {404}


def test_every_answer_carries_the_rules_for_browsers(client):
    for path in ("/", "/health", "/static/app.js", "/api/swarm/status", "/nothing"):
        headers = client.get(path).headers
        assert headers["x-content-type-options"] == "nosniff" and headers["referrer-policy"] == "no-referrer" and "max-age" in headers["strict-transport-security"], path
        assert headers["cross-origin-opener-policy"] == headers["cross-origin-resource-policy"] == "same-origin", path
    assert client.get("/api/swarm/status").headers["cache-control"] == "no-store"
    assert "default-src 'self'" in client.get("/").headers["content-security-policy"]

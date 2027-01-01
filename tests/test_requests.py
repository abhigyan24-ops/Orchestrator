"""Odd requests of somebody who is signed in get a clear refusal, and not an error of the server. And what the browser may do with our pages."""
import re
from urllib.parse import urljoin

import httpx
import pytest

from app import app

TOKEN = "invented-token-that-is-long-enough-to-be-safe"


@pytest.fixture
def client(db_pool, monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", TOKEN)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"Authorization": f"Bearer {TOKEN}"})


@pytest.mark.asyncio
@pytest.mark.parametrize("method, path, body", [
    ("GET", "/api/tasks/9223372036854775808", None), ("POST", "/api/tasks/9223372036854775808/now", None), ("POST", "/api/tasks/-9223372036854775808/cancel", None),
    ("GET", "/api/plans/6742108876780", None), ("DELETE", "/api/repeats/6742108876780", None), ("DELETE", "/api/runners/6742108876780", None),
    ("DELETE", "/api/credentials/6742108876780", None),
    ("POST", "/api/tasks", {"project_id": "shop", "title": "an invisible \0 in the text", "category": "backend"}),
])
async def test_a_value_that_no_database_takes(client, method, path, body):
    async with client:
        answer = await client.request(method, path, json=body)
    assert answer.status_code == 400 and "database cannot take" in answer.json()["detail"]
    assert answer.headers["cache-control"] == "no-store" and "x-content-type-options" in answer.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("secret, says", [("", "is not set"), ("too short", "Invalid ENCRYPTION_KEY")])
async def test_a_server_that_cannot_lock_keys_away_says_so(client, db_pool, monkeypatch, secret, says):
    async def fine(tool, key):
        return key, ""
    monkeypatch.setattr("core.key_check.check", fine)
    monkeypatch.setenv("ENCRYPTION_KEY", secret)
    async with client:
        answer = await client.post("/api/credentials", json={"tool_name": "groq", "account_label": "main", "api_key": "an-invented-key"})
    assert answer.status_code == 503 and says in answer.json()["detail"] and "an-invented-key" not in answer.text
    async with db_pool.acquire() as c:
        assert not await c.fetchval("SELECT count(*) FROM api_credentials WHERE account_label = 'main'")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/", "/dashboard", "/replay/"])
async def test_a_page_loads_nothing_from_other_websites_and_has_no_styles_or_scripts_of_its_own(client, path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "secret")
    page = await client.get(path, auth=("admin", "secret"))
    rule = page.headers["content-security-policy"]
    assert page.status_code == 200 and "http" not in rule and "unsafe" not in rule and "default-src 'self'" in rule
    loads = re.findall(r"""<(?:script|link|img|iframe)\b[^>]*?\b(?:src|href)=["']([^"']+)""", page.text)
    assert any(f.endswith("geist.woff2") for f in loads) and not [f for f in loads if "//" in f and not f.startswith("data:")]
    assert not re.search(r"<style|\bstyle=|<script>|\son\w+=", page.text), "the browser would refuse it"
    for f in loads:
        if not f.startswith("data:"):
            assert (await client.get(urljoin(f"http://x{path}", f).removeprefix("http://x"))).status_code == 200, f

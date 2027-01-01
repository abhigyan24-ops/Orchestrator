"""The status page: closed without its password, and what it shows about tasks, models and coding tools."""
import json

import httpx
import pytest

from app import app

LOGIN = ("viewer", "invented-password")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DASHBOARD_USERNAME", LOGIN[0])
    monkeypatch.setenv("DASHBOARD_PASSWORD", LOGIN[1])
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/dashboard", "/dashboard/data"])
async def test_closed_without_the_password(client, monkeypatch, path):
    async with client:
        assert (await client.get(path)).status_code == 401
        assert (await client.get(path, auth=("viewer", "wrong"))).status_code == 401
        monkeypatch.delenv("DASHBOARD_PASSWORD")
        assert (await client.get(path, auth=LOGIN)).status_code == 503


@pytest.mark.asyncio
async def test_page_runs_only_scripts_of_this_server(client):
    async with client:
        answer = await client.get("/dashboard", auth=LOGIN)
    assert answer.status_code == 200 and "/static/status.js" in answer.text
    assert "default-src 'self'" in answer.headers["content-security-policy"]


@pytest.mark.asyncio
async def test_shows_what_happened_and_no_secrets(client, db_pool):
    async with db_pool.acquire() as c:
        await c.execute("DELETE FROM tasks")
        task = await c.fetchval("""
            INSERT INTO tasks (project_id, title, category, status, claim_token, result_summary, worker_provider)
            VALUES ('shop', 'Add a cart', 'backend', 'in_progress', 'secret-claim', 'secret-code', 'groq') RETURNING id
        """)
        await c.executemany("""
            INSERT INTO llm_calls (task_id, role, provider, model, ok, prompt_tokens, completion_tokens, duration_ms, error, created_at)
            VALUES ($1, $2, 'groq', 'glm-1', $3, 900, 100, $4, $5, NOW() - $6 * INTERVAL '1 hour')
        """, [(task, "backend", True, 2000, None, 1), (task, "backend", False, 9000, '{"error": {"message": "busy %s", "code": 429}}' % ("x" * 200), 2), (None, "gone_role", True, 4000, None, 30)])
        await c.execute("UPDATE quota_status SET status = 'exhausted', last_checked = NOW(), reset_at = NOW() + INTERVAL '3 hours' WHERE tool_name = 'codex'")
    async with client:
        answer = await client.get("/dashboard/data", auth=LOGIN)
    data = answer.json()
    assert answer.headers["cache-control"] == "no-store"
    assert data["swarm_enabled"] is False

    assert [(t["title"], t["status"], t["worker"]) for t in data["tasks"]] == [("Add a cart", "in_progress", "groq")]
    assert "secret" not in json.dumps(data)

    # Only the last 24 hours are counted, and a failed call does not change the usual time.
    model, = data["models"]
    assert (model["calls"], model["failed"], model["tokens"], model["ms"]) == (2, 1, 2000, 2000)
    assert [(call["role"], call["ok"]) for call in data["calls"]] == [("gone_role", True), ("Backend developer", False), ("Backend developer", True)]
    assert data["calls"][1]["error"] == "busy " + "x" * 155        # what the provider said, and not its raw data

    # The other tools in the table are only examples that nobody ever reported about.
    assert [(t["tool"], t["status"]) for t in data["tools"]] == [("codex", "exhausted")]

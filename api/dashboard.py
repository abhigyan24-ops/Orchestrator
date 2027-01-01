"""The status page: a read-only look at the tasks and the models, behind its own password."""
import os
import secrets
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from core import pm_llm, settings
from core.team import ROLES
from db.connection import get_connection
from mcp_server.auth import let_in

router = APIRouter(tags=["dashboard"])
security = HTTPBasic()

PAGE = Path(__file__).parent.parent / "templates" / "dashboard.html"


async def verify_dashboard_auth(request: Request, credentials: HTTPBasicCredentials = Depends(security)) -> str:
    """Constant-time comparison of the name and the password."""
    password = os.environ.get("DASHBOARD_PASSWORD")
    if not password:
        raise HTTPException(status_code=503, detail="Set DASHBOARD_PASSWORD on the server to use the dashboard.")
    name = secrets.compare_digest(credentials.username.encode("utf8"), os.environ.get("DASHBOARD_USERNAME", "admin").encode("utf8"))
    right = secrets.compare_digest(credentials.password.encode("utf8"), password.encode("utf8"))
    let_in(request, credentials.password, name and right, headers={"WWW-Authenticate": "Basic"})
    return credentials.username


# Error messages of providers can be pages long. The first words say what happened.
ERROR_CHARS = 160


async def status_data() -> dict[str, Any]:
    """What the page shows. Nothing here can change anything, and no key, claim or piece of code is part of it."""
    async with get_connection() as c:
        tasks = await c.fetch("""
            SELECT id, project_id, title, category, status, pr_url, retry_count, updated_at,
                   COALESCE(worker_provider, NULLIF(CONCAT_WS(' ', assigned_tool, NULLIF(assigned_model, '')), '')) AS worker
            FROM tasks ORDER BY id DESC LIMIT 500
        """)
        models = await c.fetch("""
            SELECT provider, model, COUNT(*) AS calls, COUNT(*) FILTER (WHERE NOT ok) AS failed,
                   COALESCE(SUM(prompt_tokens + completion_tokens), 0)::bigint AS tokens,
                   ROUND(AVG(duration_ms) FILTER (WHERE ok))::int AS ms, MAX(created_at) AS last_at
            FROM llm_calls WHERE created_at > NOW() - INTERVAL '24 hours' GROUP BY 1, 2 ORDER BY calls DESC, 1, 2
        """)
        calls = await c.fetch(
            "SELECT id, task_id, role, provider, model, ok, duration_ms, error, created_at FROM llm_calls ORDER BY id DESC LIMIT 20")
        # Rows without a date only say that the tool could be used. Nobody ever looked, so they say nothing about it.
        tools = await c.fetch("""
            SELECT tool_name AS tool, model_name AS model, status, reset_at, last_checked FROM quota_status
            WHERE last_checked IS NOT NULL ORDER BY 1, 2
        """)
    return {
        "swarm_enabled": await settings.get("swarm_enabled"),
        "tasks": [dict(r) for r in tasks],
        "models": [dict(r) for r in models],
        "calls": [{**dict(r), "role": ROLES[r["role"]].title if r["role"] in ROLES else r["role"],
                   "error": r["error"] and pm_llm.said(r["error"])[:ERROR_CHARS]} for r in calls],
        "tools": [dict(r) for r in tools],
    }


@router.get("/dashboard", dependencies=[Depends(verify_dashboard_auth)])
async def get_dashboard_html():
    """The page itself holds no data. It asks for it at /dashboard/data."""
    return FileResponse(PAGE)


@router.get("/dashboard/data", dependencies=[Depends(verify_dashboard_auth)])
async def get_dashboard_json(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await status_data()

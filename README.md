# Multi-Agent Orchestrator MCP

A self-hosted [MCP](https://modelcontextprotocol.io/) server that acts as a shared coordination layer for multiple AI coding tools working on the same project. It manages a task queue in PostgreSQL, routes each task to the right tool based on capability, falls back to another LLM provider when one runs out of quota, and has an optional Swarm that writes code, opens pull requests, runs the tests and merges what passes.

Built to be deployed free on [Render.com](https://render.com) + [Neon Serverless Postgres](https://neon.tech).

---

## How It Works

### For AI Coding Tools (MCP Clients)
Any MCP-compatible tool (Cursor, Claude Desktop, Antigravity, Codex, etc.) connects to `/mcp` over Streamable HTTP and calls tools like `get_next_task`, `report_task_progress`, and `plan_feature`. The orchestrator handles assignment, dependency blocking, quota tracking, and context sharing so multiple tools can work on the same project without stepping on each other.

### For the Autonomous Swarm
When the Swarm is enabled via the dashboard, it picks up `ready` tasks automatically:
1. **Worker**: an LLM writes the code and its tests.
2. **Sentinel**: a *different* LLM provider reviews the code. If it rejects it, the Worker gets one more try.
3. **GitAgent**: commits to a feature branch, pushes it and opens a pull request.
4. **QA**: runs the test suite on that commit. If it fails, the Worker gets the output for its one retry.
5. **Merge**: only if the review approved *and* the tests passed. When no second provider was available to review, the pull request stays open and the task moves to `pending` for you to decide.

To give it access, add a credential with the tool name `GitHub PAT` on the credentials page. Use a repository you can afford to experiment on, and a fine-grained GitHub token limited to that repository.

### Limits of the Swarm
- QA runs LLM-written code on the server. It runs in a copy without `.git`, without the server's environment variables and with a time limit, but **this is not a sandbox**: it runs as the same user, with network access. Run the server in a container if that matters to you.
- TypeScript test files need an `npm test` script. Without one, the task fails instead of passing untested.
- One task runs at a time, and swarm state such as "enabled" is kept in memory, so a restart switches it off.

---

## Features

| Feature | Details |
|---|---|
| **Task Queue** | PostgreSQL-backed task board with statuses: `pending` (waits for your review), `ready`, `in_progress`, `blocked`, `done`, `failed`, `tests_failed`, `stalled`, `waiting_quota` |
| **Dependency Blocking** | Tasks can declare `depends_on` a parent task ID; they stay `blocked` until the parent reaches `done` |
| **Capability-Aware Routing** | `get_next_task` accepts the caller's model list and matches `complexity_score` to model tier (frontier → 5, sonnet → 4, flash/haiku → 2, basic → 1) |
| **Quota & Credential Management** | Tracks quota exhaustion per `(tool, model)` pair with auto-recovery at `reset_at`. API keys stored Fernet-encrypted in `api_credentials` |
| **Shared Project Context** | Each project has a shared `architecture`, `progress_log`, and `handoff_notes` record — readable and writable by any connected tool |
| **AI Project Manager** | `plan_feature` decomposes a free-text feature description into ≤10 dependency-ordered tasks using an LLM |
| **Escalation** | `escalate_to_pm` lets a blocked agent call the PM LLM for a concrete "strategy pivot" before interrupting the human |
| **Live Dashboard** | Read-only web UI at `/dashboard` showing task board by project + status, quota state, and recent activity. Auto-refreshes every 5 seconds. HTTP Basic Auth protected |
| **Sentinel Watchdog** | Background monitor: detects stalled tasks (default: >25 min in `in_progress`), runs cross-model code reviews, and detects systemic failure patterns (≥3 `failed`/`tests_failed` in 24h) |
| **Alert Channels** | Discord webhook and/or Telegram bot; always logs to stdout |
| **Cascading Failure Containment** | Before executing a task whose dependency was merged, QA checks that the default branch still passes its tests, and blocks the task if not |

---

## Tech Stack

| Layer | Technology |
|---|---|
| Server | FastAPI + FastMCP (Streamable HTTP) |
| Database | PostgreSQL via `asyncpg` (async connection pool) |
| LLM Calls | LiteLLM (unified interface over Ollama, Groq, Gemini, OpenRouter) |
| Auth | Bearer token for MCP clients; HTTP Basic Auth for dashboard |
| Encryption | Fernet symmetric encryption for stored API keys |
| Deployment | Render.com (web service) + Neon Serverless Postgres |

---

## LLM Fallback Chain

The orchestrator never hard-depends on a single LLM. It tries providers in priority order and falls through on failure:

```
1. Local Ollama  (PRIMARY_PM_URL — local dev only, never used on Render)
       ↓ (unreachable or unset)
2. Groq          (FALLBACK_PM_KEY — free tier, e.g. gpt-oss-20b)
       ↓ (fails or quota)
3. Google Gemini (GEMINI_API_KEY — free tier via AI Studio)
       ↓ (fails or quota)
4. OpenRouter    (OPENROUTER_API_KEY — free tier, e.g. qwen3-coder:free)
```

The review excludes the provider that wrote the code, so it needs at least two configured providers.

---

## MCP Tools

| Tool | Description |
|---|---|
| `get_next_task` | Fetch the oldest `ready` task matching the caller's tool name and model capability |
| `report_task_progress` | Mark a task done, failed, or quota-exhausted. Success auto-unblocks dependents |
| `create_task` | Add a task to the queue with optional dependency, repo URL, and branch |
| `list_tasks` | List tasks filtered by project and/or status |
| `get_project_context` | Read the shared project architecture, progress log, and handoff notes |
| `update_project_context` | Write to specific context fields (only provided fields are updated) |
| `plan_feature` | Send a feature description to the PM LLM; get back a dependency-ordered task graph |
| `escalate_to_pm` | Escalate a blocked task to the PM LLM for a strategy pivot |
| `retry_waiting_tasks` | Re-promote `waiting_quota` tasks to `ready` after quota recovery |

---

## Local Development Setup

**Prerequisites:** Python 3.11+, Docker

```bash
# 1. Clone and create virtual environment
git clone https://github.com/abhigyan24-ops/Orchestrator.git
cd Orchestrator
python -m venv .venv
source .venv/Scripts/activate   # Windows
# source .venv/bin/activate     # macOS / Linux
pip install -r requirements.txt

# 2. Configure environment
cp .env.example .env
# Fill in DATABASE_URL, ENCRYPTION_KEY, MCP_AUTH_TOKEN, and at least one LLM key

# 3. Start PostgreSQL
docker compose up -d

# 4. Verify database schema
python scripts/verify_schema.py

# 5. Run the server
uvicorn app:app --reload
```

The MCP endpoint is at `http://localhost:8000/mcp`.  
The dashboard is at `http://localhost:8000/dashboard`.

---

## Running Tests

Tests run against a real Postgres database, set by `TEST_DATABASE_URL`. **Use an empty throwaway database: the tests drop and recreate its `public` schema.** Without the variable, the database tests are skipped.

```bash
pytest tests/ -v
```

---

## Connecting AI Tools

Add this to your tool's MCP config (example for Claude Desktop / Cursor `mcp.json`):

```json
{
  "mcpServers": {
    "Orchestrator": {
      "url": "https://your-app.onrender.com/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_MCP_AUTH_TOKEN"
      }
    }
  }
}
```

> Client config syntax varies by tool. The setup page of your own server shows it for four of them.

---

## Deployment (Render.com)

1. Create a **PostgreSQL** instance on [Neon](https://neon.tech) or Render.
2. Create a **Web Service** on Render connected to this repository.
3. **Build Command:** `pip install -r requirements.txt`
4. **Start Command:** `uvicorn app:app --host 0.0.0.0 --port $PORT`
5. Set these **Environment Variables** in the Render dashboard:

| Variable | Required | Description |
|---|---|---|
| `DATABASE_URL` | Yes | PostgreSQL connection string |
| `ENCRYPTION_KEY` | Yes | Fernet key — generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `MCP_AUTH_TOKEN` | Yes | Bearer token for MCP client auth — generate with `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `DASHBOARD_USERNAME` | Yes | HTTP Basic Auth username for `/dashboard` |
| `DASHBOARD_PASSWORD` | Yes | HTTP Basic Auth password for `/dashboard`. There is no default: without it the dashboard stays closed |
| `FALLBACK_PM_KEY` | Yes | Free Groq API key ([console.groq.com](https://console.groq.com)) |
| `GEMINI_API_KEY` | Optional | Free Google AI Studio key |
| `OPENROUTER_API_KEY` | Optional | Free OpenRouter key |
| `DISCORD_WEBHOOK_URL` | Optional | Discord webhook for Sentinel alerts |
| `TELEGRAM_BOT_TOKEN` | Optional | Telegram bot token for Sentinel alerts |
| `TELEGRAM_CHAT_ID` | Optional | Telegram chat ID for Sentinel alerts |

> Do **not** set `PRIMARY_PM_URL` on Render. It is for local Ollama only.

---

## Sentinel Watchdog

The Sentinel runs as a background loop alongside the server. It polls every `SENTINEL_POLL_INTERVAL_MINUTES` (default: 5) minutes and does these things:

1. **Stall Detection** — Tasks stuck in `in_progress` beyond `SENTINEL_STALL_THRESHOLD_MINUTES` (default: 25) are marked `stalled` and an alert is fired.
2. **Cross-Model Code Review** — After the Worker generates code, the Sentinel uses a *different* LLM provider (excluded from the Worker's) to review for hallucinated imports, truncated code, placeholder logic, or fake tests. Rejected code triggers one automatic retry before the task is marked `tests_failed`.
3. **Systemic Failure Detection** — If a project accumulates ≥ 3 `failed`/`tests_failed` tasks within 24 hours, the Sentinel synthesizes a root-cause summary and fires a critical alert.

Dashboard indicators:
- **Stalled** column — tasks stuck beyond the stall threshold
- **Worker badge** — which LLM provider generated the code
- **Retry badge** — number of Sentinel-triggered retries (shown only when > 0)

---

## Project Structure

```
orchestrator/
├── app.py                  # FastAPI app, middleware, lifespan hooks
├── mcp_server/
│   ├── server.py           # FastMCP instance
│   ├── tools.py            # MCP tool definitions (9 tools)
│   └── auth.py             # Bearer token verification
├── core/
│   ├── task_manager.py     # Task CRUD, dependency unblocking, swarm loop
│   ├── planner.py          # Turns a feature plan into ordered tasks
│   ├── pm_llm.py           # LLM fallback chain (Ollama → Groq → Gemini → OpenRouter)
│   ├── swarm.py            # Worker / DevOps / QA agent execution loop
│   ├── sentinel.py         # Watchdog: stall detection, code review, failure analysis
│   ├── git_agent.py        # GitAgent: clone, branch, commit, push, open PR, auto-merge
│   ├── qa_runner.py        # Test execution and cascading failure containment
│   ├── quota_tracker.py    # Quota exhaustion tracking and auto-recovery
│   ├── credential_manager.py # Encrypted API key rotation
│   ├── context_manager.py  # Shared project context (architecture, logs, handoff notes)
│   ├── encryption.py       # Fernet encrypt/decrypt helpers
│   └── models.py           # Pydantic models for Task, QuotaStatus, etc.
├── api/
│   ├── routes.py           # REST API (credentials, tasks, plan_feature, swarm toggle)
│   └── dashboard.py        # Dashboard data endpoints
├── db/
│   ├── connection.py       # asyncpg connection pool
│   ├── schema.sql          # Full database schema
│   └── migrations/         # Incremental schema migrations
├── static/                 # Dashboard frontend (HTML/JS/CSS)
├── templates/              # Jinja2 templates
├── tests/                  # pytest test suite
├── scripts/
│   └── verify_schema.py    # Dev utility: verify DB schema matches expected
├── docker-compose.yml      # Local PostgreSQL for development
└── pyproject.toml
```

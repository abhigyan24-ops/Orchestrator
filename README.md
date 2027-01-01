# Multi-Agent Orchestrator MCP

A software team made of free language models. You talk a feature over with a project head, who splits it into tasks, and developers, testers, reviewers and bug fixers work on them. Each step goes to the model that fits it, so the free quotas of many providers are used side by side. Code is merged only when the tests pass and a model from another family has approved it.

It is also an [MCP](https://modelcontextprotocol.io/) server. Cursor, Claude Code, Antigravity, Kiro and other tools can take tasks from the same board and share the project notes.

It runs free on [Render](https://render.com) with a [Neon](https://neon.tech) database. How it works inside, and why: **[docs/DESIGN.md](docs/DESIGN.md)**. What it took from published research, and what not: [docs/RESEARCH.md](docs/RESEARCH.md). Similar projects, and what we learn from them: [docs/SIMILAR_PROJECTS.md](docs/SIMILAR_PROJECTS.md). 271 open-source projects for every part of it, and what the tools among them found here: [docs/OPEN_SOURCE.md](docs/OPEN_SOURCE.md). What protects your keys: [SECURITY.md](SECURITY.md).

**[Watch a recorded job](https://abhigyan24-ops.github.io/Orchestrator/)**: two tasks from the first message to the merge, with two unusable answers on the way. Nothing to install and no sign-in.

---

## How It Works

1. **Plan.** You describe a feature, or pick an open issue of the repository. The project head reads an outline of the repository, asks when something is unclear, and drafts at most 10 tasks with an order, a difficulty and a specialist. You edit the draft or ask for changes in words. The team starts only after you approve it.
2. **Write.** A scout picks the files. A frontend, backend, database or cloud developer writes the change and its tests, and can ask to see more of the code first. Easy tasks go to small models, hard ones to strong models. Tasks that change different files are worked on at the same time.
3. **Test.** The tests of the repository run on the change.
4. **Review.** A model from another family compares the change with the task. Changes to logins, keys, payments or queries get a security review as well.
5. **Repair.** When tests fail, a bug analyst looks for the cause. A bug fixer repairs what failed the tests or the review, up to 4 attempts with different models.
6. **Merge.** If the main branch moved in the meantime, the tests run again. The team opens a pull request and waits for the repository's own checks, such as GitHub Actions. When they fail, it repairs the change. Then the pull request is merged, or it waits for you.
7. **Ask for a change.** When a pull request waits for you and something should be different, say so on the task page or in a review on GitHub. The team makes a new version of the same pull request.

To give the team access to a repository, add a GitHub token on the Keys page. Use a fine-grained token limited to a repository you can afford to experiment on. Set Contents and Pull requests to "Read and write", and Actions and Issues to "Read-only".

### Free models

| Provider | Key | Good to know |
|---|---|---|
| Groq | `GROQ_API_KEY` or `FALLBACK_PM_KEY` | Very fast. At most 8,000 tokens per request and minute, and 100 requests or 200,000 tokens per model and day |
| Google Gemini | `GEMINI_API_KEY` | Long prompts |
| OpenRouter | `OPENROUTER_API_KEY` | Many model families with one key, 50 free requests a day |
| Mistral | `MISTRAL_API_KEY` | The free plan may train on requests |
| NVIDIA | `NVIDIA_API_KEY` | For development, not for production |
| SambaNova | `SAMBANOVA_API_KEY` | Wants a payment method before its models answer |
| Z.ai | `ZAI_API_KEY` | Only its small GLM Flash models are free, one request at a time |
| Ollama | `PRIMARY_PM_URL` | On your own computer, no limits and nothing leaves it |

One key is enough to start. Reviews need two model families, so two providers are better. Limits change often, and the server adjusts to what the providers answer.

### Try it without GitHub

```bash
TEST_DATABASE_URL=postgresql://... python scripts/try_team.py
```

This lets the whole team work on a small practice repository on your computer. With `LLM_PROVIDERS=ollama` it uses only local models.

### Limits

- Free models do not match the best paid ones on hard tasks. Small, well described tasks work best.
- The team's code runs on the server during tests. On Linux such a test can only touch its own copy of the repository: not the server's files, not its keys, and not the work of other tasks. It can still use the internet, and Windows and macOS have no such lock. [SECURITY.md](SECURITY.md) says what protects the server and what does not.
- Some free plans may use what you send for training. Read the terms before you use them on private code.
- TypeScript test files need an `npm test` script. Without one, the task fails instead of passing untested.

---

## Features

| Feature | Details |
|---|---|
| **Control room** | The board, who is working on what with which model, the order of the tasks, and for each task its history, diffs, test output, reviews and token use. At `/`. Every task has its own address, such as `/#task/32` |
| **Planning conversation** | Questions, answers and an editable draft. Stored in the database, and no task is created before you approve |
| **Task queue** | Statuses: `ready`, `in_progress`, `blocked`, `pending` (waits for you), `done`, `failed`, `tests_failed`, `stalled`, `waiting_quota`, `cancelled` |
| **Dependencies** | A task can depend on several others and stays `blocked` until all of them are done |
| **Side by side** | Two tasks of one repository run at the same time when they change different files. The second one is tested again on top of the first before it is merged |
| **Proof in every pull request** | It lists what was tested and reviewed, and what nobody checked, such as new lines that no test reached. Skipped tests, tests that prove nothing and tests that pass only sometimes are noticed by a program |
| **New packages are checked first** | Models sometimes invent packages, and thieves register such names. A package that is unknown, dangerous or brand new is not installed |
| **Tested together** | When several finished changes wait for you, one click tests them all at once and finds the one that breaks the others |
| **Later, and again** | A plan can start at night, and a job can come back every night or every week |
| **Model router** | Finds the free models of every provider, learns from results, saves daily quotas, moves on when a model fails, and asks a second provider when one takes longer than 20 seconds |
| **Recovery** | Unfinished work is saved after every step. After a restart, or when the free quota was used up, the team goes on from there |
| **People first** | What you merge, close or push yourself always counts more than what the team is doing. Changes you request in a review on GitHub go back to the team |
| **Matching for coding tools** | `get_next_task` compares the caller's models with the difficulty of a task |
| **Accounts and keys** | Each key is tested at its provider before it is saved, and again whenever you want. Stored encrypted (Fernet). Used-up quotas are remembered until they reset |
| **Is everything safe?** | A list on the Keys page says what protects the server right now and what you should do: weak packages, a token with too many rights, an open address, a short password |
| **Shared project notes** | Architecture, progress log and handoff notes that every connected tool can read and write |
| **Watchdog** | Finds stalled tasks and looks for a common cause when a project fails three times in a day |
| **Alerts** | Discord webhook, Telegram bot and the server log |
| **Status page** | Read-only, behind a password, at `/dashboard` |

---

### Show a job to others

A finished job can be saved as a recording and played to anybody, without a sign-in and without using any quota.
See [docs/REPLAY.md](docs/REPLAY.md).

### Coding tools on your computer

OpenCode, Codex, Claude Code, GitHub Copilot, Kiro, Cursor, and any other coding tool with a command line, can write code for the team while your computer is on. Each job runs in
a locked Docker container, and the change goes through the same tests and review as any other.
See [docs/RUNNER.md](docs/RUNNER.md).

### Scoreboard

The same 16 coding tasks for every tool and model, decided by hidden tests in a container without internet. The Scores page shows who solved what and how long it took. [docs/SCOREBOARD.md](docs/SCOREBOARD.md) explains the method and its limits.

### Trained model

A small prediction model, trained on about 3,000 marked answers, tries to tell from the text of a task which AI model will solve it. It did not beat the simple pass rate in its exam, so the router does not use it. [docs/PICKER.md](docs/PICKER.md) shows the method and the numbers.

## Tech Stack

| Layer | Technology |
|---|---|
| Server | FastAPI + FastMCP (Streamable HTTP) |
| Database | PostgreSQL via `asyncpg` (async connection pool) |
| LLM Calls | Its own small client, `core/chat.py`. It replaced LiteLLM, which needed more than half of the server's memory: 254 MB before, 123 MB after |
| Frontend | HTML, CSS and JavaScript without a framework |
| Auth | Bearer token for MCP clients; HTTP Basic Auth for dashboard. Whoever tries many wrong keys has to wait |
| Isolation | Landlock, a lock in the Linux kernel, around every test of generated code |
| Encryption | Fernet symmetric encryption for stored API keys |
| Deployment | Render.com (web service) + Neon Serverless Postgres |

---

## MCP Tools

| Tool | Description |
|---|---|
| `get_next_task` | Fetch the oldest `ready` task matching the caller's tool name and model capability |
| `report_task_progress` | Mark a task done, failed, or quota-exhausted. Success auto-unblocks dependents |
| `get_task_details` | One task in full, with its history and the results of the tasks before it |
| `report_status` | Say what you are doing on a task, so it does not count as stalled |
| `create_task` | Add a task, with dependencies, repository, acceptance criteria and difficulty |
| `list_tasks` | List tasks filtered by project and/or status |
| `get_project_context` | Read the shared project architecture, progress log, and handoff notes |
| `update_project_context` | Write to specific context fields (only provided fields are updated) |
| `request_change` | Send a result back to the team and say what should be different |
| `plan_feature` | Plan a feature and create its tasks in one step, without the conversation. An unclear request returns a question |
| `escalate_to_pm` | Escalate a blocked task to the PM LLM for a strategy pivot |
| `retry_waiting_tasks` | Re-promote `waiting_quota` tasks to `ready` after quota recovery |

---

## Local Development Setup

**Prerequisites:** Python 3.12+, Docker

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

The control room is at `http://localhost:8000`, the MCP endpoint at `http://localhost:8000/mcp`.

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
| Keys for models | At least one | See [Free models](#free-models). You can also add them later on the Keys page. A key saved there counts before one in these settings |
| `SWARM_WORKERS` | Optional | Tasks worked on at the same time, default 2. Two tasks of one repository only if they change different files |
| `SWARM_CHECKS_MINUTES` | Optional | How long the team waits for GitHub's checks before it asks you, default 20 |
| `KEEP_AWAKE` | Optional | Render stops a free server without visitors after 15 minutes, also in the middle of a task. So the server visits itself while the team has work. `0` switches that off |
| `DISCORD_WEBHOOK_URL` | Optional | Discord webhook for Sentinel alerts |
| `TELEGRAM_BOT_TOKEN` | Optional | Telegram bot token for Sentinel alerts |
| `TELEGRAM_CHAT_ID` | Optional | Telegram chat ID for Sentinel alerts |

> Do not set `PRIMARY_PM_URL` on Render. It is for Ollama on your own computer. A tunnel to your computer is open to everybody who knows its address, unless it asks for a password: `https://name:password@address`. The Keys page knocks there like a stranger and says what it found.

---

## Project Structure

```
app.py                      Startup, authentication for /mcp
core/team.py                The roles, their instructions and preferred models
core/router.py              Finds free models and decides who gets a call
core/pm_llm.py              Calls to models, and the project head
core/chat.py                One request to one model, in the format of its provider
core/plans.py               Conversations with the project head, up to the approval
core/recording.py           Turns a finished job into a file for the replay page, and takes out keys and addresses
core/planner.py             Turns answers into a draft, and a draft into tasks
core/issues.py              Reads the issue on GitHub that a plan begins with
core/task_manager.py        The queue: claims, dependencies, retries
core/workers.py             Background work: the swarm, the watchdog, open pull requests
core/swarm.py               One task from claim to merge
core/progress.py            Unfinished work, and what people asked to be different
core/agents.py              Jobs for coding tools on connected computers
core/evidence.py            What was checked of a change, and shortcuts in it
core/packages.py            Looks up a new package before it is installed
core/reached.py             Lines of a change that no test reached
core/note_lines.py          Runs inside the tests and writes down those lines
core/together.py            Tests finished changes together
core/repeats.py             Jobs that come back every night or every week
core/results.py             How the team's own work ended
core/repo_map.py            Outline of a repository, picks the files that matter
core/edits.py               Reads and applies the changes a model proposes
core/qa_runner.py           Runs the tests
core/isolation.py           Keeps the server away from the code that is tested
core/cage.py                The lock for that: starts a program that can only touch certain folders
core/git_agent.py           Git and the GitHub API: pull requests, checks, reviews
core/sentinel.py            Reviews, stalled tasks, common causes, alerts
core/events.py              History of a task, signal for live updates
core/quota_tracker.py       Used-up quotas of coding tools
core/credential_manager.py  Encrypted keys
core/key_check.py           Asks the provider about a key before it is saved
core/security.py            What protects this server, for the list on the Keys page
core/context_manager.py     Shared project notes
api/                        REST API and the read-only status page
mcp_server/                 MCP tools and token check
db/                         Schema and migrations, applied at startup
static/                     Control room
replay/                     The public page that plays a recorded job
runner/                     The program for a connected computer: tools and their containers
bench/                      The scoreboard: tasks, hidden tests, results. exam.py measures how many mistakes the independent checks notice
picker/                     The trained model: collecting answers, training, exam
scripts/try_team.py         The whole team on a practice repository
tests/                      Real git, real tests and a real database. Only the models, the GitHub API and Neon's connection pooler are played
```

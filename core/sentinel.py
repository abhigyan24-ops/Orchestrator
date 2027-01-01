import html
import os
import re
from datetime import datetime, timezone
import aiohttp

from db.connection import get_connection
from core import events
from core.pm_llm import NoModelAvailable, call_llm, parse_json_reply

MAX_ALERT = 3500      # Discord and Telegram refuse messages above 4096 characters, and test output is often longer


async def _send(channel: str, url: str, payload: dict) -> None:
    """Deliver one message. An alert that does not arrive is written to the log, without the address, because that is a secret."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.post(url, json=payload) as resp:
                if resp.status >= 400:
                    print(f"Sentinel: {channel} refused the alert with {resp.status}: {(await resp.text())[:300]}")
    except Exception as e:
        print(f"Sentinel: {channel} could not be reached ({type(e).__name__}).")


async def send_sentinel_alert(event_type: str, title: str, details: str):
    """Write an alert to the server log, and send it to Discord and Telegram if they are set up."""
    discord_url = (os.environ.get("DISCORD_WEBHOOK_URL") or "").strip()
    telegram_token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    telegram_chat = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()

    print(f"\n{'!' * 80}\n[SENTINEL ALERT: {event_type.upper()}] {title}\n{details}\n{'!' * 80}\n", flush=True)
    title = title[:200]
    if len(details) > MAX_ALERT:
        # The beginning says what happened, and the end of a test output says why.
        details = f"{details[:MAX_ALERT // 3]}\n[...]\n{details[-MAX_ALERT * 2 // 3:]}"
    if discord_url:
        await _send("Discord", discord_url, {
            "embeds": [{"title": title, "description": details, "color": 15158332 if event_type.lower() == "critical" else 15105570}],
            "allowed_mentions": {"parse": []}})     # model output must not be able to call everybody
    if telegram_token and telegram_chat:
        # Test output is full of characters that mean something in Markdown. A single one of them made Telegram refuse the message.
        await _send("Telegram", f"https://api.telegram.org/bot{telegram_token}/sendMessage", {
            "chat_id": telegram_chat, "text": f"<b>{html.escape(title)}</b>\n\n{html.escape(details)}", "parse_mode": "HTML"})


async def check_stalled_tasks(threshold_minutes: int = None):
    """
    Identifies tasks that have been in 'in_progress' for too long, marks them as 'stalled',
    and fires an alert.
    """
    if threshold_minutes is None:
        threshold_minutes = int(os.environ.get("SENTINEL_STALL_THRESHOLD_MINUTES", "25"))
        
    async with get_connection() as c:
        query = """
            SELECT id, title, project_id, updated_at, assigned_tool 
            FROM tasks 
            WHERE status = 'in_progress' AND claim_token IS NULL
            AND updated_at < NOW() - make_interval(mins => $1)
        """
        stalled = await c.fetch(query, threshold_minutes)
        
        for task in stalled:
            task_id = task['id']
            diff = datetime.now(timezone.utc) - task['updated_at']
            minutes_stalled = int(diff.total_seconds() // 60)
            
            msg = f"Task was stuck in 'in_progress' for {minutes_stalled}m (Threshold: {threshold_minutes}m)."
            
            await c.execute(
                """
                UPDATE tasks 
                SET status = 'stalled', result_summary = $1, updated_at = NOW() 
                WHERE id = $2
                """,
                msg, task_id
            )
            
            alert_details = (
                f"Task #{task_id}: {task['title']}\n"
                f"Project: {task['project_id']}\n"
                f"Assigned Tool: {task.get('assigned_tool', 'Unknown')}\n\n"
                f"{msg}"
            )
            await events.record(task_id, "status", "Stalled", msg, conn=c)
            await send_sentinel_alert("stalled", f"Task Stalled (> {threshold_minutes}m)", alert_details)


REVIEW_PROMPT = """You review a code change before it is merged. Judge only what the diff shows and what the task asks for.

Reject the change if:
1. It does not do what the task and its acceptance criteria ask for, or does it only partly.
2. It has a logic error, a missing import or a call to something that does not exist.
3. It leaves placeholders such as TODO, or removes behaviour that the task did not ask to remove.
4. Its tests do not check the new behaviour, or existing tests were weakened to make them pass.
5. It opens a security hole.

Do not reject for style, naming or taste, do not ask for extras, and do not reject for a problem that was there before this change. The tests were already run and passed.
Before you reject, check your reason against the diff once more. Name the exact line and an example of what goes wrong. If you cannot, approve.

Answer with JSON only: {"status": "APPROVED" or "REJECTED", "feedback": "what is wrong, in which file, and how to fix it", "proof": "..."}

"proof" is for a rejection of Python or JavaScript code, otherwise leave it empty: a complete test file of at most 15 lines that fails because of the mistake.
It is run in the folder tests, with pytest or with `node:test` and `node:assert`. Load the project's files as the project does, for example '../lib/x.js'."""


SECURITY_PROMPT = """You are the security reviewer. The change below touches logins, keys, payments or database queries.
Reject it only for a concrete security problem in the changed lines: injection, missing access checks, leaked secrets, weak cryptography,
unsafe handling of user input. Name the line, how it can be abused, and the fix. Do not reject for style or general advice.

Answer with JSON only: {"status": "APPROVED" or "REJECTED", "feedback": "..."}"""


async def review_change(task_text: str, diff: str, writer_family: str, role: str = "reviewer") -> tuple[bool | None, str, str, str]:
    """Ask a model of another family to review the change.

    Returns (approved, feedback, reviewer, proof). approved is None when no review happened. The proof is a test that shows the mistake,
    if the reviewer wrote one. NoModelAvailable is passed on.
    """
    messages = [
        {"role": "system", "content": SECURITY_PROMPT if role == "security" else REVIEW_PROMPT},
        {"role": "user", "content": f"{task_text}\n\nThe change:\n{diff}"},
    ]
    try:
        reply = await call_llm(messages, role=role, require_json=True, avoid_family=writer_family)
        data = parse_json_reply(reply.text)
        status = str(data.get("status", "")).upper()
        if status not in ("APPROVED", "REJECTED"):
            raise ValueError("The review has no clear result.")
        return status == "APPROVED", str(data.get("feedback") or "No reason given."), reply.model.id, _code(data.get("proof"))
    except NoModelAvailable:
        raise
    except Exception as e:
        # Without a review the change must not be merged automatically.
        return None, f"No independent review: {e}", "", ""


def _code(text) -> str:
    """The code of a proof. Some models put a fence around it."""
    text = text if isinstance(text, str) else ""
    return re.sub(r"^\s*```[^\n]*\n|\n?```\s*$", "", text).strip()


# The failures that were already reported, per project, so the same ones do not raise an alert every five minutes.
_reported_failures: dict[str, set[int]] = {}


async def detect_repeating_failures(project_id: str, threshold: int = 3) -> str | None:
    """
    Detects if a project has a systemic failure pattern (e.g., same test failing repeatedly).
    If threshold is reached, synthesizes a root-cause summary.
    """
    async with get_connection() as c:
        # Check failed or tests_failed tasks in the last 24h
        query = """
            SELECT id, title, result_summary, status 
            FROM tasks 
            WHERE project_id = $1 
            AND status IN ('failed', 'tests_failed') 
            AND updated_at > NOW() - INTERVAL '24 hours'
            ORDER BY updated_at DESC
        """
        recent_failures = await c.fetch(query, project_id)
        
    failed_ids = {f['id'] for f in recent_failures}
    if len(failed_ids) < threshold:
        _reported_failures.pop(project_id, None)
        return None
    if failed_ids <= _reported_failures.get(project_id, set()):
        return None
    _reported_failures[project_id] = failed_ids

    print(f"Sentinel: Systemic failure threshold reached for {project_id} ({len(recent_failures)} failures). Analyzing...")
    
    failure_log = "\n".join([
        f"Task #{f['id']} ({f['status']}): {f['title']}\nOutput:\n{f['result_summary']}\n"
        for f in recent_failures
    ])
    
    system_prompt = "You are a debugging expert. Analyze this log of recent task failures. Identify the root cause pattern (e.g. 'The database schema changed but the frontend is using old types'). Be very concise, 2-3 sentences max."
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": failure_log}
    ]
    
    root_cause = "No analysis: the LLM could not be reached."
    try:
        root_cause = (await call_llm(messages, role="watchdog", light=True)).text
    except Exception as e:
        print(f"Sentinel: Root cause analysis failed: {e}")

    await send_sentinel_alert("critical", f"Systemic Failure Pattern in {project_id}", (
        f"Project: {project_id}\n"
        f"Failure Count: {len(failed_ids)} in last 24h\n\n"
        f"**Root Cause Analysis:**\n{root_cause.strip()}"
    ))
    return root_cause.strip()

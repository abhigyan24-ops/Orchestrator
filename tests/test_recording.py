"""A whole job from the first message to the merge, and the file that the public replay page plays."""
import json

import pytest

from core import plans, recording, swarm, task_manager
from db.connection import transaction
from tests.local_github import URL
from tests.test_plans import client, head, quiet  # noqa: F401
from tests.test_run import BAD, FIX, YES, bench  # noqa: F401

PLAN = {"reply": "One step.", "question": "", "tasks": [
    {"title": "Add mul", "category": "backend", "brief": "Add mul(a, b).", "acceptance_criteria": "It multiplies.", "complexity_score": 3}]}


async def test_a_finished_job_becomes_a_recording_without_private_data(client, head, bench, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SOME_API_KEY", "a-very-private-value")
    head.answers = [PLAN]
    plan = await quiet(await plans.start("shop", URL, "Add mul. Ask me at someone@gmail.com, key ghp_abcdefghijklmnop1234, a-very-private-value"))
    address = f"/api/plans/{plan['id']}/recording"
    assert (await client.get(address)).status_code == 409                # not approved
    await plans.approve(plan["id"], plan["version"])
    assert (await client.get(address)).status_code == 409                # not finished
    bench.play([BAD, FIX], [YES])
    claimed = await task_manager.claim_for_swarm()
    await swarm.execute_task_with_swarm(*claimed)
    async with transaction() as c:
        await c.execute("INSERT INTO llm_calls (task_id, role, provider, model, ok, prompt_tokens, completion_tokens) VALUES ($1, 'backend', 'groq', 'glm-1', TRUE, 900, 100)", claimed[0])
        await c.execute("INSERT INTO runners (name, key_hash) VALUES ('Abhis-laptop', 'x')")
        await c.execute("INSERT INTO task_events (task_id, kind, message) VALUES ($1, 'plan', 'opencode on Abhis-laptop started to work')", claimed[0])

    answer = await client.get(address)
    assert answer.status_code == 200, answer.text
    film = answer.json()
    text = json.dumps(film)
    for private in ("gmail", "ghp_", "a-very-private-value", "Abhis", "orchestrator_task_", "claim_token"):
        assert private not in text, private
    kinds = [s["kind"] for s in film["steps"]]
    assert [k for k in kinds if k != "note"][:3] == ["you", "head", "approved"]
    assert "approved" in kinds and kinds.index("approved") < kinds.index("code") < kinds.index("analysis") < kinds.index("review") < kinds.index("pr")
    assert [s["at"] for s in film["steps"]] == sorted(s["at"] for s in film["steps"])
    assert any(s.get("title") == "opencode started to work" for s in film["steps"])
    assert film["tasks"][0]["status"] == "done" and film["tasks"][0]["pr"].startswith("https://github.com/") and film["tokens"] == 1000

    client.headers.pop("Authorization")
    assert (await client.get(address)).status_code == 401                # only the page is public
    page = await client.get("/replay/")
    assert page.status_code == 200 and "script-src" not in page.text and page.headers["Content-Security-Policy"].startswith("default-src 'self'")


@pytest.mark.parametrize("text,wanted", [
    ("Backend developer (groq/x) changed 2 files", "Backend developer (groq/x) changed 2 files"),
    ("codex on My PC (at home) (gpt-6) changed 1 file", "codex (gpt-6) changed 1 file"),
    ("rootdir: /tmp/orchestrator_task_7_ab12/tests", "rootdir: /work/tests"),
    (r"File C:\Users\somebody\x.py", r"File /home/user\x.py"),
    ("postgresql://me:pw123@host/db", "[address removed]host/db"),
    ("user@example.com is fine in a test", "user@example.com is fine in a test"),
    ("@pytest.mark.asyncio", "@pytest.mark.asyncio"),
])
def test_cleaning(text, wanted):
    assert recording.clean(text) == wanted


def test_long_texts_keep_their_beginning_and_their_end():
    short = recording.clean("a" + "x" * 50_000 + "z")
    assert len(short) < 9_000 and short[0] == "a" and short[-1] == "z"

"""Runs the whole team on a small practice repository on this computer. Nothing is sent to GitHub.

    python scripts/try_team.py                     uses the models from your settings
    LLM_PROVIDERS=ollama python scripts/try_team.py     only local models

It needs an empty database in TEST_DATABASE_URL, because its tables are created from scratch.
"""
import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FILES = {
    "shop/cart.py": (
        "class Cart:\n    def __init__(self):\n        self.items = []\n\n"
        "    def add(self, name, price, quantity=1):\n        self.items.append((name, price, quantity))\n\n"
        "    def total(self):\n        return sum(price * quantity for _, price, quantity in self.items)\n"
    ),
    "shop/__init__.py": "",
    "tests/test_cart.py": (
        "from shop.cart import Cart\n\n\ndef test_total():\n    cart = Cart()\n    cart.add('pen', 10, 3)\n    assert cart.total() == 30\n"
    ),
    "conftest.py": "",
    "README.md": "# Shop\n\nA small shopping cart.\n",
}
FEATURE = (
    "Customers can use discount codes. SAVE10 takes 10 percent off the total, SAVE25 takes 25 percent off, but only when the cart "
    "is worth 100 or more. An unknown code raises a ValueError. Also mention the codes in the README."
)


async def main() -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        sys.exit("Set TEST_DATABASE_URL to an empty database first.")
    os.environ["DATABASE_URL"] = url
    from core import context_manager, events, planner, swarm, task_manager, workers
    from core.router import router
    from db.connection import apply_schema, close_pool, get_connection, init_pool
    from tests.local_github import URL, LocalGitHub, git, make_remote

    folder = Path(tempfile.mkdtemp(prefix="try_team_"))
    remote = make_remote(folder, FILES)
    os.environ["GIT_CONFIG_GLOBAL"] = str(folder / "gitconfig")
    swarm.GitAgent = workers.GitAgent = planner.GitAgent = LocalGitHub

    await init_pool()
    await apply_schema()
    async with get_connection() as conn:
        if await conn.fetchval("SELECT COUNT(*) FROM tasks"):
            sys.exit("This database already has tasks. Use an empty one.")
    await router.ready()
    print("Models:", ", ".join(m.id for m in router.candidates()) or "none")

    start = time.monotonic()
    try:
        await context_manager.upsert_context("shop", architecture="Python package `shop`, tests with pytest.")
        tasks = await planner.plan_feature("shop", FEATURE, URL)
        for t in tasks:
            print(f"\nPlanned #{t.id} [{t.category}, {t.complexity_score}/5, after {t.dependencies or 'nothing'}] {t.title}\n   {t.brief or t.description}")
        while claim := await task_manager.claim_for_swarm():
            print(f"\n=== Task #{claim[0]} ===")
            await swarm.execute_task_with_swarm(*claim)
            for e in await events.history(claim[0]):
                print(f"  {e['message']}")
        print(f"\nAfter {time.monotonic() - start:.0f} seconds:")
        for t in tasks:
            t = await task_manager.get_task(t.id)
            print(f"  #{t.id} {t.status.value}: {t.title}")
        print("\nThe main branch now:\n" + git("log", "--oneline", "main", cwd=remote))
        for path in git("ls-tree", "-r", "--name-only", "main", cwd=remote).splitlines():
            if git("show", f"main:{path}", cwd=remote) != FILES.get(path, "\0").strip():
                print(f"\n--- {path}\n" + git("show", f"main:{path}", cwd=remote))
        async with get_connection() as conn:
            for r in await conn.fetch("SELECT role, model, COUNT(*) n, SUM(prompt_tokens + completion_tokens) t, ROUND(SUM(duration_ms) / 1000.0) s "
                                      "FROM llm_calls GROUP BY 1, 2 ORDER BY MIN(id)"):
                print(f"  {r['role']}: {r['model']}, {r['n']} calls, {r['t']} tokens, {r['s']} s")
    finally:
        await close_pool()


asyncio.run(main())

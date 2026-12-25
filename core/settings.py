"""Switches that survive a restart, stored in the database."""
from db.connection import transaction

DEFAULTS = {"swarm_enabled": False, "auto_merge": True, "agents_easy": False}


async def get(name: str) -> bool:
    async with transaction() as c:
        value = await c.fetchval("SELECT value FROM app_settings WHERE key = $1", name)
    return DEFAULTS[name] if value is None else value == "true"


async def put(name: str, value: bool) -> None:
    if name not in DEFAULTS:
        raise ValueError(f"Unknown setting: {name}")
    async with transaction() as c:
        await c.execute(
            "INSERT INTO app_settings (key, value) VALUES ($1, $2) ON CONFLICT (key) DO UPDATE SET value = $2",
            name, "true" if value else "false",
        )

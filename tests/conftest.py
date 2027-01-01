import os
import pytest
import pytest_asyncio
import asyncpg
from typing import AsyncGenerator
from dotenv import load_dotenv

from core import key_check, pm_llm
from mcp_server import auth
from db.connection import init_pool, close_pool, apply_schema, apply_seed

# Load environment variables for testing
load_dotenv()


# Everything that describes the tables. A test that changes any of it gets the next one a database built from nothing.
SHAPE = """SELECT md5(string_agg(line, ',' ORDER BY line)) FROM (
    SELECT concat_ws(' ', table_name, column_name, data_type, is_nullable, column_default) AS line FROM information_schema.columns WHERE table_schema = 'public'
    UNION ALL SELECT conrelid::regclass || pg_get_constraintdef(oid) || convalidated FROM pg_constraint WHERE connamespace = 'public'::regnamespace
    UNION ALL SELECT indexdef FROM pg_indexes WHERE schemaname = 'public'
    UNION ALL SELECT tgname || pg_get_triggerdef(oid) || tgenabled::text FROM pg_trigger WHERE NOT tgisinternal
    UNION ALL SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND prokind IN ('f', 'p')
    UNION ALL SELECT name FROM schema_migrations) all_lines"""
_built: dict[str, str] = {}


async def _empty_database(conn: asyncpg.Connection, url: str) -> None:
    """The tables as they are at the start. Building them again for every test takes most of the time, and so does TRUNCATE, which makes new files."""
    if url in _built and await conn.fetchval("SELECT to_regclass('public.schema_migrations') IS NOT NULL") and await conn.fetchval(SHAPE) == _built[url]:
        tables = await conn.fetch("SELECT quote_ident(tablename) AS name FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")
        async with conn.transaction():
            await conn.execute("SET LOCAL session_replication_role = replica")       # in any order, whatever points at whatever
            await conn.execute("; ".join(f"DELETE FROM {t['name']}" for t in tables))
            await conn.execute("SELECT setval(format('%I.%I', schemaname, sequencename)::regclass, start_value, false) FROM pg_sequences WHERE schemaname = 'public'")
        await apply_seed(conn)
        return
    await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    await apply_schema(conn)
    await apply_seed(conn)
    _built[url] = await conn.fetchval(SHAPE)


@pytest_asyncio.fixture(autouse=True)
async def db_pool(request) -> AsyncGenerator[asyncpg.Pool, None]:
    """Initialize the connection pool with the TEST_DATABASE_URL for the test session."""
    if getattr(request.module, "NO_DATABASE", False):       # a file of tests that only work with text
        yield None
        return
    test_db_url = os.environ.get("TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("TEST_DATABASE_URL environment variable is not set.")
    
    # Ensure encryption key is set for tests
    if not os.environ.get("ENCRYPTION_KEY"):
        from cryptography.fernet import Fernet
        os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()

    pool = await init_pool(test_db_url)
    
    async with pool.acquire() as conn:
        await _empty_database(conn, test_db_url)

    yield pool
    
    await close_pool()


@pytest_asyncio.fixture
async def db_conn(db_pool: asyncpg.Pool) -> AsyncGenerator[asyncpg.Connection, None]:
    """Provide a database connection wrapped in a transaction that rolls back after the test."""
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


@pytest.fixture(autouse=True)
def no_real_providers(monkeypatch):
    """Tests never reach a real provider or channel, whatever is in .env or the environment."""
    monkeypatch.setattr("core.swarm.EXAMINER", False)       # it asks a model of its own, see test_examiner.py
    monkeypatch.setenv("LLM_PROVIDERS", "none")
    monkeypatch.setattr(pm_llm, "SHORT_WAIT_SECONDS", 0)
    monkeypatch.setattr(auth, "_wrong", {})                 # all tests come from the same address
    monkeypatch.setattr(key_check, "ASK", {name: (label, "http://127.0.0.1:1") for name, (label, _) in key_check.ASK.items()})
    for name in ("DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN"):
        monkeypatch.setenv(name, "")

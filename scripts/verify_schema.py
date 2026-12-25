"""Brings the database in DATABASE_URL up to date and shows what is in it. The server does the same at startup.

    python scripts/verify_schema.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv

load_dotenv()

from db.connection import apply_schema, close_pool, get_connection, init_pool


async def main() -> None:
    await init_pool()
    try:
        applied = await apply_schema()
        print("Applied:", ", ".join(applied) or "nothing, the database was up to date")
        async with get_connection() as conn:
            tables = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")
            for (table,) in tables:
                print(f"  {table}: {await conn.fetchval(f'SELECT COUNT(*) FROM {table}')} rows")
    finally:
        await close_pool()


asyncio.run(main())

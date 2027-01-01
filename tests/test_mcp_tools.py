"""What a connected coding tool sees of this server."""
import json

import pytest
from fastmcp import Client

import mcp_server.tools  # noqa: F401
from core import task_manager
from mcp_server.server import mcp

pytestmark = pytest.mark.asyncio


async def test_every_tool_and_every_value_is_explained():
    async with Client(mcp) as client:
        tools = await client.list_tools()
    assert len(tools) == 12
    for tool in tools:
        values = tool.input_schema["properties"]
        assert len(tool.description) > 50 and not [name for name, v in values.items() if len(v.get("description", "")) < 10], tool.name
    create = next(t for t in tools if t.name == "create_task").input_schema
    assert "testing" in create["properties"]["category"]["description"] and set(create["required"]) == {"project_id", "title", "category"}


async def test_a_long_list_keeps_the_newest_tasks(db_pool):
    made = [await task_manager.add_task("p", f"Task {n}", "backend") for n in range(5)]
    async with Client(mcp) as client:
        answer = await client.call_tool("list_tasks", {"project_id": "p", "limit": 3})
    assert [t["id"] for t in json.loads(answer.content[0].text)] == [t.id for t in made[2:]]

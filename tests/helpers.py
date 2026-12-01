import asyncio
from pathlib import Path

import anyio
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from mcp_server import db
from mcp_server.server import build_server

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = REPO_ROOT / "data" / "brokerage.db"


def with_client_session(client_id, body):
    async def run():
        server = build_server(db.ClientSession(client_id, DB_PATH))
        lowlevel = server._lowlevel_server
        async with create_client_server_memory_streams() as (client_streams, server_streams):
            async with anyio.create_task_group() as tg:
                tg.start_soon(
                    lowlevel.run, *server_streams, lowlevel.create_initialization_options()
                )
                async with ClientSession(*client_streams) as client:
                    await client.initialize()
                    await body(client)
                tg.cancel_scope.cancel()

    asyncio.run(run())


def call_ok(client_id, tool, arguments=None):
    async def body(client):
        result = await client.call_tool(tool, arguments or {})
        assert not result.is_error, [c.text for c in result.content]
        body.result = result.structured_content

    with_client_session(client_id, body)
    return body.result


def call_err(client_id, tool, arguments=None):
    async def body(client):
        result = await client.call_tool(tool, arguments or {})
        assert result.is_error
        body.text = "\n".join(c.text for c in result.content)

    with_client_session(client_id, body)
    return body.text
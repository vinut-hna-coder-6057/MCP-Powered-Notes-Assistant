import asyncio

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

SERVER_URL = "http://127.0.0.1:8000/mcp"


async def main():
    print("Connecting to MCP server...")

    async with streamable_http_client(SERVER_URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            print("MCP CONNECTED")

            result = await session.list_tools()

            print("Available tools:")
            for tool in result.tools:
                print("-", tool.name)


if __name__ == "__main__":
    asyncio.run(main())
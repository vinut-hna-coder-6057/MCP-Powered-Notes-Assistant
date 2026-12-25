import asyncio

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

SERVER_URL = "http://127.0.0.1:8000/mcp"


async def main():
    async with streamable_http_client(SERVER_URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            result = await session.call_tool(
                "add_numbers",
                arguments={"a": 25, "b": 35},
            )

            print("Tool execution result:")
            print(result)


if __name__ == "__main__":
    asyncio.run(main())
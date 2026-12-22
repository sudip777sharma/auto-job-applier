import asyncio
import json

from langchain.mcp import MCPAdapter

MCP_URL = "http://127.0.0.1:8931/mcp"


async def main():

    print("Connecting to local Playwright MCP...")

    async with MCPAdapter(MCP_URL) as adapter:

        tools = await adapter.list_tools()

        print(f"\nDiscovered {len(tools)} tools\n")

        for index, tool in enumerate(tools, start=1):

            print(f"{index}. {tool.name}")
            print(f"   {tool.description[:180]}")

            print(
                "   Arguments:",
                json.dumps(tool.args, ensure_ascii=False)
            )

            print()


if __name__ == "__main__":
    asyncio.run(main())

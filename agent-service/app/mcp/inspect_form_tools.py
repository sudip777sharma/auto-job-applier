import asyncio
import json

from langchain.mcp import MCPAdapter

MCP_URL = "http://127.0.0.1:8931/mcp"

REQUIRED = {
    "browser_fill_form",
    "browser_select_option",
    "browser_file_upload",
    "browser_click",
    "browser_snapshot",
    "browser_wait_for",
}


async def main():

    async with MCPAdapter(MCP_URL) as adapter:

        tools = await adapter.list_tools()

        for tool in tools:

            if tool.name in REQUIRED:

                print("\n" + "=" * 60)
                print("TOOL:", tool.name)
                print("DESCRIPTION:", tool.description)
                print("INPUT SCHEMA:")

                print(json.dumps(
                    tool.args,
                    indent=2,
                    ensure_ascii=False
                ))


if __name__ == "__main__":
    asyncio.run(main())

import asyncio
from langchain.mcp import MCPAdapter

async def main():
    async with MCPAdapter("http://127.0.0.1:8931/mcp") as adapter:
        tools = await adapter.list_tools()

        print("\nPLAYWRIGHT TOOL INVENTORY\n")

        for tool in tools:
            print(tool.name)

        print(f"\nTOTAL: {len(tools)}")

if __name__ == "__main__":
    asyncio.run(main())

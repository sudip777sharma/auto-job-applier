import asyncio
import json

from langchain.mcp import MCPAdapter
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama

from langgraph.graph import START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from app.state import AgentState


MCP_URL = "http://127.0.0.1:8931/mcp"

ALLOWED_TOOLS = {
    "browser_navigate",
    "browser_snapshot",
}


async def main():

    print("Connecting to Playwright MCP...")

    async with MCPAdapter(MCP_URL) as adapter:

        available_tools = await adapter.list_tools()

        tools = [
            tool for tool in available_tools
            if tool.name in ALLOWED_TOOLS
        ]

        if len(tools) != len(ALLOWED_TOOLS):
            raise RuntimeError(
                "Required browser tools are missing."
            )

        print("\nTools exposed to Qwen:")

        for tool in tools:
            print(f"- {tool.name}")

        model = ChatOllama(
            model="qwen3:4b",
            base_url="http://localhost:11434",
            temperature=0
        )

        model_with_tools = model.bind_tools(tools)

        async def assistant(state: AgentState):

            system = SystemMessage(
                content="""
                You are the browser automation agent.

                For this test:
                1. Navigate only to https://example.com.
                2. Take a browser snapshot.
                3. Report the main heading and page content.

                You must use browser tools.
                Do not click anything.
                Do not submit forms.
                Do not navigate to another website.

                Only report information observed from tools.
                """
            )

            response = await model_with_tools.ainvoke(
                [system] + state["messages"]
            )

            return {"messages": [response]}

        builder = StateGraph(AgentState)

        builder.add_node("assistant", assistant)
        builder.add_node("tools", ToolNode(tools))

        builder.add_edge(START, "assistant")

        builder.add_conditional_edges(
            "assistant",
            tools_condition
        )

        builder.add_edge("tools", "assistant")

        agent = builder.compile()

        print("\nStarting browser agent...\n")

        result = await agent.ainvoke(
            {
                "messages": [
                    HumanMessage(
                        content=(
                            "Open https://example.com, "
                            "inspect it and report its "
                            "main heading."
                        )
                    )
                ]
            },
            config={"recursion_limit": 10}
        )

        tool_calls = []
        tool_results = []

        for message in result["messages"]:

            if getattr(message, "tool_calls", None):
                for call in message.tool_calls:
                    tool_calls.append(call["name"])

            if message.type == "tool":
                tool_results.append(message)

            print(f"\n--- {message.type.upper()} ---")

            if message.content:
                content = message.content

                if not isinstance(content, str):
                    content = json.dumps(
                        content,
                        indent=2,
                        default=str
                    )

                print(content[:5000])

        print("\nExecuted tools:", tool_calls)

        required = {
            "browser_navigate",
            "browser_snapshot"
        }

        if not required.issubset(set(tool_calls)):
            raise RuntimeError(
                "Expected browser navigation and snapshot "
                "were not both executed."
            )

        if not tool_results:
            raise RuntimeError("No browser results received.")

        print("\nSUCCESS: Qwen controlled the browser through MCP.")


if __name__ == "__main__":
    asyncio.run(main())

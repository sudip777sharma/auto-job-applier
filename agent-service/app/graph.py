import os

from langchain_core.messages import SystemMessage
from langchain_ollama import ChatOllama

from langgraph.graph import START, StateGraph
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.prebuilt import ToolNode, tools_condition

from app.state import AgentState
from app.tools import inspect_local_runtime


def build_agent():

    tools = [inspect_local_runtime]

    model = ChatOllama(
        model=os.getenv("OLLAMA_MODEL", "qwen3:4b"),
        base_url=os.getenv(
            "OLLAMA_BASE_URL",
            "http://localhost:11434"
        ),
        temperature=0
    )

    model_with_tools = model.bind_tools(tools)

    def assistant(state: AgentState):

        system_message = SystemMessage(
            content="""
            You are the local Auto Job Applier agent.

            You must follow the user's instructions.

            When asked to inspect the Python runtime,
            call inspect_local_runtime.

            Never claim that a tool executed unless
            you received its actual result.

            Explain the result clearly.
            """
        )

        response = model_with_tools.invoke(
            [system_message] + state["messages"]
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

    return builder.compile(
        checkpointer=InMemorySaver()
    )

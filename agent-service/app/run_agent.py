from langchain_core.messages import (
    HumanMessage,
    ToolMessage
)

from app.graph import build_agent


def main():

    print("Starting Auto Job Applier Agent...")

    agent = build_agent()

    result = agent.invoke(
        {
            "messages": [
                HumanMessage(
                    content=(
                        "Inspect the local Python runtime. "
                        "You must use the inspect_local_runtime "
                        "tool before answering."
                    )
                )
            ]
        },
        config={
            "configurable": {
                "thread_id": "local-tool-smoke-test"
            },
            "recursion_limit": 8
        }
    )

    tool_results = []

    for message in result["messages"]:

        print(f"\n--- {message.type.upper()} ---")

        if getattr(message, "tool_calls", None):
            print("Requested tools:", message.tool_calls)

        if message.content:
            print(message.content)

        if isinstance(message, ToolMessage):
            tool_results.append(message)

    if not tool_results:
        raise RuntimeError(
            "Qwen did not execute the diagnostic tool."
        )

    print("\nSUCCESS: Tool calling workflow completed.")


if __name__ == "__main__":
    main()

import asyncio
import json

from langchain.mcp import MCPAdapter

MCP_URL = "http://127.0.0.1:8931/mcp"

TEST_URL = "http://127.0.0.1:8765/job-application.html"


def show_result(title, result):
    print(f"\n--- {title} ---")

    if isinstance(result, str):
        print(result)
    else:
        print(json.dumps(
            result,
            indent=2,
            ensure_ascii=False,
            default=str
        ))


async def main():

    async with MCPAdapter(MCP_URL) as adapter:

        available = await adapter.list_tools()

        tools = {
            tool.name: tool
            for tool in available
        }

        required = {
            "browser_navigate",
            "browser_snapshot",
            "browser_fill_form"
        }

        missing = required - tools.keys()

        if missing:
            raise RuntimeError(
                f"Missing MCP tools: {missing}"
            )

        print("1. Opening local application form")

        result = await tools["browser_navigate"].ainvoke({
            "url": TEST_URL
        })

        show_result("Navigation", result)

        print("\n2. Inspecting application fields")

        result = await tools["browser_snapshot"].ainvoke({
            "boxes": True
        })

        show_result("Before filling", result)

        print("\n3. Preparing all field values")

        fields = [
            {
                "target": "#name",
                "name": "Full Name",
                "type": "textbox",
                "value": "Demo Candidate"
            },
            {
                "target": "#email",
                "name": "Email",
                "type": "textbox",
                "value": "candidate@example.com"
            },
            {
                "target": "#experience",
                "name": "Years of Experience",
                "type": "textbox",
                "value": "2"
            },
            {
                "target": "#location",
                "name": "Preferred Location",
                "type": "combobox",
                "value": "Pune"
            },
            {
                "target": "#java",
                "name": "Java",
                "type": "checkbox",
                "value": "true"
            },
            {
                "target": "#spring",
                "name": "Spring Boot",
                "type": "checkbox",
                "value": "true"
            },
            {
                "target": "#notice",
                "name": "Notice Period",
                "type": "textbox",
                "value": "60 days"
            },
            {
                "target": "#reason",
                "name": "Why are you interested?",
                "type": "textbox",
                "value": "This is a local form filling test."
            }
        ]

        print(f"Prepared {len(fields)} fields.")

        print("\n4. Filling all fields in one operation")

        result = await tools["browser_fill_form"].ainvoke({
            "fields": fields
        })

        show_result("Fill result", result)

        print("\n5. Verifying the form")

        result = await tools["browser_snapshot"].ainvoke({
            "boxes": True
        })

        show_result("After filling", result)

        print("\nFORM FILLING TEST FINISHED")
        print("No submission was performed.")


if __name__ == "__main__":
    asyncio.run(main())

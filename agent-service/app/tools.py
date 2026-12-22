import json
import platform
import sys
from typing import Literal

from langchain.tools import tool


@tool
def inspect_local_runtime(
    component: Literal["python_runtime"]
) -> str:
    """Inspect the local Python runtime.

    Args:
        component: The component to inspect. Use python_runtime.
    """
    if component != "python_runtime":
        raise ValueError("Unsupported component")

    result = {
        "status": "healthy",
        "component": component,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "python_executable": sys.executable,
        "execution_location": "local_machine"
    }

    return json.dumps(result, indent=2)

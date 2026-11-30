"""DevAgent — read_file tool.

Reads the full text of a file and returns it as a ToolResult.

The path boundary check is performed by Permission & Approval before
this function is ever called — the tool trusts that any path it receives
has already been validated (FR-TOOL-09, architecture section 4.2 step 1).
"""

from __future__ import annotations

from typing import Any

from devagent.models import Config, ToolResult


def read_file(args: dict[str, Any], config: Config) -> ToolResult:
    """Read a file and return its full text content (FR-TOOL-02).

    args["path"]: file path to read (already boundary-checked by P&A).
    Returns is_error=True if the file is not found or not readable.
    """
    path: str = args.get("path", "")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read()
        return ToolResult(tool_use_id="", content=content, is_error=False)
    except FileNotFoundError:
        return ToolResult(
            tool_use_id="",
            content=f"file not found: {path}",
            is_error=True,
        )
    except PermissionError:
        return ToolResult(
            tool_use_id="",
            content=f"permission denied reading file: {path}",
            is_error=True,
        )
    except OSError as exc:
        return ToolResult(
            tool_use_id="",
            content=f"error reading file {path}: {exc}",
            is_error=True,
        )


# JSON schema for the Anthropic tool-definitions array (FR-TOOL-01)
READ_FILE_SCHEMA: dict[str, Any] = {
    "name": "read_file",
    "description": (
        "Read the full text content of a file at the given path. "
        "The path must be inside the working directory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Absolute or relative path to the file to read.",
            }
        },
        "required": ["path"],
    },
}


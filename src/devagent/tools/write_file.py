"""DevAgent — write_file tool (Task 2).

Creates or overwrites a file.  Parent directories are created automatically.
Requires approval before any filesystem change occurs (FR-TOOL-03).

The path boundary check and approval gate are handled by Permission & Approval
before this function is ever called.  The tool trusts the path is valid.
"""

from __future__ import annotations

import os
from typing import Any

from devagent.models import Config, ToolResult


def write_file(args: dict[str, Any], config: Config) -> ToolResult:
    """Write content to a file, creating parent directories as needed (FR-TOOL-03).

    args["path"]:    destination file path (already boundary-checked by P&A)
    args["content"]: string to write

    Returns is_error=True only on filesystem failure (not on approval denial —
    approval denial never reaches this function).
    """
    path: str = args.get("path", "")
    content: str = args.get("content", "")

    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return ToolResult(
            tool_use_id="",
            content=f"wrote {len(content):,} characters to {path}",
            is_error=False,
        )
    except PermissionError as exc:
        return ToolResult(
            tool_use_id="",
            content=f"permission denied writing to {path}: {exc}",
            is_error=True,
        )
    except OSError as exc:
        return ToolResult(
            tool_use_id="",
            content=f"error writing file {path}: {exc}",
            is_error=True,
        )


# JSON schema for the Anthropic tool-definitions array (FR-TOOL-01)
WRITE_FILE_SCHEMA: dict[str, Any] = {
    "name": "write_file",
    "description": (
        "Create or overwrite a file at the given path with the provided content. "
        "Parent directories are created automatically. "
        "Requires user approval before writing. "
        "The path must be inside the working directory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Absolute or relative path of the file to write.",
            },
            "content": {
                "type": "string",
                "description": "Full content to write to the file.",
            },
        },
        "required": ["path", "content"],
    },
}


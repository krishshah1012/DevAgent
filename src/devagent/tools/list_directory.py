"""DevAgent — list_directory tool (Task 2).

Lists immediate children of a directory with name and type.
Auto-approved; requires no user confirmation (FR-TOOL-04).
"""

from __future__ import annotations

import os
from typing import Any

from devagent.models import Config, ToolResult
from devagent.tools.utils import truncate_output


def list_directory(args: dict[str, Any], config: Config) -> ToolResult:
    """List the immediate children of a directory (FR-TOOL-04).

    args["path"]: directory path (already boundary-checked by P&A)

    Returns a text listing of entries, each labeled 'file' or 'directory'.
    Output is capped at config.tool_output_cap_chars (FR-CTX-04).
    """
    path: str = args.get("path", "")

    try:
        entries = sorted(os.scandir(path), key=lambda e: (not e.is_dir(), e.name))
    except FileNotFoundError:
        return ToolResult(
            tool_use_id="",
            content=f"directory not found: {path}",
            is_error=True,
        )
    except NotADirectoryError:
        return ToolResult(
            tool_use_id="",
            content=f"not a directory: {path}",
            is_error=True,
        )
    except PermissionError as exc:
        return ToolResult(
            tool_use_id="",
            content=f"permission denied reading directory {path}: {exc}",
            is_error=True,
        )
    except OSError as exc:
        return ToolResult(
            tool_use_id="",
            content=f"error listing directory {path}: {exc}",
            is_error=True,
        )

    if not entries:
        return ToolResult(tool_use_id="", content="(empty directory)", is_error=False)

    lines = []
    for entry in entries:
        kind = "directory" if entry.is_dir(follow_symlinks=False) else "file"
        lines.append(f"{kind}  {entry.name}")

    raw = "\n".join(lines)
    text, _ = truncate_output(raw, config.tool_output_cap_chars)
    return ToolResult(tool_use_id="", content=text, is_error=False)


# JSON schema for the Anthropic tool-definitions array (FR-TOOL-01)
LIST_DIRECTORY_SCHEMA: dict[str, Any] = {
    "name": "list_directory",
    "description": (
        "List the immediate children of a directory, labeled as 'file' or 'directory'. "
        "Does not recurse into subdirectories. "
        "The path must be inside the working directory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Absolute or relative path of the directory to list.",
            }
        },
        "required": ["path"],
    },
}


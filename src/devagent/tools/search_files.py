"""DevAgent — search_files tool (Task 2).

Searches files in a directory for a pattern (regex or glob).
Returns matching file paths with matching line and line number.
Auto-approved; requires no user confirmation (FR-TOOL-05).
"""

from __future__ import annotations

import fnmatch
import os
import re
from typing import Any

from devagent.models import Config, ToolResult
from devagent.tools.utils import truncate_output


def search_files(args: dict[str, Any], config: Config) -> ToolResult:
    """Search files for a pattern, returning matches with line numbers (FR-TOOL-05).

    args["pattern"]:   glob or regex string to match against file lines
    args["directory"]: directory to search (defaults to config.working_dir)

    Strategy: try to compile pattern as a regex first; if compilation fails,
    treat it as a glob and convert to regex with fnmatch.translate().
    Output is capped at config.tool_output_cap_chars (FR-CTX-04).
    There is no separate match-count limit (FR-TOOL-05).
    """
    pattern: str = args.get("pattern", "")
    directory: str = args.get("directory", str(config.working_dir))

    # Compile pattern — try regex first, fall back to glob
    try:
        compiled = re.compile(pattern)
    except re.error:
        # Not a valid regex — treat as glob pattern (FR-TOOL-05)
        compiled = re.compile(fnmatch.translate(pattern))

    lines_out: list[str] = []

    # Check existence upfront — os.walk() silently returns nothing for a missing dir,
    # which would give the model a misleading "no matches" instead of an error (FR-TOOL-05).
    if not os.path.isdir(directory):
        return ToolResult(
            tool_use_id="",
            content=f"directory not found: {directory}",
            is_error=True,
        )

    try:
        for root, dirs, files in os.walk(directory):
            # Sort for deterministic output; skip hidden dirs like .git
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for fname in sorted(files):
                fpath = os.path.join(root, fname)
                try:
                    with open(fpath, "r", encoding="utf-8", errors="replace") as fh:
                        for lineno, line in enumerate(fh, start=1):
                            if compiled.search(line):
                                rel = os.path.relpath(fpath, directory)
                                lines_out.append(f"{rel}:{lineno}: {line.rstrip()}")
                except (PermissionError, OSError):
                    # Skip unreadable files silently — model can note it's missing
                    pass
    except FileNotFoundError:
        return ToolResult(
            tool_use_id="",
            content=f"directory not found: {directory}",
            is_error=True,
        )
    except PermissionError as exc:
        return ToolResult(
            tool_use_id="",
            content=f"permission denied searching {directory}: {exc}",
            is_error=True,
        )

    if not lines_out:
        return ToolResult(
            tool_use_id="",
            content=f"no matches found for pattern {pattern!r} in {directory}",
            is_error=False,
        )

    raw = "\n".join(lines_out)
    text, _ = truncate_output(raw, config.tool_output_cap_chars)
    return ToolResult(tool_use_id="", content=text, is_error=False)


# JSON schema for the Anthropic tool-definitions array (FR-TOOL-01)
SEARCH_FILES_SCHEMA: dict[str, Any] = {
    "name": "search_files",
    "description": (
        "Search files in a directory for a pattern (regex or glob) and return "
        "matching lines with file path and line number. "
        "Does not require approval. "
        "The directory must be inside the working directory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "Regex or glob pattern to match against file lines.",
            },
            "directory": {
                "type": "string",
                "description": (
                    "Directory to search recursively. "
                    "Defaults to the agent working directory."
                ),
            },
        },
        "required": ["pattern"],
    },
}


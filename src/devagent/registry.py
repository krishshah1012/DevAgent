"""DevAgent — Tool Registry.

One entry per tool (NFR-MAINT-01).  Adding a new tool requires:
  1. Creating the tool function in devagent/tools/<name>.py
  2. Creating a ToolEntry and calling registry.register()
  3. No other components need to change.

The registry exposes two public methods:
  get_schemas()  → list[dict]  for the API call
  execute(name, args, config)  → ToolResult  for dispatch
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal

from devagent.models import Config, ToolResult


@dataclass
class ToolEntry:
    """Metadata and implementation for one tool (NFR-MAINT-01).

    name: tool name as the model will see it
    function: callable(args: dict, config: Config) → ToolResult
    approval_category: "auto" (no prompt) or "requires" (needs approval)
    path_arg_names: argument keys whose values are file/dir paths;
        Permission & Approval uses these to enforce the working-dir boundary
    json_schema: Anthropic tool-definition dict (passed to the API)
    """

    name: str
    function: Callable[[dict[str, Any], Config], ToolResult]
    approval_category: Literal["auto", "requires"]
    path_arg_names: list[str]
    json_schema: dict[str, Any]


class ToolRegistry:
    """Maps tool name → ToolEntry.

    Provides get_schemas() for building API requests and execute() for
    dispatching tool calls returned by the model.
    """

    def __init__(self) -> None:
        self._tools: dict[str, ToolEntry] = {}

    def register(self, entry: ToolEntry) -> None:
        """Add a tool to the registry.  Raises ValueError on duplicate name."""
        if entry.name in self._tools:
            raise ValueError(f"Tool already registered: {entry.name!r}")
        self._tools[entry.name] = entry

    def get(self, name: str) -> ToolEntry | None:
        """Return the ToolEntry for name, or None if unknown."""
        return self._tools.get(name)

    def get_schemas(self) -> list[dict[str, Any]]:
        """Return the list of tool-definition dicts to pass to the API."""
        return [entry.json_schema for entry in self._tools.values()]

    def execute(self, name: str, args: dict[str, Any], config: Config) -> ToolResult:
        """Call the named tool and return its ToolResult.

        Returns an error ToolResult for unknown tool names (FR-LOOP-05).
        Does NOT enforce permissions — that is the loop's job via Permission
        & Approval before this method is called.
        """
        entry = self._tools.get(name)
        if entry is None:
            return ToolResult(
                tool_use_id="",  # filled by caller
                content=f"unknown tool: {name}",
                is_error=True,
            )
        return entry.function(args, config)


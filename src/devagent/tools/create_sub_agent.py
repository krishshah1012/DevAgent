"""DevAgent — create_sub_agent tool (Task 4).

Defines the tool schema, standalone guard, and result-formatting helper for
spawning isolated read-only sub-agents (FR-TOOL-10, FR-SUB-01..06).

In normal execution the Agent Loop intercepts approved create_sub_agent calls
within a response turn and fans them out concurrently via SubAgentRunner.
"""

from __future__ import annotations

import json
from typing import Any

from devagent.models import Config, SubAgentResult, ToolResult


def subagent_result_to_tool_result(
    result: SubAgentResult,
    turns_completed: int = 0,
    tool_use_id: str = "",
) -> ToolResult:
    """Convert a SubAgentResult into the ToolResult returned to the parent loop.

    On success, returns only the sub-agent's final answer text (FR-SUB-05).
    On failure, returns structured JSON with error and turns_completed (FR-SUB-06).
    """
    if result.error is None:
        return ToolResult(
            tool_use_id=tool_use_id,
            content=result.final_answer,
            is_error=False,
        )
    return ToolResult(
        tool_use_id=tool_use_id,
        content=json.dumps({"error": result.error, "turns_completed": turns_completed}),
        is_error=True,
    )


def create_sub_agent(args: dict[str, Any], config: Config) -> ToolResult:
    """Tool entry stub for direct registry calls outside loop fan-out.

    Sub-agent execution requires the parent loop's provider and emitter; the
    Agent Loop dispatches approved create_sub_agent calls as a concurrent batch.
    """
    task = str(args.get("task", "")).strip()
    if not task:
        return ToolResult(
            tool_use_id="",
            content="missing required argument: task",
            is_error=True,
        )
    return ToolResult(
        tool_use_id="",
        content="create_sub_agent must be dispatched through the Agent Loop fan-out runner",
        is_error=True,
    )


# JSON schema for the Anthropic tool-definitions array (FR-TOOL-01, FR-TOOL-10)
CREATE_SUB_AGENT_SCHEMA: dict[str, Any] = {
    "name": "create_sub_agent",
    "description": (
        "Spawn an isolated read-only research sub-agent with its own empty "
        "conversation history to investigate a focused task and return its final answer. "
        "The sub-agent can only use read_file, list_directory, and search_files. "
        "Multiple create_sub_agent calls in a single response run in parallel."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "task": {
                "type": "string",
                "description": "Self-contained natural-language task description for the sub-agent.",
            }
        },
        "required": ["task"],
    },
}


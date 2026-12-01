"""DevAgent — shared data structures.

Every field name and type here is a contract used by all tasks.
Do not rename or remove fields without updating progress.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Config:
    """All runtime settings.  Produced by Config Loader; immutable after startup.

    Fields mirror FR-CFG-02 exactly, plus resolved working_dir, api_key,
    and the is_subagent flag used by the recursion guard (FR-SUB-04).
    The api_key is stored here but must never be written to any log,
    event payload, or terminal output (NFR-SAFE-02).
    """

    model: str
    max_turns: int
    context_window: int
    max_output_tokens_reserved: int
    context_warn_pct: float
    context_stop_pct: float
    tool_output_cap_chars: int
    shell_output_cap_bytes: int
    shell_timeout_seconds: int
    summarization_keep_turns: int
    max_subagent_concurrency: int
    skip_approval: bool
    approval_required: tuple[str, ...]  # frozenset-like; use tuple for frozen compat
    log_file: str
    shell_blocklist: tuple[str, ...]
    working_dir: Path
    api_key: str
    is_subagent: bool = False


@dataclass
class Message:
    """One message in the conversation history.

    role is "user" | "assistant".
    content is a plain string for user/assistant text, or a list of
    content-block dicts for assistant messages that contain tool_use blocks.
    This matches the Anthropic messages API format exactly.
    """

    role: str
    content: str | list[dict[str, Any]]


@dataclass
class ToolUseBlock:
    """A single tool-invocation block returned by the model.

    Maps directly to the ToolUseBlock in the Anthropic SDK response:
    id, name, input (already parsed dict).
    """

    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ModelResponse:
    """Parsed API response from the Provider Wrapper.

    content_blocks: list of raw SDK content blocks (TextBlock | ToolUseBlock).
    Token counts come from the usage object on the API response.
    cache_read_input_tokens defaults to 0 when the model doesn't report it.
    """

    content_blocks: list[Any]
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int = 0


@dataclass
class ToolResult:
    """What a tool (or permission check) returns to the loop.

    The loop converts this into a tool-result message and appends it to history.
    is_error=True causes the model to see it as a failed call.
    """

    tool_use_id: str
    content: str
    is_error: bool = False


@dataclass
class Event:
    """A named notification emitted by the loop or its components.

    name: event type string (e.g. "loop.turn_started")
    turn: the current loop turn number, or None for startup/shutdown events
    timestamp: ISO 8601 string
    payload: dict matching the table in FR-EVENT-02
    """

    name: str
    turn: int | None
    timestamp: str
    payload: dict[str, Any]


@dataclass
class UsageTotals:
    """Mutable running totals owned by Context Manager (FR-CTX-01, FR-SUB-09).

    Updated after every parent API call and after each sub-agent finishes.
    Not thread-safe; only the parent loop thread should read/write it.
    """

    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class AgentState:
    """Mutable per-prompt state owned by Agent Loop.

    interrupted is set True by the SIGINT handler; the loop checks it at
    the start of each tool dispatch.
    cancelling is True while an active prompt cancellation is tearing down so a
    second Ctrl+C force-quits with exit code 130.
    stop_reason is set just before the loop returns to the Session.
    """

    turn: int = 0
    interrupted: bool = False
    cancelling: bool = False
    stop_reason: str | None = None


@dataclass
class SessionState:
    """Mutable process-lifetime state owned by Session (Tasks 4.5-4.6).

    Shared across prompts until /clear or process exit; never saved to disk.
    """

    config: Config
    history: list[Message] = field(default_factory=list)
    prompts_completed: int = 0
    in_prompt: bool = False
    idle_ctrl_c_at: float | None = None


@dataclass
class SubAgentResult:
    """Outcome of one sub-agent run, returned by the Sub-agent Runner.

    Defined here (Task 1) so the shared contract is locked early;
    populated in Task 4.
    """

    final_answer: str
    input_tokens: int
    output_tokens: int
    error: str | None = None


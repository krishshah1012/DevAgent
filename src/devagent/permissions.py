"""DevAgent — Permission & Approval (Task 2: full pipeline).

Implements the 7-step check from architecture section 4.2 in the fixed order
documented in architecture section 6.  No step may be skipped or reordered.

Steps:
  1. Path boundary — resolve paths; reject if outside working_dir (NFR-SAFE-01)
  2. Never-allowed shell patterns — sudo prefix + shell_blocklist (NFR-SAFE-03)
  3. Recursion guard — block create_sub_agent inside a sub-agent (FR-SUB-04)
  4. Category lookup — read approval_category from registry entry
  5. Auto-approved — proceed directly to execution
  6. Requires-approval, skip-approval OFF — call approval_gate callable
  7. Requires-approval, skip-approval ON — proceed (steps 1–3 still ran)

The approval_gate slot holds exactly one callable (FR-EVENT-04).  When it
is None and a requires-approval tool is called, the action is denied.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Callable

from devagent.models import Config, Event, ToolResult
from devagent.registry import ToolEntry

if TYPE_CHECKING:
    from devagent.events import EventEmitter

# Type alias for the approval callable (Shared Contracts in task.md)
ApprovalCallable = Callable[[str, dict[str, Any], Config], bool]


class PermissionChecker:
    """Runs all pre-execution checks for every tool call.

    The approval_gate slot holds the one approval callable (FR-EVENT-04).
    When the slot is None, requires-approval tools are denied.
    """

    def __init__(self) -> None:
        # Slot for the approval callable; None means "deny all requires-approval"
        self.approval_gate: ApprovalCallable | None = None

    def check(
        self,
        tool_name: str,
        args: dict[str, Any],
        config: Config,
        entry: ToolEntry | None,
        emitter: "EventEmitter | None" = None,
    ) -> tuple[bool, ToolResult | None]:
        """Run the 7-step permission pipeline in fixed order (architecture section 4.2).

        Returns (approved: bool, denial_result: ToolResult | None).
        If approved is True, denial_result is None.
        If approved is False, denial_result carries the error to return to the model.

        emitter is optional; when provided, approval events are emitted here.
        When None (backward-compat for existing tests), no approval events are emitted
        from this method (the loop emits tool.denied itself).
        """
        from datetime import datetime, timezone

        def _now() -> str:
            return datetime.now(timezone.utc).isoformat()

        def _emit(name: str, payload: dict[str, Any]) -> None:
            if emitter is not None:
                emitter.emit(
                    Event(name=name, turn=None, timestamp=_now(), payload=payload)
                )

        # ── Step 1: Path boundary check (NFR-SAFE-01, FR-PERM-05) ────────────
        if entry is not None and entry.path_arg_names:
            for arg_name in entry.path_arg_names:
                raw_path = args.get(arg_name)
                if raw_path is not None:
                    denial = _check_path_boundary(str(raw_path), tool_name, config)
                    if denial is not None:
                        return False, denial

        # ── Step 2: Never-allowed shell patterns (NFR-SAFE-03, FR-PERM-01) ───
        if tool_name == "run_shell_command":
            command: str = args.get("command", "")
            denial = _check_never_allowed_shell(command, config)
            if denial is not None:
                return False, denial

        # ── Step 3: Recursion guard (FR-SUB-04) ──────────────────────────────
        if tool_name == "create_sub_agent" and config.is_subagent:
            return False, ToolResult(
                tool_use_id="",
                content="sub-agents may not spawn sub-agents (recursion depth limited to 1)",
                is_error=True,
            )

        # ── Step 4: Category lookup (FR-PERM-02: config.approval_required overrides) ──
        if entry is None:
            # Unknown tool — auto-approve; loop will return an error after execution
            return True, None

        # config.approval_required is the configured requires-approval list (FR-PERM-02)
        category = "requires" if tool_name in config.approval_required else "auto"

        # ── Step 5: Auto-approved ─────────────────────────────────────────────
        if category == "auto":
            return True, None

        # ── Steps 6/7: Requires-approval ─────────────────────────────────────
        # skip_approval bypasses the prompt but NOT steps 1–3 (FR-PERM-03)
        if config.skip_approval:
            return True, None

        # Emit tool.approval_requested before calling the gate (FR-EVENT-03)
        _emit("tool.approval_requested", {"tool_name": tool_name, "args": args})

        gate = self.approval_gate
        if gate is None:
            # No approval listener registered → deny (FR-EVENT-04)
            return False, ToolResult(
                tool_use_id="",
                content=(
                    f"action denied: no approval listener is registered "
                    f"and '{tool_name}' requires approval"
                ),
                is_error=True,
            )

        approved = gate(tool_name, args, config)
        if approved:
            _emit("tool.approved", {"tool_name": tool_name, "args": args})
            return True, None
        else:
            return False, ToolResult(
                tool_use_id="",
                content=f"user denied this action — tool: {tool_name}, args: {args}",
                is_error=True,
            )


# ── Private helpers ───────────────────────────────────────────────────────────


def _check_path_boundary(
    raw_path: str,
    tool_name: str,
    config: Config,
) -> ToolResult | None:
    """Resolve path and reject if it escapes the working directory.

    Returns None if allowed, or an error ToolResult if rejected.
    Symlinks are followed to their real target before comparison (NFR-SAFE-01).
    """
    resolved = os.path.realpath(raw_path)
    working_dir = str(config.working_dir)

    # Accept the working directory itself, or any path under it.
    if resolved != working_dir and not resolved.startswith(working_dir + os.sep):
        return ToolResult(
            tool_use_id="",
            content=(
                f"path is outside the working directory and was rejected: {raw_path!r}\n"
                f"  Resolved to: {resolved}\n"
                f"  Working directory: {working_dir}"
            ),
            is_error=True,
        )
    return None


def _check_never_allowed_shell(command: str, config: Config) -> ToolResult | None:
    """Block sudo prefix and shell_blocklist entries unconditionally (FR-PERM-01).

    Returns None if allowed, or a denial ToolResult if blocked.
    This check runs BEFORE the approval gate (NFR-SAFE-03).
    shell_blocklist entries can only add restrictions; they cannot relax
    the built-in sudo or path-boundary rules (architecture section 6).
    """
    stripped = command.lstrip()

    # sudo is always blocked regardless of configuration
    if stripped.startswith("sudo"):
        return ToolResult(
            tool_use_id="",
            content=(
                f"sudo commands are not permitted: {command!r}\n"
                "The agent stops here and will not ask for approval."
            ),
            is_error=True,
        )

    # shell_blocklist: config-defined prefix patterns (FR-CFG-02, FR-PERM-01)
    for blocked_prefix in config.shell_blocklist:
        if stripped.startswith(blocked_prefix):
            return ToolResult(
                tool_use_id="",
                content=(
                    f"command blocked by shell_blocklist rule {blocked_prefix!r}: "
                    f"{command!r}\n"
                    "The agent stops here and will not ask for approval."
                ),
                is_error=True,
            )

    return None

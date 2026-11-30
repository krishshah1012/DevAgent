"""DevAgent — Permission & Approval (Task 1 stub).

Task 1 implements only:
  • Path boundary check (architecture §6, step 2): resolves path args via
    os.path.realpath(); rejects anything outside config.working_dir.
  • Approval gate slot: a single callable attribute; default None → deny.
  • Auto-approve everything that passes the path check (stub behaviour).

Task 2 replaces the stub with the full 7-step pipeline (architecture §4.2).
"""

from __future__ import annotations

import os
from typing import Any, Callable

from devagent.models import Config, ToolResult
from devagent.registry import ToolEntry


# Type alias for the approval callable (Shared Contracts in task.md)
ApprovalCallable = Callable[[str, dict[str, Any], Config], bool]


class PermissionChecker:
    """Runs pre-execution checks for every tool call.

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
    ) -> tuple[bool, ToolResult | None]:
        """Run pre-execution checks in order.

        Returns (approved: bool, denial_result: ToolResult | None).
        If approved is True, denial_result is None.
        If approved is False, denial_result carries the error to return to the model.

        Step 1 (Task 1): Path boundary check for path-accepting tools.
        Steps 2-7 (Task 2): Full pipeline will be inserted here.
        """
        # Step 1 — path boundary check (NFR-SAFE-01, FR-PERM-05)
        if entry is not None and entry.path_arg_names:
            for arg_name in entry.path_arg_names:
                raw_path = args.get(arg_name)
                if raw_path is not None:
                    denial = _check_path_boundary(str(raw_path), tool_name, config)
                    if denial is not None:
                        return False, denial

        # In Task 1 everything that passes the path check is auto-approved.
        # Task 2 replaces this with the full pipeline.
        return True, None


def _check_path_boundary(
    raw_path: str,
    tool_name: str,
    config: Config,
) -> ToolResult | None:
    """Resolve the path and reject it if it escapes the working directory.

    Returns None if allowed, or an error ToolResult if rejected.
    Symlinks are followed to their real target before comparison (NFR-SAFE-01).
    """
    resolved = os.path.realpath(raw_path)
    working_dir = str(config.working_dir)

    # Accept the working directory itself, or any path under it.
    # os.path.realpath already resolves symlinks, so we compare real paths.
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


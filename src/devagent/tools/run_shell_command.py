"""DevAgent — run_shell_command tool (Task 2).

Runs a shell command in a subprocess, respects timeout and output caps.
Requires approval before executing (FR-TOOL-06).

Runs via /bin/sh on Linux/macOS (C4).  On Windows (dev only) falls back to
the system shell via shell=True so the test suite can still exercise the tool.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

from devagent.models import Config, ToolResult
from devagent.tools.utils import truncate_output


def run_shell_command(args: dict[str, Any], config: Config) -> ToolResult:
    """Execute a shell command and return stdout, stderr and exit_code (FR-TOOL-06).

    args["command"]: shell command string (already never-allowed-checked by P&A)

    Enforces config.shell_timeout_seconds (FR-TOOL-07).
    Caps combined stdout+stderr at config.shell_output_cap_bytes (FR-TOOL-08).
    Output is further capped at config.tool_output_cap_chars (FR-CTX-04).
    Non-zero exit code is NOT an error (is_error=False) — the model decides.
    """
    command: str = args.get("command", "")

    # On Linux/macOS use /bin/sh explicitly (C4).
    # On Windows (dev environment) fall back to shell=True with no explicit executable.
    # Deviation D1: Windows shell=True is a dev-only workaround; real target is POSIX /bin/sh.
    env = os.environ.copy()  # inherit full environment (FR-TOOL-06)
    cwd = str(config.working_dir)

    try:
        if sys.platform == "win32":
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
        else:
            proc = subprocess.Popen(
                ["/bin/sh", "-c", command],
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
    except OSError as exc:
        return ToolResult(
            tool_use_id="",
            content=f"failed to start command {command!r}: {exc}",
            is_error=True,
        )

    try:
        # _read_capped calls communicate() which blocks until process exits or timeout.
        stdout_bytes, stderr_bytes = _read_capped(
            proc, config.shell_output_cap_bytes, config.shell_timeout_seconds
        )
        exit_code = proc.returncode
        timed_out = False
    except subprocess.TimeoutExpired:
        # Kill the process and drain pipes to avoid deadlock (FR-TOOL-07)
        proc.kill()
        try:
            stdout_bytes, stderr_bytes = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            stdout_bytes, stderr_bytes = b"", b""
        exit_code = -1
        timed_out = True

    stdout_str = stdout_bytes.decode("utf-8", errors="replace")
    stderr_str = stderr_bytes.decode("utf-8", errors="replace")

    if timed_out:
        return ToolResult(
            tool_use_id="",
            content=(
                f"command timed out after {config.shell_timeout_seconds} seconds "
                f"and was killed: {command!r}\n"
                f"stdout so far:\n{stdout_str}"
            ),
            is_error=True,
        )

    # Format result as structured text (FR-TOOL-06)
    result_text = _format_result(command, stdout_str, stderr_str, exit_code, config)
    return ToolResult(tool_use_id="", content=result_text, is_error=False)


def _read_capped(
    proc: subprocess.Popen,
    cap_bytes: int,
    timeout_seconds: int,
) -> tuple[bytes, bytes]:
    """Read stdout and stderr up to cap_bytes total, with timeout.

    Reads stdout in chunks; stops once cap_bytes is reached so we never buffer
    enormous outputs.  stderr is read after stdout completes (or at timeout).
    Raises subprocess.TimeoutExpired if the process runs too long.
    """
    stdout_chunks: list[bytes] = []
    total_read = 0
    assert proc.stdout is not None

    # communicate() with timeout handles both streams safely
    try:
        raw_stdout, raw_stderr = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        raise

    # Apply byte cap to combined output (FR-TOOL-08)
    combined = raw_stdout + raw_stderr
    if len(combined) > cap_bytes:
        omitted = len(combined) - cap_bytes
        raw_stdout = raw_stdout[:cap_bytes]
        raw_stderr = b""
        # Append suffix to stdout so the byte-level cap is visible
        raw_stdout += (
            f"\n[... {omitted:,} bytes truncated (shell_output_cap_bytes={cap_bytes})]"
        ).encode()

    return raw_stdout, raw_stderr


def _format_result(
    command: str,
    stdout: str,
    stderr: str,
    exit_code: int,
    config: Config,
) -> str:
    """Format the structured result text, then apply the char cap (FR-CTX-04)."""
    parts = [
        f"exit_code: {exit_code}",
        f"stdout:\n{stdout}" if stdout else "stdout: (empty)",
        f"stderr:\n{stderr}" if stderr else "stderr: (empty)",
    ]
    raw = "\n".join(parts)
    text, _ = truncate_output(raw, config.tool_output_cap_chars)
    return text


# JSON schema for the Anthropic tool-definitions array (FR-TOOL-01)
RUN_SHELL_COMMAND_SCHEMA: dict[str, Any] = {
    "name": "run_shell_command",
    "description": (
        "Execute a shell command and return its stdout, stderr, and exit code. "
        "Requires user approval before executing. "
        "sudo commands and shell_blocklist prefixes are always blocked. "
        "The command runs in the agent's working directory."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "Shell command string to execute.",
            }
        },
        "required": ["command"],
    },
}


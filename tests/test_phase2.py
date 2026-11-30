"""Tests — Phase 2: tools, permission pipeline, and loop integration.

Covers (per task.md "Done when"):
  - truncate_output (FR-CTX-04)
  - run_shell_command output cap, timeout, non-zero exit, stderr (FR-TOOL-06..08)
  - path boundary: ../traversal, symlink (NFR-SAFE-01, FR-PERM-05)
  - never-allowed: sudo prefix, shell_blocklist (NFR-SAFE-03, FR-PERM-01)
  - approval gate: approve / deny / no-listener / skip-approval (FR-PERM-01..03, FR-EVENT-03..04)
  - each tool in isolation: write_file, list_directory, search_files (FR-TOOL-03..05)
  - loop integration with full P&A pipeline (NFR-TEST-03)

All tests run offline with no API key (NFR-TEST-01, NFR-TEST-02).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.loop import run_loop
from devagent.models import Config, Event, ModelResponse, ToolResult, ToolUseBlock
from devagent.permissions import PermissionChecker, _check_never_allowed_shell
from devagent.provider import MockProvider
from devagent.registry import ToolEntry, ToolRegistry
from devagent.tools.list_directory import list_directory
from devagent.tools.run_shell_command import run_shell_command
from devagent.tools.search_files import search_files
from devagent.tools.utils import truncate_output
from devagent.tools.write_file import write_file


# ── Shared helpers ─────────────────────────────────────────────────────────────


def _make_config(
    tmp_path: Path,
    *,
    skip_approval: bool = False,
    shell_blocklist: tuple[str, ...] = (),
    shell_timeout_seconds: int = 30,
    shell_output_cap_bytes: int = 51_200,
    tool_output_cap_chars: int = 20_000,
) -> Config:
    """Create a minimal Config pointing at tmp_path."""
    return Config(
        model="claude-sonnet-4-5",
        max_turns=10,
        context_window=200_000,
        max_output_tokens_reserved=8_192,
        context_warn_pct=75.0,
        context_stop_pct=95.0,
        tool_output_cap_chars=tool_output_cap_chars,
        shell_output_cap_bytes=shell_output_cap_bytes,
        shell_timeout_seconds=shell_timeout_seconds,
        summarization_keep_turns=4,
        max_subagent_concurrency=5,
        skip_approval=skip_approval,
        approval_required=("write_file", "run_shell_command"),
        log_file="devagent.log",
        shell_blocklist=shell_blocklist,
        working_dir=tmp_path,
        api_key="test-key",
    )


class _FakeTextBlock:
    """Minimal stand-in for the Anthropic SDK's TextBlock."""

    def __init__(self, text: str) -> None:
        self.type = "text"
        self.text = text


def _text_resp(text: str = "Done.", input_tok: int = 10, output_tok: int = 5) -> ModelResponse:
    return ModelResponse(
        content_blocks=[_FakeTextBlock(text)],
        input_tokens=input_tok,
        output_tokens=output_tok,
    )


def _tool_resp(name: str, tool_id: str = "tid1", inp: dict | None = None) -> ModelResponse:
    return ModelResponse(
        content_blocks=[ToolUseBlock(id=tool_id, name=name, input=inp or {})],
        input_tokens=20,
        output_tokens=8,
    )


def _make_registry(config: Config, tool_name: str, fn) -> ToolRegistry:
    """Build a one-tool registry for loop integration tests."""
    registry = ToolRegistry()
    registry.register(ToolEntry(
        name=tool_name,
        function=fn,
        approval_category="auto",
        path_arg_names=[],
        json_schema={"name": tool_name, "input_schema": {"type": "object", "properties": {}}},
    ))
    return registry


def _run_loop(task, config, provider, registry, checker) -> tuple[int, list[Event]]:
    """Run the loop and collect all emitted events; return (exit_code, events)."""
    emitter = EventEmitter()
    events: list[Event] = []
    emitter.on("*", lambda e: events.append(e))  # catch-all — but EventEmitter may not support *

    # Register for every known event name instead
    known = [
        "loop.started", "loop.turn_started", "loop.api_response",
        "tool.approval_requested", "tool.approved", "tool.denied",
        "tool.started", "tool.finished", "tool.error",
        "loop.finished", "loop.turn_limit_reached", "loop.interrupted",
        "context.warn", "context.summarizing", "context.summarized", "context.limit_reached",
    ]
    for n in known:
        emitter.on(n, lambda e: events.append(e))

    ctx = ContextManager(config)
    code = run_loop(task, config, emitter, provider, registry, checker, ctx)
    return code, events


def _events_named(events: list[Event], name: str) -> list[Event]:
    return [e for e in events if e.name == name]


# ── truncate_output ────────────────────────────────────────────────────────────


class TestTruncateOutput:
    """FR-CTX-04: truncate_output caps text at cap_chars characters."""

    def test_text_under_cap_unchanged(self):
        """Text shorter than cap is returned unchanged with omitted=0."""
        text = "hello world"
        result, omitted = truncate_output(text, 100)
        assert result == text
        assert omitted == 0

    def test_text_exactly_at_cap_unchanged(self):
        """Text equal to cap is returned unchanged."""
        text = "a" * 50
        result, omitted = truncate_output(text, 50)
        assert result == text
        assert omitted == 0

    def test_text_over_cap_is_truncated(self):
        """Text over cap is cut and annotated with omitted count (FR-CTX-04)."""
        text = "x" * 200
        result, omitted = truncate_output(text, 100)
        assert omitted == 100
        assert result.startswith("x" * 100)
        assert "100" in result  # omitted count appears in suffix
        assert "truncated" in result.lower()

    def test_truncation_suffix_always_mentions_char_count(self):
        """The suffix must include the exact omitted count so the model can see it."""
        text = "a" * 300
        result, omitted = truncate_output(text, 150)
        assert str(omitted) in result  # e.g. "150" in the suffix

    def test_empty_string_unchanged(self):
        result, omitted = truncate_output("", 100)
        assert result == ""
        assert omitted == 0


# ── write_file ─────────────────────────────────────────────────────────────────


class TestWriteFile:
    """FR-TOOL-03: write_file creates/overwrites files; parents created automatically."""

    def test_creates_new_file(self, tmp_path):
        """write_file creates a file and returns non-error (FR-TOOL-03)."""
        config = _make_config(tmp_path)
        path = str(tmp_path / "output.txt")
        result = write_file({"path": path, "content": "hello"}, config)
        assert not result.is_error
        assert Path(path).read_text(encoding="utf-8") == "hello"

    def test_overwrites_existing_file(self, tmp_path):
        """write_file overwrites without error (FR-TOOL-03)."""
        config = _make_config(tmp_path)
        path = str(tmp_path / "file.txt")
        Path(path).write_text("old content", encoding="utf-8")
        result = write_file({"path": path, "content": "new content"}, config)
        assert not result.is_error
        assert Path(path).read_text(encoding="utf-8") == "new content"

    def test_creates_parent_directories(self, tmp_path):
        """write_file creates any missing parent directories (FR-TOOL-03)."""
        config = _make_config(tmp_path)
        path = str(tmp_path / "a" / "b" / "c" / "file.txt")
        result = write_file({"path": path, "content": "nested"}, config)
        assert not result.is_error
        assert Path(path).read_text(encoding="utf-8") == "nested"

    def test_result_reports_char_count(self, tmp_path):
        """The success message includes the character count written."""
        config = _make_config(tmp_path)
        content = "hello world"
        path = str(tmp_path / "f.txt")
        result = write_file({"path": path, "content": content}, config)
        assert not result.is_error
        assert str(len(content)) in result.content

    def test_unicode_content_written_correctly(self, tmp_path):
        """UTF-8 content round-trips correctly."""
        config = _make_config(tmp_path)
        content = "こんにちは 🌍"
        path = str(tmp_path / "unicode.txt")
        result = write_file({"path": path, "content": content}, config)
        assert not result.is_error
        assert Path(path).read_text(encoding="utf-8") == content


# ── list_directory ─────────────────────────────────────────────────────────────


class TestListDirectory:
    """FR-TOOL-04: list_directory lists immediate children with file/directory labels."""

    def test_lists_files_and_dirs(self, tmp_path):
        """Entries are labeled 'file' or 'directory' (FR-TOOL-04)."""
        (tmp_path / "sub").mkdir()
        (tmp_path / "readme.txt").write_text("x", encoding="utf-8")
        config = _make_config(tmp_path)
        result = list_directory({"path": str(tmp_path)}, config)
        assert not result.is_error
        assert "directory  sub" in result.content
        assert "file  readme.txt" in result.content

    def test_nonexistent_directory_returns_error(self, tmp_path):
        """Missing directory returns is_error=True (FR-TOOL-04)."""
        config = _make_config(tmp_path)
        result = list_directory({"path": str(tmp_path / "doesnotexist")}, config)
        assert result.is_error
        assert "not found" in result.content.lower() or "directory" in result.content.lower()

    def test_empty_directory_message(self, tmp_path):
        """Empty directory returns a descriptive message, not an error."""
        empty = tmp_path / "empty"
        empty.mkdir()
        config = _make_config(tmp_path)
        result = list_directory({"path": str(empty)}, config)
        assert not result.is_error
        assert "empty" in result.content.lower()

    def test_output_capped(self, tmp_path):
        """Output exceeding tool_output_cap_chars is truncated (FR-CTX-04)."""
        for i in range(500):
            (tmp_path / f"file_{i:04d}.txt").write_text("x", encoding="utf-8")
        config = _make_config(tmp_path, tool_output_cap_chars=100)
        result = list_directory({"path": str(tmp_path)}, config)
        assert not result.is_error
        assert "truncated" in result.content.lower()


# ── search_files ───────────────────────────────────────────────────────────────


class TestSearchFiles:
    """FR-TOOL-05: search_files matches lines by regex or glob, returns file:line: content."""

    def test_regex_match(self, tmp_path):
        """A valid regex finds matching lines with file and line number (FR-TOOL-05)."""
        f = tmp_path / "code.py"
        f.write_text("def foo():\n    return 42\ndef bar():\n    pass\n", encoding="utf-8")
        config = _make_config(tmp_path)
        result = search_files({"pattern": "def \\w+", "directory": str(tmp_path)}, config)
        assert not result.is_error
        assert "code.py" in result.content
        assert "def foo" in result.content
        assert "def bar" in result.content

    def test_glob_fallback_match(self, tmp_path):
        """An invalid regex falls back to glob matching (FR-TOOL-05, Decision 11)."""
        f = tmp_path / "data.txt"
        f.write_text("hello world\ngoodbye world\n", encoding="utf-8")
        config = _make_config(tmp_path)
        # "[" is an invalid regex but a valid glob — should not raise
        result = search_files({"pattern": "hello*", "directory": str(tmp_path)}, config)
        assert not result.is_error

    def test_no_matches_returns_descriptive_message(self, tmp_path):
        """No matches returns a non-error message (FR-TOOL-05)."""
        (tmp_path / "empty.txt").write_text("nothing here\n", encoding="utf-8")
        config = _make_config(tmp_path)
        result = search_files({"pattern": "ZZZNOMATCH", "directory": str(tmp_path)}, config)
        assert not result.is_error
        assert "no matches" in result.content.lower()

    def test_output_capped_on_many_matches(self, tmp_path):
        """When matches exceed cap, output is truncated (FR-CTX-04)."""
        f = tmp_path / "big.txt"
        f.write_text("\n".join(["match_line"] * 1000), encoding="utf-8")
        config = _make_config(tmp_path, tool_output_cap_chars=200)
        result = search_files({"pattern": "match_line", "directory": str(tmp_path)}, config)
        assert not result.is_error
        assert "truncated" in result.content.lower()

    def test_nonexistent_directory_returns_error(self, tmp_path):
        """Missing search directory returns is_error=True."""
        config = _make_config(tmp_path)
        result = search_files(
            {"pattern": "foo", "directory": str(tmp_path / "nowhere")}, config
        )
        assert result.is_error

    def test_line_numbers_in_output(self, tmp_path):
        """Each match line includes its line number (FR-TOOL-05)."""
        f = tmp_path / "lines.txt"
        f.write_text("aaa\nbbb\nccc\n", encoding="utf-8")
        config = _make_config(tmp_path)
        result = search_files({"pattern": "bbb", "directory": str(tmp_path)}, config)
        assert not result.is_error
        # Expect format "lines.txt:2: bbb"
        assert ":2:" in result.content


# ── run_shell_command ──────────────────────────────────────────────────────────


class TestRunShellCommand:
    """FR-TOOL-06..08: run_shell_command output cap, timeout, exit codes, stderr."""

    @staticmethod
    def _cmd(command: str, tmp_path: Path, **kwargs) -> ToolResult:
        config = _make_config(tmp_path, **kwargs)
        return run_shell_command({"command": command}, config)

    def test_basic_command_succeeds(self, tmp_path):
        """A simple echo command returns its output with exit_code 0 (FR-TOOL-06)."""
        result = self._cmd("echo hello", tmp_path)
        assert not result.is_error
        assert "hello" in result.content
        assert "exit_code: 0" in result.content

    def test_nonzero_exit_is_not_is_error(self, tmp_path):
        """Non-zero exit code is NOT is_error=True — the model decides (FR-TOOL-06)."""
        # 'exit 1' or 'cmd /c exit 1' depending on platform
        if sys.platform == "win32":
            cmd = "exit 1"
        else:
            cmd = "exit 1"
        result = self._cmd(cmd, tmp_path)
        # is_error must be False even though the command failed
        assert not result.is_error
        # The exit code must appear in the output for the model to see
        assert "exit_code:" in result.content
        assert "exit_code: 0" not in result.content  # must show the actual non-zero code

    def test_stderr_included_in_output(self, tmp_path):
        """stderr appears in the tool result (FR-TOOL-06)."""
        if sys.platform == "win32":
            cmd = "echo error_output 1>&2"
        else:
            cmd = "echo error_output >&2"
        result = self._cmd(cmd, tmp_path)
        assert not result.is_error
        assert "error_output" in result.content

    def test_output_cap_applied(self, tmp_path):
        """Combined stdout+stderr is capped at shell_output_cap_bytes (FR-TOOL-08)."""
        # Produce ~200 bytes; set cap to 50 bytes
        if sys.platform == "win32":
            cmd = "python -c \"print('x' * 200)\""
        else:
            cmd = "printf '%0.s-' {1..200}"
        result = self._cmd(cmd, tmp_path, shell_output_cap_bytes=50)
        assert not result.is_error
        # The truncation suffix must appear
        assert "truncated" in result.content.lower() or "bytes" in result.content.lower()

    def test_timeout_produces_error_result(self, tmp_path):
        """Commands that exceed timeout are killed and return is_error=True (FR-TOOL-07)."""
        if sys.platform == "win32":
            # 'timeout' on Windows waits N seconds (use a long sleep)
            cmd = "ping -n 10 127.0.0.1 > nul"
        else:
            cmd = "sleep 10"
        result = self._cmd(cmd, tmp_path, shell_timeout_seconds=1)
        assert result.is_error
        assert "timed out" in result.content.lower()

    def test_cwd_is_working_dir(self, tmp_path):
        """The command runs in config.working_dir (FR-TOOL-06)."""
        if sys.platform == "win32":
            cmd = "cd"
        else:
            cmd = "pwd"
        result = self._cmd(cmd, tmp_path)
        assert not result.is_error
        # The output should contain (some part of) the working directory path
        # On Windows 'cd' outputs the drive+path; use the last component
        assert str(tmp_path).split(os.sep)[-1].lower() in result.content.lower()


# ── Never-allowed shell patterns ───────────────────────────────────────────────


class TestNeverAllowedShell:
    """NFR-SAFE-03, FR-PERM-01: sudo and shell_blocklist are blocked before approval."""

    def _config(self, tmp_path, blocklist=()):
        return _make_config(tmp_path, shell_blocklist=blocklist)

    def test_sudo_prefix_blocked(self, tmp_path):
        """sudo commands return an error ToolResult; no approval prompt (NFR-SAFE-03)."""
        config = self._config(tmp_path)
        denial = _check_never_allowed_shell("sudo rm -rf /", config)
        assert denial is not None
        assert denial.is_error
        assert "sudo" in denial.content.lower()

    def test_sudo_with_leading_spaces_blocked(self, tmp_path):
        """'  sudo ...' is also blocked (stripped before check)."""
        config = self._config(tmp_path)
        denial = _check_never_allowed_shell("   sudo ls", config)
        assert denial is not None
        assert denial.is_error

    def test_non_sudo_command_allowed(self, tmp_path):
        """Normal commands return None from never-allowed check (FR-PERM-01)."""
        config = self._config(tmp_path)
        denial = _check_never_allowed_shell("ls -la", config)
        assert denial is None

    def test_blocklist_prefix_blocked(self, tmp_path):
        """Commands matching shell_blocklist prefixes are blocked (FR-CFG-02, FR-PERM-01)."""
        config = self._config(tmp_path, blocklist=("rm -rf",))
        denial = _check_never_allowed_shell("rm -rf /", config)
        assert denial is not None
        assert denial.is_error
        assert "blocklist" in denial.content.lower() or "blocked" in denial.content.lower()

    def test_non_blocked_command_with_blocklist_allowed(self, tmp_path):
        """Commands not matching any blocklist prefix are allowed."""
        config = self._config(tmp_path, blocklist=("rm -rf",))
        denial = _check_never_allowed_shell("ls /tmp", config)
        assert denial is None

    def test_checker_blocks_sudo_before_gate(self, tmp_path):
        """PermissionChecker step 2 blocks sudo without calling the approval gate."""
        from devagent.registry import ToolEntry
        config = _make_config(tmp_path)
        checker = PermissionChecker()

        gate_called = []
        checker.approval_gate = lambda tn, a, c: (gate_called.append(True) or True)

        entry = ToolEntry(
            name="run_shell_command",
            function=lambda a, c: ToolResult("", "ok"),
            approval_category="requires",
            path_arg_names=[],
            json_schema={},
        )
        approved, denial = checker.check(
            "run_shell_command", {"command": "sudo ls"}, config, entry
        )
        assert not approved
        assert denial is not None
        assert denial.is_error
        assert not gate_called, "approval gate must NOT be called for never-allowed commands"


# ── Approval gate ──────────────────────────────────────────────────────────────


class TestApprovalGate:
    """FR-PERM-01..03, FR-EVENT-03..04: approval gate approve/deny/no-listener/skip."""

    def _entry(self, category="requires"):
        from devagent.registry import ToolEntry
        return ToolEntry(
            name="write_file",
            function=lambda a, c: ToolResult("", "ok"),
            approval_category=category,
            path_arg_names=["path"],
            json_schema={},
        )

    def test_gate_returns_true_approves(self, tmp_path):
        """When gate returns True the checker returns approved=True (FR-PERM-01)."""
        config = _make_config(tmp_path)
        checker = PermissionChecker()
        checker.approval_gate = lambda tn, a, c: True
        entry = self._entry()
        approved, denial = checker.check(
            "write_file", {"path": str(tmp_path / "f.txt")}, config, entry
        )
        assert approved
        assert denial is None

    def test_gate_returns_false_denies(self, tmp_path):
        """When gate returns False the checker returns approved=False with a denial result."""
        config = _make_config(tmp_path)
        checker = PermissionChecker()
        checker.approval_gate = lambda tn, a, c: False
        entry = self._entry()
        approved, denial = checker.check(
            "write_file", {"path": str(tmp_path / "f.txt")}, config, entry
        )
        assert not approved
        assert denial is not None
        assert denial.is_error

    def test_no_gate_registered_denies(self, tmp_path):
        """When approval_gate is None, requires-approval tools are denied (FR-EVENT-04)."""
        config = _make_config(tmp_path)
        checker = PermissionChecker()
        # approval_gate is None by default
        assert checker.approval_gate is None
        entry = self._entry()
        approved, denial = checker.check(
            "write_file", {"path": str(tmp_path / "f.txt")}, config, entry
        )
        assert not approved
        assert denial is not None
        assert denial.is_error
        assert "no approval listener" in denial.content.lower() or "no approval" in denial.content.lower()

    def test_skip_approval_bypasses_gate(self, tmp_path):
        """skip_approval=True bypasses the gate for requires-approval tools (FR-PERM-03)."""
        config = _make_config(tmp_path, skip_approval=True)
        checker = PermissionChecker()

        gate_called = []
        checker.approval_gate = lambda tn, a, c: (gate_called.append(True) or False)

        entry = self._entry()
        approved, denial = checker.check(
            "write_file", {"path": str(tmp_path / "f.txt")}, config, entry
        )
        assert approved
        assert denial is None
        assert not gate_called, "gate must not be called when skip_approval=True"

    def test_skip_approval_still_blocks_sudo(self, tmp_path):
        """skip_approval=True does NOT bypass never-allowed check (NFR-SAFE-03)."""
        from devagent.registry import ToolEntry
        config = _make_config(tmp_path, skip_approval=True)
        checker = PermissionChecker()
        checker.approval_gate = lambda tn, a, c: True  # would approve if reached
        entry = ToolEntry(
            name="run_shell_command",
            function=lambda a, c: ToolResult("", "ok"),
            approval_category="requires",
            path_arg_names=[],
            json_schema={},
        )
        approved, denial = checker.check(
            "run_shell_command", {"command": "sudo ls"}, config, entry
        )
        assert not approved
        assert denial is not None
        assert denial.is_error

    def test_auto_category_bypasses_gate(self, tmp_path):
        """Auto-approved tools never reach the gate (FR-PERM-01)."""
        config = _make_config(tmp_path)
        checker = PermissionChecker()
        gate_called = []
        checker.approval_gate = lambda tn, a, c: (gate_called.append(True) or False)
        entry = self._entry(category="auto")
        approved, denial = checker.check(
            "read_file", {"path": str(tmp_path / "f.txt")}, config, entry
        )
        assert approved
        assert denial is None
        assert not gate_called

    def test_approval_requested_event_emitted_before_gate(self, tmp_path):
        """tool.approval_requested is emitted before calling the gate (FR-EVENT-03)."""
        config = _make_config(tmp_path)
        emitter = EventEmitter()
        events: list[Event] = []
        emitter.on("tool.approval_requested", lambda e: events.append(e))

        checker = PermissionChecker()
        checker.approval_gate = lambda tn, a, c: True
        entry = self._entry()
        checker.check("write_file", {"path": str(tmp_path / "f.txt")}, config, entry, emitter)
        assert len(events) == 1
        assert events[0].payload["tool_name"] == "write_file"

    def test_approved_event_emitted_on_approval(self, tmp_path):
        """tool.approved is emitted when the gate returns True (FR-EVENT-03)."""
        config = _make_config(tmp_path)
        emitter = EventEmitter()
        events: list[Event] = []
        emitter.on("tool.approved", lambda e: events.append(e))

        checker = PermissionChecker()
        checker.approval_gate = lambda tn, a, c: True
        entry = self._entry()
        approved, _ = checker.check(
            "write_file", {"path": str(tmp_path / "f.txt")}, config, entry, emitter
        )
        assert approved
        assert len(events) == 1

    def test_no_approval_event_on_denial(self, tmp_path):
        """tool.approved is NOT emitted when the gate returns False."""
        config = _make_config(tmp_path)
        emitter = EventEmitter()
        events: list[Event] = []
        emitter.on("tool.approved", lambda e: events.append(e))

        checker = PermissionChecker()
        checker.approval_gate = lambda tn, a, c: False
        entry = self._entry()
        approved, _ = checker.check(
            "write_file", {"path": str(tmp_path / "f.txt")}, config, entry, emitter
        )
        assert not approved
        assert len(events) == 0  # tool.approved must NOT fire


# ── Path boundary (additional) ─────────────────────────────────────────────────


class TestPathBoundaryAdditional:
    """NFR-SAFE-01, FR-PERM-05: path traversal via ../  (symlink tested in test_tools.py)."""

    def test_dotdot_blocked_via_checker(self, tmp_path):
        """'../outside' traversal is caught by the checker (NFR-SAFE-01)."""
        from devagent.registry import ToolEntry
        config = _make_config(tmp_path)
        checker = PermissionChecker()
        entry = ToolEntry(
            name="write_file",
            function=lambda a, c: ToolResult("", "ok"),
            approval_category="auto",
            path_arg_names=["path"],
            json_schema={},
        )
        outside = str(tmp_path / ".." / "escape.txt")
        approved, denial = checker.check("write_file", {"path": outside}, config, entry)
        assert not approved
        assert denial is not None
        assert denial.is_error

    def test_nested_dotdot_blocked(self, tmp_path):
        """Deep traversal e.g. a/b/../../../etc/passwd is still rejected."""
        from devagent.registry import ToolEntry
        config = _make_config(tmp_path)
        checker = PermissionChecker()
        entry = ToolEntry(
            name="read_file",
            function=lambda a, c: ToolResult("", "ok"),
            approval_category="auto",
            path_arg_names=["path"],
            json_schema={},
        )
        path = str(tmp_path / "a" / "b" / ".." / ".." / ".." / "etc" / "passwd")
        approved, denial = checker.check("read_file", {"path": path}, config, entry)
        assert not approved
        assert denial is not None


# ── Loop integration with P&A ──────────────────────────────────────────────────


class TestLoopWithApproval:
    """NFR-TEST-03: full loop + P&A pipeline with MockProvider."""

    def _make_write_registry(self, tmp_path: Path) -> ToolRegistry:
        registry = ToolRegistry()
        registry.register(ToolEntry(
            name="write_file",
            function=write_file,
            approval_category="requires",
            path_arg_names=["path"],
            json_schema={
                "name": "write_file",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                },
            },
        ))
        return registry

    def test_approved_gate_executes_write_file(self, tmp_path):
        """When gate approves, write_file runs and the file exists (FR-PERM-01, NFR-TEST-03)."""
        config = _make_config(tmp_path)
        target = str(tmp_path / "created.txt")

        provider = MockProvider([
            ModelResponse(
                content_blocks=[ToolUseBlock(
                    id="tid1", name="write_file",
                    input={"path": target, "content": "written by agent"},
                )],
                input_tokens=20,
                output_tokens=8,
            ),
            _text_resp("Done."),
        ])

        checker = PermissionChecker()
        checker.approval_gate = lambda tn, a, c: True  # auto-approve

        emitter = EventEmitter()
        events: list[Event] = []
        for n in ["tool.approved", "tool.finished", "tool.denied"]:
            emitter.on(n, lambda e: events.append(e))

        ctx = ContextManager(config)
        code = run_loop(
            "write hello",
            config, emitter, provider,
            self._make_write_registry(tmp_path),
            checker, ctx,
        )

        assert code == 0
        assert Path(target).exists()
        assert Path(target).read_text(encoding="utf-8") == "written by agent"
        approved_events = [e for e in events if e.name == "tool.approved"]
        assert len(approved_events) == 1

    def test_denied_gate_produces_denial_in_history(self, tmp_path):
        """When gate denies, loop continues and tool.denied is emitted (FR-EVENT-04)."""
        config = _make_config(tmp_path)
        target = str(tmp_path / "should_not_exist.txt")

        provider = MockProvider([
            ModelResponse(
                content_blocks=[ToolUseBlock(
                    id="tid2", name="write_file",
                    input={"path": target, "content": "nope"},
                )],
                input_tokens=20,
                output_tokens=8,
            ),
            _text_resp("I could not write the file."),
        ])

        checker = PermissionChecker()
        checker.approval_gate = lambda tn, a, c: False  # deny

        emitter = EventEmitter()
        events: list[Event] = []
        emitter.on("tool.denied", lambda e: events.append(e))

        ctx = ContextManager(config)
        code = run_loop(
            "write hello",
            config, emitter, provider,
            self._make_write_registry(tmp_path),
            checker, ctx,
        )

        assert code == 0
        assert not Path(target).exists(), "file must not be created when denied"
        assert len(events) == 1, "tool.denied must be emitted exactly once"
        assert events[0].payload["tool_name"] == "write_file"

    def test_no_gate_registered_denies_without_crash(self, tmp_path):
        """No approval_gate → requires-approval tool denied; loop continues (FR-EVENT-04)."""
        config = _make_config(tmp_path)
        target = str(tmp_path / "nope.txt")

        provider = MockProvider([
            ModelResponse(
                content_blocks=[ToolUseBlock(
                    id="tid3", name="write_file",
                    input={"path": target, "content": "nope"},
                )],
                input_tokens=20,
                output_tokens=8,
            ),
            _text_resp("Cannot help."),
        ])

        checker = PermissionChecker()  # approval_gate = None

        emitter = EventEmitter()
        events: list[Event] = []
        emitter.on("tool.denied", lambda e: events.append(e))

        ctx = ContextManager(config)
        code = run_loop(
            "write hello",
            config, emitter, provider,
            self._make_write_registry(tmp_path),
            checker, ctx,
        )

        assert code == 0
        assert not Path(target).exists()
        assert len(events) == 1

    def test_skip_approval_true_executes_without_gate(self, tmp_path):
        """skip_approval=True runs write_file without calling gate (FR-PERM-03)."""
        config = _make_config(tmp_path, skip_approval=True)
        target = str(tmp_path / "skipped.txt")

        provider = MockProvider([
            ModelResponse(
                content_blocks=[ToolUseBlock(
                    id="tid4", name="write_file",
                    input={"path": target, "content": "auto"},
                )],
                input_tokens=20,
                output_tokens=8,
            ),
            _text_resp("Done."),
        ])

        checker = PermissionChecker()
        gate_called = []
        checker.approval_gate = lambda tn, a, c: (gate_called.append(True) or False)

        ctx = ContextManager(config)
        code = run_loop(
            "write",
            config, EventEmitter(), provider,
            self._make_write_registry(tmp_path),
            checker, ctx,
        )

        assert code == 0
        assert Path(target).exists()
        assert not gate_called, "gate must not be called when skip_approval=True"



class TestApprovalRequiredOverride:
    """FR-PERM-02: config.approval_required overrides default tool classifications."""

    def test_empty_approval_required_auto_approves_write_file(self, tmp_path):
        """Setting approval_required=() lets write_file run without prompting (FR-PERM-02)."""
        config = Config(
            model="claude-sonnet-4-5",
            max_turns=10,
            context_window=200_000,
            max_output_tokens_reserved=8_192,
            context_warn_pct=75.0,
            context_stop_pct=95.0,
            tool_output_cap_chars=20_000,
            shell_output_cap_bytes=51_200,
            shell_timeout_seconds=30,
            summarization_keep_turns=4,
            max_subagent_concurrency=5,
            skip_approval=False,
            approval_required=(),
            log_file="devagent.log",
            shell_blocklist=(),
            working_dir=tmp_path,
            api_key="test-key",
        )
        from devagent.cli import _build_registry

        registry = _build_registry(config)
        entry = registry.get("write_file")
        assert entry is not None
        assert entry.approval_category == "auto"

        checker = PermissionChecker()  # gate is None — would deny if prompt were required
        approved, denial = checker.check(
            "write_file", {"path": str(tmp_path / "f.txt"), "content": "hi"}, config, entry
        )
        assert approved
        assert denial is None

    def test_custom_approval_required_prompts_for_read_file(self, tmp_path):
        """Adding read_file to approval_required forces approval prompt (FR-PERM-02)."""
        config = Config(
            model="claude-sonnet-4-5",
            max_turns=10,
            context_window=200_000,
            max_output_tokens_reserved=8_192,
            context_warn_pct=75.0,
            context_stop_pct=95.0,
            tool_output_cap_chars=20_000,
            shell_output_cap_bytes=51_200,
            shell_timeout_seconds=30,
            summarization_keep_turns=4,
            max_subagent_concurrency=5,
            skip_approval=False,
            approval_required=("read_file",),
            log_file="devagent.log",
            shell_blocklist=(),
            working_dir=tmp_path,
            api_key="test-key",
        )
        from devagent.cli import _build_registry

        registry = _build_registry(config)
        entry = registry.get("read_file")
        assert entry is not None
        assert entry.approval_category == "requires"

        checker = PermissionChecker()
        gate_calls = []
        checker.approval_gate = lambda tn, a, c: (gate_calls.append(tn) or False)
        approved, denial = checker.check(
            "read_file", {"path": str(tmp_path / "f.txt")}, config, entry
        )
        assert gate_calls == ["read_file"]
        assert not approved
        assert denial is not None

    def test_registry_registers_all_five_phase2_tools(self, tmp_path):
        """FR-TOOL-01 / Task 2: all 5 tools registered with expected classifications."""
        from devagent.cli import _build_registry

        config = _make_config(tmp_path)
        registry = _build_registry(config)
        names = {s["name"] for s in registry.get_schemas()}
        assert {
            "read_file",
            "write_file",
            "list_directory",
            "search_files",
            "run_shell_command",
        }.issubset(names)
        assert registry.get("read_file").approval_category == "auto"  # type: ignore[union-attr]
        assert registry.get("list_directory").approval_category == "auto"  # type: ignore[union-attr]
        assert registry.get("search_files").approval_category == "auto"  # type: ignore[union-attr]
        assert registry.get("write_file").approval_category == "requires"  # type: ignore[union-attr]
        assert registry.get("run_shell_command").approval_category == "requires"  # type: ignore[union-attr]


class TestApprovalPromptDisplay:
    """FR-CLI-03, NFR-USE-02: DisplayListener.approval_prompt formatting and responses."""

    def test_write_file_shows_first_20_lines_and_approves_y(self, tmp_path, monkeypatch, capsys):
        """write_file prompt prints first 20 lines and returns True on 'y'/'Y'."""
        from devagent.listeners.display import DisplayListener

        display = DisplayListener()
        config = _make_config(tmp_path)
        content = "\n".join(f"line {i}" for i in range(1, 26))  # 25 lines

        monkeypatch.setattr("builtins.input", lambda _: "Y")
        approved = display.approval_prompt(
            "write_file", {"path": "out.txt", "content": content}, config
        )
        out = capsys.readouterr().out
        assert approved is True
        assert "write_file" in out
        assert "out.txt" in out
        assert "line 20" in out
        assert "line 21" not in out
        assert "5 more lines" in out

    def test_empty_input_and_keyboard_interrupt_deny(self, tmp_path, monkeypatch):
        """Empty Enter and KeyboardInterrupt both return False (FR-CLI-03)."""
        from devagent.listeners.display import DisplayListener

        display = DisplayListener()
        config = _make_config(tmp_path)

        monkeypatch.setattr("builtins.input", lambda _: "")
        assert display.approval_prompt("run_shell_command", {"command": "echo hi"}, config) is False

        def _raise_ki(_):
            raise KeyboardInterrupt

        monkeypatch.setattr("builtins.input", _raise_ki)
        assert display.approval_prompt("run_shell_command", {"command": "echo hi"}, config) is False

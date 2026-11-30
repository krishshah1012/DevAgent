"""Tests — read_file tool and path boundary check (FR-TOOL-02, FR-TOOL-09, NFR-SAFE-01)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from devagent.models import Config, ToolResult
from devagent.permissions import PermissionChecker, _check_path_boundary
from devagent.tools.read_file import read_file


def _make_config(working_dir: Path) -> Config:
    return Config(
        model="claude-sonnet-4-5",
        max_turns=50,
        context_window=200_000,
        max_output_tokens_reserved=8_192,
        context_warn_pct=75.0,
        context_stop_pct=95.0,
        tool_output_cap_chars=20_000,
        shell_output_cap_bytes=51_200,
        shell_timeout_seconds=60,
        summarization_keep_turns=4,
        max_subagent_concurrency=5,
        skip_approval=False,
        approval_required=("write_file", "run_shell_command"),
        log_file="devagent.log",
        shell_blocklist=(),
        working_dir=working_dir,
        api_key="test-key",
    )


class TestReadFile:
    def test_reads_existing_file(self, tmp_path):
        (tmp_path / "hello.txt").write_text("hello world", encoding="utf-8")
        config = _make_config(tmp_path)
        result = read_file({"path": str(tmp_path / "hello.txt")}, config)
        assert not result.is_error
        assert result.content == "hello world"

    def test_file_not_found_returns_error(self, tmp_path):
        config = _make_config(tmp_path)
        result = read_file({"path": str(tmp_path / "nonexistent.txt")}, config)
        assert result.is_error
        assert "file not found" in result.content.lower() or "nonexistent" in result.content

    def test_permission_error_returns_error(self, tmp_path):
        """Permission errors return an error ToolResult (not an exception)."""
        f = tmp_path / "file.txt"
        f.write_text("secret", encoding="utf-8")
        config = _make_config(tmp_path)
        # We can't reliably simulate PermissionError on Windows in tests,
        # so just verify the tool catches OSError generically by patching.
        import unittest.mock as mock
        with mock.patch("builtins.open", side_effect=PermissionError("denied")):
            result = read_file({"path": str(f)}, config)
        assert result.is_error
        assert "permission" in result.content.lower()


class TestPathBoundaryCheck:
    def test_path_inside_working_dir_allowed(self, tmp_path):
        config = _make_config(tmp_path)
        result = _check_path_boundary(str(tmp_path / "file.txt"), "read_file", config)
        assert result is None  # None = allowed

    def test_path_outside_working_dir_rejected(self, tmp_path):
        """read_file("../../etc/passwd") is rejected (FR-TOOL-09)."""
        config = _make_config(tmp_path)
        # Construct a path that resolves outside tmp_path
        outside = str(tmp_path.parent / "other" / "file.txt")
        result = _check_path_boundary(outside, "read_file", config)
        assert result is not None
        assert result.is_error
        assert "outside" in result.content.lower() or "working directory" in result.content.lower()

    def test_dotdot_traversal_rejected(self, tmp_path):
        """'../../etc/passwd' style traversal is rejected."""
        config = _make_config(tmp_path)
        traversal = str(tmp_path / ".." / ".." / "etc" / "passwd")
        result = _check_path_boundary(traversal, "read_file", config)
        assert result is not None
        assert result.is_error

    def test_symlink_outside_rejected(self, tmp_path):
        """A symlink inside working_dir that points outside is rejected (NFR-SAFE-01)."""
        # Create a file outside working dir
        outside_dir = tmp_path.parent / "outside"
        outside_dir.mkdir(exist_ok=True)
        outside_file = outside_dir / "secret.txt"
        outside_file.write_text("secret", encoding="utf-8")

        # Create a symlink inside working_dir that points to it
        link = tmp_path / "link_to_secret"
        try:
            link.symlink_to(outside_file)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks not supported on this platform")

        config = _make_config(tmp_path)
        result = _check_path_boundary(str(link), "read_file", config)
        assert result is not None
        assert result.is_error


class TestPermissionCheckerIntegration:
    def test_path_boundary_violation_produces_denied_result(self, tmp_path):
        from devagent.registry import ToolEntry
        config = _make_config(tmp_path)
        checker = PermissionChecker()

        # Create a fake ToolEntry with path_arg_names
        entry = ToolEntry(
            name="read_file",
            function=lambda args, cfg: ToolResult("", "ok"),
            approval_category="auto",
            path_arg_names=["path"],
            json_schema={},
        )

        outside_path = str(tmp_path.parent / "etc" / "passwd")
        approved, denial = checker.check("read_file", {"path": outside_path}, config, entry)
        assert not approved
        assert denial is not None
        assert denial.is_error

    def test_valid_path_is_approved(self, tmp_path):
        from devagent.registry import ToolEntry
        config = _make_config(tmp_path)
        checker = PermissionChecker()

        entry = ToolEntry(
            name="read_file",
            function=lambda args, cfg: ToolResult("", "ok"),
            approval_category="auto",
            path_arg_names=["path"],
            json_schema={},
        )

        approved, denial = checker.check(
            "read_file", {"path": str(tmp_path / "file.txt")}, config, entry
        )
        assert approved
        assert denial is None


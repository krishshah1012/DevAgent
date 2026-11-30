"""Tests — Config Loader (FR-CFG-01..06)."""

from __future__ import annotations

import os
import sys
import textwrap
from pathlib import Path

import pytest

from devagent.config import load_config


# ── Helpers ───────────────────────────────────────────────────────────────────


def _write_toml(path: Path, content: str) -> None:
    path.write_text(textwrap.dedent(content), encoding="utf-8")


# ── Tests ─────────────────────────────────────────────────────────────────────


class TestConfigDefaults:
    def test_all_defaults_applied(self, tmp_path, monkeypatch):
        """No config file → all built-in defaults apply without error."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        cfg = load_config()
        assert cfg.model == "claude-sonnet-4-5"
        assert cfg.max_turns == 50
        assert cfg.context_window == 200_000
        assert cfg.max_output_tokens_reserved == 8_192
        assert cfg.context_warn_pct == 75.0
        assert cfg.context_stop_pct == 95.0
        assert cfg.tool_output_cap_chars == 20_000
        assert cfg.shell_output_cap_bytes == 51_200
        assert cfg.shell_timeout_seconds == 60
        assert cfg.summarization_keep_turns == 4
        assert cfg.max_subagent_concurrency == 5
        assert cfg.skip_approval is False
        assert set(cfg.approval_required) == {"write_file", "run_shell_command"}
        assert cfg.log_file == "devagent.log"
        assert cfg.shell_blocklist == ()

    def test_working_dir_is_realpath(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        cfg = load_config()
        assert cfg.working_dir == Path(os.path.realpath(str(tmp_path)))

    def test_api_key_from_env(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-123")
        cfg = load_config()
        assert cfg.api_key == "sk-test-123"


class TestConfigFile:
    def test_valid_config_file_overrides_defaults(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        _write_toml(
            tmp_path / "devagent.toml",
            """
            model = "claude-haiku-4-5"
            max_turns = 10
            context_warn_pct = 60
            context_stop_pct = 90
            """,
        )
        cfg = load_config()
        assert cfg.model == "claude-haiku-4-5"
        assert cfg.max_turns == 10
        assert cfg.context_warn_pct == 60.0
        assert cfg.context_stop_pct == 90.0
        # other settings still default
        assert cfg.context_window == 200_000

    def test_shell_blocklist_loaded(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        _write_toml(
            tmp_path / "devagent.toml",
            'shell_blocklist = ["git push", "rm -rf"]',
        )
        cfg = load_config()
        assert "git push" in cfg.shell_blocklist
        assert "rm -rf" in cfg.shell_blocklist


class TestConfigValidation:
    def test_invalid_max_turns_type_exits(self, tmp_path, monkeypatch):
        """max_turns: "banana" → startup error, exit 1 (FR-CFG-04)."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        _write_toml(tmp_path / "devagent.toml", 'max_turns = "banana"')
        with pytest.raises(SystemExit) as exc_info:
            load_config()
        assert exc_info.value.code == 1

    def test_invalid_range_warn_gte_stop_exits(self, tmp_path, monkeypatch):
        """context_warn_pct >= context_stop_pct → startup error (FR-CFG-04)."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        _write_toml(
            tmp_path / "devagent.toml",
            "context_warn_pct = 97\ncontext_stop_pct = 95",
        )
        with pytest.raises(SystemExit) as exc_info:
            load_config()
        assert exc_info.value.code == 1

    def test_max_turns_zero_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        _write_toml(tmp_path / "devagent.toml", "max_turns = 0")
        with pytest.raises(SystemExit) as exc_info:
            load_config()
        assert exc_info.value.code == 1

    def test_shell_timeout_zero_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        _write_toml(tmp_path / "devagent.toml", "shell_timeout_seconds = 0")
        with pytest.raises(SystemExit) as exc_info:
            load_config()
        assert exc_info.value.code == 1


class TestMissingApiKey:
    def test_missing_api_key_exits(self, tmp_path, monkeypatch):
        """Missing ANTHROPIC_API_KEY → exit 1 naming the variable (FR-CFG-03)."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        with pytest.raises(SystemExit) as exc_info:
            load_config()
        assert exc_info.value.code == 1


class TestPriority:
    def test_cli_flag_overrides_file(self, tmp_path, monkeypatch):
        """CLI flag > config file > default (FR-CFG-05)."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        _write_toml(tmp_path / "devagent.toml", "max_turns = 30")
        cfg = load_config(max_turns=10)
        assert cfg.max_turns == 10

    def test_yes_flag_enables_skip_approval(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        cfg = load_config(skip_approval=True)
        assert cfg.skip_approval is True


class TestConfigPath:
    def test_explicit_config_path_not_found_exits(self, tmp_path, monkeypatch):
        """--config path that doesn't exist → exit 1 (FR-CFG-01)."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        with pytest.raises(SystemExit) as exc_info:
            load_config(config_path=str(tmp_path / "nonexistent.toml"))
        assert exc_info.value.code == 1

    def test_explicit_config_path_used(self, tmp_path, monkeypatch):
        """--config explicit path is loaded (FR-CFG-01)."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        cfg_file = tmp_path / "custom.toml"
        _write_toml(cfg_file, "max_turns = 7")
        cfg = load_config(config_path=str(cfg_file))
        assert cfg.max_turns == 7


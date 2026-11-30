"""Tests — Logger Listener (FR-LOG-01..04)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from devagent.listeners.logger import LoggerListener
from devagent.models import Config, Event


def _make_config(tmp_path: Path, log_file: str = "devagent.log") -> Config:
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
        log_file=log_file,
        shell_blocklist=(),
        working_dir=Path(os.path.realpath(str(tmp_path))),
        api_key="test-key",
    )


def _make_event(name: str, turn: int | None = 1, payload: dict | None = None) -> Event:
    return Event(
        name=name,
        turn=turn,
        timestamp=datetime.now(timezone.utc).isoformat(),
        payload=payload if payload is not None else {"key": "value"},
    )


class TestLoggerListener:
    def test_log_file_created(self, tmp_path):
        """Logger creates the log file on startup (FR-LOG-01)."""
        config = _make_config(tmp_path)
        logger = LoggerListener(config)
        logger.handle(_make_event("loop.started", turn=None))
        logger.close()
        log_path = tmp_path / "devagent.log"
        assert log_path.exists()

    def test_each_event_produces_valid_json_line(self, tmp_path):
        """Each event produces one valid JSON line (FR-LOG-02)."""
        config = _make_config(tmp_path)
        logger = LoggerListener(config)

        events = [
            _make_event("loop.started", turn=None, payload={"task": "do it"}),
            _make_event("loop.turn_started", turn=1, payload={"turn": 1}),
            _make_event("loop.finished", turn=2, payload={"turn": 2, "final_message": "done"}),
        ]
        for ev in events:
            logger.handle(ev)
        logger.close()

        lines = (tmp_path / "devagent.log").read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 3
        for line in lines:
            parsed = json.loads(line)
            assert "timestamp" in parsed
            assert "event" in parsed
            assert "turn" in parsed
            assert "payload" in parsed

    def test_log_entry_fields_match_event(self, tmp_path):
        """Log entries have correct timestamp, event name, turn, payload (FR-LOG-02)."""
        config = _make_config(tmp_path)
        logger = LoggerListener(config)

        ev = _make_event(
            "tool.started",
            turn=3,
            payload={"tool_name": "read_file", "args": {"path": "/tmp/f"}},
        )
        logger.handle(ev)
        logger.close()

        line = (tmp_path / "devagent.log").read_text(encoding="utf-8").strip()
        parsed = json.loads(line)
        assert parsed["event"] == "tool.started"
        assert parsed["turn"] == 3
        assert parsed["payload"]["tool_name"] == "read_file"

    def test_io_error_does_not_crash(self, tmp_path):
        """Logger I/O errors print a warning to stderr but do not crash (FR-LOG-04)."""
        config = _make_config(tmp_path, log_file="/nonexistent_dir/devagent.log")
        logger = LoggerListener(config)
        logger.handle(_make_event("loop.started", turn=None))  # must not raise
        logger.close()

    def test_null_turn_logged_as_null(self, tmp_path):
        """Events with turn=None are logged with JSON null."""
        config = _make_config(tmp_path)
        logger = LoggerListener(config)
        logger.handle(_make_event("loop.started", turn=None, payload={"task": "hi"}))
        logger.close()

        line = (tmp_path / "devagent.log").read_text(encoding="utf-8").strip()
        parsed = json.loads(line)
        assert parsed["turn"] is None

    def test_multiple_events_all_logged(self, tmp_path):
        """All emitted events appear in the log file."""
        config = _make_config(tmp_path)
        logger = LoggerListener(config)
        for i in range(5):
            logger.handle(_make_event(f"event.{i}", turn=i))
        logger.close()

        lines = (tmp_path / "devagent.log").read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 5
        names = [json.loads(ln)["event"] for ln in lines]
        for i in range(5):
            assert f"event.{i}" in names

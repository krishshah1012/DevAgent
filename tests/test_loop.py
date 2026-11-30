"""Tests — Agent Loop with MockProvider (FR-LOOP-01..09, NFR-TEST-01).

All tests run offline with no API key.
"""

from __future__ import annotations

import os
import signal
from pathlib import Path

import pytest

from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.loop import run_loop
from devagent.models import Config, ModelResponse, ToolResult, ToolUseBlock
from devagent.permissions import PermissionChecker
from devagent.provider import FatalProviderError, MockProvider
from devagent.registry import ToolEntry, ToolRegistry
from devagent.tools.read_file import READ_FILE_SCHEMA, read_file


# ── Shared fakes ──────────────────────────────────────────────────────────────


class _FakeTextBlock:
    """Minimal stand-in for the Anthropic SDK's TextBlock (no SDK import needed)."""

    def __init__(self, text: str) -> None:
        self.type = "text"
        self.text = text


# ── Response builders ─────────────────────────────────────────────────────────


def _text_resp(text: str = "Done.", input_tok: int = 10, output_tok: int = 5) -> ModelResponse:
    """Model response with one text block and no tool calls → loop exits normally."""
    return ModelResponse(
        content_blocks=[_FakeTextBlock(text)],
        input_tokens=input_tok,
        output_tokens=output_tok,
    )


def _tool_resp(name: str, tool_id: str = "tid1", inp: dict | None = None) -> ModelResponse:
    """Model response with a single tool-use block."""
    return ModelResponse(
        content_blocks=[ToolUseBlock(id=tool_id, name=name, input=inp or {})],
        input_tokens=20,
        output_tokens=8,
    )


def _empty_resp() -> ModelResponse:
    """Model returns a response with no content and no tool calls (section 5.1 edge case)."""
    return ModelResponse(content_blocks=[], input_tokens=5, output_tokens=0)


# ── Wiring helpers ────────────────────────────────────────────────────────────


def _make_config(tmp_path: Path, max_turns: int = 10) -> Config:
    return Config(
        model="claude-sonnet-4-5",
        max_turns=max_turns,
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
        working_dir=Path(os.path.realpath(str(tmp_path))),
        api_key="test-key",
    )


def _make_registry(tmp_path: Path) -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(
        ToolEntry(
            name="read_file",
            function=read_file,
            approval_category="auto",
            path_arg_names=["path"],
            json_schema=READ_FILE_SCHEMA,
        )
    )
    return reg


def _make_wiring(tmp_path: Path, max_turns: int = 10):
    config = _make_config(tmp_path, max_turns)
    emitter = EventEmitter()
    registry = _make_registry(tmp_path)
    checker = PermissionChecker()
    ctx_mgr = ContextManager(config)
    return config, emitter, registry, checker, ctx_mgr


# ── Tests: normal exit ────────────────────────────────────────────────────────


class TestLoopNormalExit:
    def test_no_tool_calls_exits_zero(self, tmp_path):
        """Model returns no tool calls → loop.finished, exit 0 (FR-LOOP-03)."""
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)
        events = []
        emitter.on("loop.finished", lambda e: events.append(e.name))

        provider = MockProvider([_text_resp("All done.")])
        code = run_loop("do something", config, emitter, provider, registry, checker, ctx)

        assert code == 0
        assert "loop.finished" in events

    def test_empty_response_exits_zero(self, tmp_path):
        """Model returns empty content → treated as finished (section 5.1 edge case)."""
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)
        events = []
        emitter.on("loop.finished", lambda e: events.append(e.name))

        provider = MockProvider([_empty_resp()])
        code = run_loop("do something", config, emitter, provider, registry, checker, ctx)
        assert code == 0
        assert "loop.finished" in events

    def test_read_file_then_done(self, tmp_path):
        """Model calls read_file → tool executes → model returns no tools → exit 0."""
        (tmp_path / "notes.txt").write_text("hello notes", encoding="utf-8")

        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)
        tool_events: list = []
        emitter.on("tool.started", lambda e: tool_events.append(e.payload["tool_name"]))
        emitter.on("tool.finished", lambda e: tool_events.append(("done", e.payload["tool_name"])))

        provider = MockProvider([
            _tool_resp("read_file", "t1", {"path": str(tmp_path / "notes.txt")}),
            _text_resp("I read the file."),
        ])
        code = run_loop("read notes.txt", config, emitter, provider, registry, checker, ctx)

        assert code == 0
        assert "read_file" in tool_events
        assert ("done", "read_file") in tool_events


# ── Tests: turn limit ─────────────────────────────────────────────────────────


class TestTurnLimit:
    def test_max_turns_emits_turn_limit_reached(self, tmp_path):
        """Turn count = max_turns → loop.turn_limit_reached, exit 0 (FR-LOOP-04)."""
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path, max_turns=1)
        events = []
        emitter.on("loop.turn_limit_reached", lambda e: events.append(e.name))

        # Return a tool call so the loop wants to continue, but max_turns=1 stops it
        provider = MockProvider([
            _tool_resp("read_file", "t1", {"path": str(tmp_path / "x.txt")}),
        ])
        code = run_loop("do work", config, emitter, provider, registry, checker, ctx)

        assert code == 0
        assert "loop.turn_limit_reached" in events


# ── Tests: SIGINT ─────────────────────────────────────────────────────────────


class TestSIGINT:
    def test_interrupted_flag_before_dispatch_exits_130(self, tmp_path):
        """SIGINT signal causes loop to emit loop.interrupted and exit 130 (FR-LOOP-09).

        Uses signal.raise_signal (Python 3.8+) to send SIGINT from within the
        provider, so the flag is set before the tool dispatch check.
        """
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)
        events: list = []
        emitter.on("loop.interrupted", lambda e: events.append(e.name))

        call_count = 0

        class _SIGINTProvider:
            def complete(self, messages, tool_schemas, system_prompt):
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    # Raise SIGINT while inside the provider call.
                    # The handler sets interrupted=True; the loop checks it before
                    # the first tool dispatch and exits 130.
                    signal.raise_signal(signal.SIGINT)
                    return _tool_resp("read_file", "t1", {"path": str(tmp_path / "x.txt")})
                return _text_resp("done")

        code = run_loop("do work", config, emitter, _SIGINTProvider(), registry, checker, ctx)
        assert code == 130
        assert "loop.interrupted" in events


# ── Tests: unknown tool ───────────────────────────────────────────────────────


class TestUnknownTool:
    def test_unknown_tool_produces_error_result_loop_continues(self, tmp_path):
        """Unknown tool name → error ToolResult in history, loop continues (FR-LOOP-05)."""
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)
        error_events: list = []
        emitter.on("tool.error", lambda e: error_events.append(e.payload["tool_name"]))

        provider = MockProvider([
            _tool_resp("nonexistent_tool", "t1"),
            _text_resp("OK done."),
        ])
        code = run_loop("do it", config, emitter, provider, registry, checker, ctx)

        assert code == 0
        assert "nonexistent_tool" in error_events


# ── Tests: tool exception ─────────────────────────────────────────────────────


class TestToolException:
    def test_tool_exception_becomes_error_result_loop_continues(self, tmp_path):
        """Tool that raises → error result in history, loop continues (FR-LOOP-05, NFR-REL-01)."""
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)

        def _exploding_tool(args, cfg):
            raise ValueError("I always explode")

        registry.register(
            ToolEntry(
                name="exploding_tool",
                function=_exploding_tool,
                approval_category="auto",
                path_arg_names=[],
                json_schema={
                    "name": "exploding_tool",
                    "input_schema": {"type": "object", "properties": {}},
                },
            )
        )

        error_events: list = []
        emitter.on("tool.error", lambda e: error_events.append(e.payload["error"]))

        provider = MockProvider([
            _tool_resp("exploding_tool", "t1"),
            _text_resp("recovered"),
        ])
        code = run_loop("try it", config, emitter, provider, registry, checker, ctx)

        assert code == 0
        assert any("explode" in e for e in error_events)


# ── Tests: listener exception doesn't crash loop ──────────────────────────────


class TestListenerException:
    def test_listener_exception_does_not_crash_loop(self, tmp_path):
        """A listener that always raises must not crash the loop (FR-EVENT-05, NFR-REL-01)."""
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)

        def _bad_listener(e):
            raise RuntimeError("bad listener")

        emitter.on("loop.turn_started", _bad_listener)
        emitter.on("loop.api_response", _bad_listener)

        provider = MockProvider([_text_resp("done")])
        # Must not raise
        code = run_loop("do it", config, emitter, provider, registry, checker, ctx)
        assert code == 0


# ── Tests: event payloads ─────────────────────────────────────────────────────


class TestEvents:
    def test_all_expected_events_emitted(self, tmp_path):
        """Check the key events are emitted during a normal run (FR-LOOP-08)."""
        (tmp_path / "f.txt").write_text("content", encoding="utf-8")
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)
        seen: set = set()

        for ev_name in [
            "loop.started", "loop.turn_started", "loop.api_request",
            "loop.api_response", "tool.started", "tool.finished", "loop.finished",
        ]:
            emitter.on(ev_name, lambda e: seen.add(e.name))

        provider = MockProvider([
            _tool_resp("read_file", "t1", {"path": str(tmp_path / "f.txt")}),
            _text_resp("done"),
        ])
        run_loop("read file", config, emitter, provider, registry, checker, ctx)

        for expected in [
            "loop.started", "loop.turn_started", "loop.api_request",
            "loop.api_response", "tool.started", "tool.finished", "loop.finished",
        ]:
            assert expected in seen, f"Event not seen: {expected}"

    def test_api_response_payload_has_required_fields(self, tmp_path):
        """loop.api_response payload contains context_pct, session tokens (FR-EVENT-02)."""
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)
        payloads: list = []
        emitter.on("loop.api_response", lambda e: payloads.append(e.payload))

        provider = MockProvider([_text_resp("done")])
        run_loop("do it", config, emitter, provider, registry, checker, ctx)

        assert len(payloads) >= 1
        p = payloads[0]
        assert "context_pct" in p
        assert "session_input_tokens" in p
        assert "session_output_tokens" in p
        assert "input_tokens" in p
        assert "output_tokens" in p


# ── Tests: token tracking (FR-CTX-01, FR-CLI-02, FR-CLI-05) ──────────────────


class TestTokenTracking:
    def test_known_usage_produces_nonzero_session_totals(self, tmp_path):
        """MockProvider with known token counts → session totals are non-zero and correct.

        This is the regression test for the bug where ContextManager.record() was
        a no-op stub, causing Input tokens: 0, Output tokens: 0, Context: 0.0% on
        every real run even when the API returned real usage numbers.
        """
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)
        payloads: list = []
        emitter.on("loop.api_response", lambda e: payloads.append(e.payload))

        # Two-turn run: tool call (input=200, output=30) then text reply (input=400, output=15)
        provider = MockProvider([
            ModelResponse(
                content_blocks=[ToolUseBlock(id="t1", name="nonexistent", input={})],
                input_tokens=200,
                output_tokens=30,
                cache_read_input_tokens=0,
            ),
            ModelResponse(
                content_blocks=[_FakeTextBlock("done")],
                input_tokens=400,
                output_tokens=15,
                cache_read_input_tokens=5,
            ),
        ])
        run_loop("do it", config, emitter, provider, registry, checker, ctx)

        assert len(payloads) == 2, "Expected exactly two loop.api_response events"

        # Turn 1: input=200, output=30, cache=0
        p1 = payloads[0]
        assert p1["input_tokens"] == 200
        assert p1["output_tokens"] == 30
        assert p1["session_input_tokens"] == 200   # 200 + 0 cache
        assert p1["session_output_tokens"] == 30
        assert p1["context_pct"] > 0.0, "context_pct must be non-zero after a real response"

        # Turn 2: input=400, output=15, cache=5 → cumulative session totals
        p2 = payloads[1]
        assert p2["input_tokens"] == 400
        assert p2["output_tokens"] == 15
        # Session totals accumulate: (200+0) + (400+5) = 605 input; 30+15 = 45 output
        assert p2["session_input_tokens"] == 605
        assert p2["session_output_tokens"] == 45
        assert p2["context_pct"] > 0.0

    def test_context_pct_formula(self, tmp_path):
        """context_pct = (input + cache_read + output) / usable_window * 100.

        Config: context_window=200_000, max_output_tokens_reserved=8_192
        → usable_window = 191_808
        Response: input=80_000, output=2_000, cache_read=5_000
        → pct = 87_000 / 191_808 * 100 ≈ 45.36%  (non-zero, non-100)
        """
        config, emitter, registry, checker, ctx = _make_wiring(tmp_path)
        payloads: list = []
        emitter.on("loop.api_response", lambda e: payloads.append(e.payload))

        provider = MockProvider([
            ModelResponse(
                content_blocks=[_FakeTextBlock("done")],
                input_tokens=80_000,
                output_tokens=2_000,
                cache_read_input_tokens=5_000,
            ),
        ])
        run_loop("do it", config, emitter, provider, registry, checker, ctx)

        p = payloads[0]
        usable = 200_000 - 8_192  # 191_808
        expected_pct = (80_000 + 5_000 + 2_000) / usable * 100
        assert abs(p["context_pct"] - expected_pct) < 0.01, (
            f"context_pct {p['context_pct']:.4f} != expected {expected_pct:.4f}"
        )

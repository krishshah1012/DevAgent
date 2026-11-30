"""Tests — Phase 3: Context Manager, summarisation, display, and HTTP 400 handling.

All tests run offline with MockProvider or mocked SDK calls (no API key required).
Every test documents the requirement ID(s) it verifies.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import anthropic
import pytest

from devagent.context import ContextManager, _find_cut_index
from devagent.events import EventEmitter
from devagent.listeners.display import DisplayListener
from devagent.loop import run_loop
from devagent.models import Config, Event, Message, ModelResponse, ToolResult, ToolUseBlock
from devagent.permissions import PermissionChecker
from devagent.prompts import SUMMARIZATION_PROMPT
from devagent.provider import (
    AnthropicProvider,
    FatalProviderError,
    MockProvider,
    PromptTooLongError,
)
from devagent.registry import ToolEntry, ToolRegistry


# ── Helpers ───────────────────────────────────────────────────────────────────


class _FakeTextBlock:
    """Minimal stand-in for an SDK TextBlock."""

    def __init__(self, text: str) -> None:
        self.type = "text"
        self.text = text


def _make_config(
    tmp_path: Path,
    *,
    context_window: int = 108_192,
    max_output_tokens_reserved: int = 8_192,
    context_warn_pct: float = 75.0,
    context_stop_pct: float = 95.0,
    summarization_keep_turns: int = 4,
    max_turns: int = 20,
) -> Config:
    """Default usable_window = 108_192 - 8_192 = 100_000 for easy math."""
    return Config(
        model="claude-sonnet-4-5",
        max_turns=max_turns,
        context_window=context_window,
        max_output_tokens_reserved=max_output_tokens_reserved,
        context_warn_pct=context_warn_pct,
        context_stop_pct=context_stop_pct,
        tool_output_cap_chars=20_000,
        shell_output_cap_bytes=51_200,
        shell_timeout_seconds=60,
        summarization_keep_turns=summarization_keep_turns,
        max_subagent_concurrency=5,
        skip_approval=True,
        approval_required=("write_file", "run_shell_command"),
        log_file="devagent.log",
        shell_blocklist=(),
        working_dir=tmp_path,
        api_key="test-key",
    )


def _make_turns_history(num_turns: int, content_len: int = 20) -> list[Message]:
    """Build [user(task), (assistant(tool_use), user(tool_result)) * num_turns]."""
    history: list[Message] = [Message(role="user", content="Initial task prompt")]
    for i in range(1, num_turns + 1):
        tid = f"call_{i}"
        history.append(
            Message(
                role="assistant",
                content=[
                    {
                        "type": "tool_use",
                        "id": tid,
                        "name": "read_file",
                        "input": {"path": f"file_{i}.txt"},
                    }
                ],
            )
        )
        history.append(
            Message(
                role="user",
                content=[
                    {
                        "type": "tool_result",
                        "tool_use_id": tid,
                        "content": f"turn_{i}_" + ("x" * content_len),
                        "is_error": False,
                    }
                ],
            )
        )
    return history


class _CapturingProvider:
    """Mock provider that records every complete() call's arguments."""

    def __init__(self, responses: list[ModelResponse | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        messages: list[Message],
        tool_schemas: list[dict[str, Any]],
        system_prompt: str,
    ) -> ModelResponse:
        self.calls.append(
            {
                "messages": list(messages),
                "tool_schemas": list(tool_schemas),
                "system_prompt": system_prompt,
            }
        )
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _collect_emitter() -> tuple[EventEmitter, list[Event]]:
    emitter = EventEmitter()
    events: list[Event] = []
    for name in [
        "loop.started",
        "loop.turn_started",
        "loop.api_request",
        "loop.api_response",
        "tool.started",
        "tool.finished",
        "tool.error",
        "context.warn",
        "context.summarizing",
        "context.summarized",
        "context.limit_reached",
        "loop.finished",
        "loop.turn_limit_reached",
    ]:
        emitter.on(name, lambda e: events.append(e))
    return emitter, events


# ── FR-CTX-01, FR-CTX-02, FR-SUB-09 ──────────────────────────────────────────


class TestTokenCalculationAndTotals:
    """FR-CTX-01, FR-CTX-02, FR-SUB-09."""

    def test_context_pct_includes_cache_read_tokens(self, tmp_path):
        """FR-CTX-01, FR-CTX-02: 80k in + 2k out + 5k cache / 100k = 87.0%."""
        config = _make_config(tmp_path)  # usable = 100,000
        ctx = ContextManager(config)
        ctx.record(input_tokens=80_000, output_tokens=2_000, cache_read_input_tokens=5_000)

        assert ctx.context_pct() == pytest.approx(87.0)
        assert ctx.session_input_tokens == 85_000
        assert ctx.session_output_tokens == 2_000

    def test_add_subagent_tokens_updates_totals_not_context_pct(self, tmp_path):
        """FR-SUB-09: add_subagent_tokens updates session totals without altering context_pct."""
        config = _make_config(tmp_path)
        ctx = ContextManager(config)
        ctx.record(input_tokens=10_000, output_tokens=500, cache_read_input_tokens=0)
        pct_before = ctx.context_pct()

        ctx.add_subagent_tokens(input_tokens=4_000, output_tokens=300)

        assert ctx.session_input_tokens == 14_000
        assert ctx.session_output_tokens == 800
        assert ctx.context_pct() == pytest.approx(pct_before)


# ── FR-CTX-03, FR-CTX-05, FR-CTX-06 ──────────────────────────────────────────


class TestWarnThresholdAndPreCallEstimate:
    """FR-CTX-03, FR-CTX-05, FR-CTX-06."""

    def test_warn_threshold_triggers_summarization_with_prompt_and_no_tools(self, tmp_path):
        """FR-CTX-05, FR-CTX-06: warn pct triggers out-of-loop summary with SUMMARIZATION_PROMPT and tools=[]."""
        config = _make_config(tmp_path, summarization_keep_turns=4)
        ctx = ContextManager(config)
        ctx.record(input_tokens=74_000, output_tokens=2_000, cache_read_input_tokens=0)  # 76.0%

        history = _make_turns_history(6)
        provider = _CapturingProvider([
            ModelResponse(
                content_blocks=[_FakeTextBlock("Preserved summary.")],
                input_tokens=500,
                output_tokens=50,
            )
        ])
        emitter, events = _collect_emitter()

        result = ctx.pre_call_check(history, 0, emitter, provider, turn=7)

        assert result == "proceed"
        assert len(provider.calls) == 1
        call = provider.calls[0]
        assert call["tool_schemas"] == []
        assert call["system_prompt"] == SUMMARIZATION_PROMPT
        for topic in ("task", "file path", "decision", "unresolved error"):
            assert topic in SUMMARIZATION_PROMPT.lower()

        names = [e.name for e in events]
        assert "context.warn" in names
        assert "context.summarizing" in names
        assert "context.summarized" in names

    def test_pre_call_estimate_triggers_summarization_before_api_call(self, tmp_path):
        """FR-CTX-03: large new_tool_result_chars pushes estimate > warn_pct and summarizes before API call."""
        config = _make_config(tmp_path, summarization_keep_turns=2)
        ctx = ContextManager(config)
        # Actual context is 70.0% (< 75% warn), but 24,000 new chars (+6,000 est tokens) -> 76.0%
        ctx.record(input_tokens=69_000, output_tokens=1_000, cache_read_input_tokens=0)

        history = _make_turns_history(4)
        provider = _CapturingProvider([
            ModelResponse(
                content_blocks=[_FakeTextBlock("Short summary.")],
                input_tokens=300,
                output_tokens=20,
            )
        ])
        emitter, events = _collect_emitter()

        result = ctx.pre_call_check(history, 24_000, emitter, provider, turn=5)

        assert result == "proceed"
        assert len(provider.calls) == 1
        summarized = [e for e in events if e.name == "context.summarized"][0]
        assert summarized.payload["pct_before"] == pytest.approx(76.0)
        assert summarized.payload["pct_after"] < 75.0


# ── FR-CTX-07, FR-EVENT-02, FR-CLI-02 ────────────────────────────────────────


class TestSummarizationWalkAndPercentages:
    """FR-CTX-07, FR-EVENT-02, FR-CLI-02."""

    def test_walk_keeps_exact_turns_and_never_splits_tool_pair(self, tmp_path):
        """FR-CTX-07: 6 turns with keep=4 keeps 4 complete turns; tool_use and matching tool_result stay together."""
        config = _make_config(tmp_path, summarization_keep_turns=4)
        ctx = ContextManager(config)
        ctx.record(input_tokens=80_000, output_tokens=1_000, cache_read_input_tokens=0)  # 81.0%

        history = _make_turns_history(6)
        provider = _CapturingProvider([
            ModelResponse(
                content_blocks=[_FakeTextBlock("Turns 1-2 compressed.")],
                input_tokens=400,
                output_tokens=30,
            )
        ])
        emitter, events = _collect_emitter()

        result = ctx.pre_call_check(history, 0, emitter, provider, turn=7)

        assert result == "proceed"
        # 1 summary message + 4 turns * 2 messages = 9 messages
        assert len(history) == 9
        assert history[0].role == "user"
        assert "Turns 1-2 compressed." in history[0].content

        # Retained turns are turns 3..6, each assistant(tool_use) immediately paired with user(tool_result)
        retained_tool_ids: list[str] = []
        for idx in range(1, len(history), 2):
            asst_msg = history[idx]
            user_msg = history[idx + 1]
            assert asst_msg.role == "assistant"
            assert user_msg.role == "user"
            use_id = asst_msg.content[0]["id"]  # type: ignore[index]
            res_id = user_msg.content[0]["tool_use_id"]  # type: ignore[index]
            assert use_id == res_id
            retained_tool_ids.append(use_id)

        assert retained_tool_ids == ["call_3", "call_4", "call_5", "call_6"]

        # Prefix sent to summarization ended cleanly on turn 2's tool_result
        # (followed by the summarization instruction user message).
        prefix_sent = provider.calls[0]["messages"]
        assert len(prefix_sent) == 6  # initial user task + turns 1 & 2 (4 msgs) + prompt
        assert prefix_sent[-2].content[0]["tool_use_id"] == "call_2"
        assert prefix_sent[-1].role == "user"

    def test_summarized_event_and_display_include_pct_before_and_after(self, tmp_path, capsys):
        """FR-EVENT-02, FR-CLI-02: context.summarized includes pct_before/pct_after and display prints both."""
        config = _make_config(tmp_path, summarization_keep_turns=2)
        ctx = ContextManager(config)
        ctx.record(input_tokens=80_000, output_tokens=0, cache_read_input_tokens=0)  # 80.0%

        history = _make_turns_history(4, content_len=40)
        provider = _CapturingProvider([
            ModelResponse(
                content_blocks=[_FakeTextBlock("Compressed summary.")],
                input_tokens=300,
                output_tokens=40,
            )
        ])
        emitter, events = _collect_emitter()
        display = DisplayListener()
        for name in ["context.warn", "context.summarizing", "context.summarized"]:
            emitter.on(name, display.handle)

        ctx.pre_call_check(history, 0, emitter, provider, turn=5)

        ev = [e for e in events if e.name == "context.summarized"][0]
        assert ev.payload["messages_removed"] == 5
        assert ev.payload["summary_length_tokens"] == len("Compressed summary.") // 4
        assert ev.payload["pct_before"] == pytest.approx(80.0)
        assert ev.payload["pct_after"] < 1.0

        out = capsys.readouterr().out
        assert "80.0%" in out
        assert f"{ev.payload['pct_after']:.1f}%" in out

    def test_post_summarization_still_above_warn_proceeds_without_looping(self, tmp_path):
        """FR-CTX-07 / Decision 15: if pct_after >= warn and < stop, emit warn and proceed without re-summarizing."""
        # usable = 10,000 - 2,000 = 8,000; warn = 75% (6,000), stop = 95% (7,600)
        config = _make_config(
            tmp_path,
            context_window=10_000,
            max_output_tokens_reserved=2_000,
            summarization_keep_turns=2,
        )
        ctx = ContextManager(config)
        ctx.record(input_tokens=6_400, output_tokens=400, cache_read_input_tokens=0)  # 85.0%

        # Keep 2 turns whose content totals ~26,000 chars -> ~6,500 tokens (~81.25% >= 75%, < 95%)
        history = _make_turns_history(4, content_len=13_000)
        provider = _CapturingProvider([
            ModelResponse(
                content_blocks=[_FakeTextBlock("Compact summary.")],
                input_tokens=500,
                output_tokens=20,
            )
        ])
        emitter, events = _collect_emitter()

        result = ctx.pre_call_check(history, 0, emitter, provider, turn=5)

        assert result == "proceed"
        assert len(provider.calls) == 1  # summarized only once; no loop
        summarizing_events = [e for e in events if e.name == "context.summarizing"]
        assert len(summarizing_events) == 1
        warn_events = [e for e in events if e.name == "context.warn"]
        assert len(warn_events) == 2
        assert warn_events[1].payload.get("post_summarization") is True

    def test_cut_index_returns_zero_when_too_few_turns(self):
        """FR-CTX-07: cut helper returns 0 when turns <= summarization_keep_turns."""
        history = _make_turns_history(3)
        assert _find_cut_index(history, keep_turns=4) == 0


# ── FR-CTX-08 & Summarization Failure ────────────────────────────────────────


class TestStopThresholdAndSummarizationFailure:
    """FR-CTX-08, Decision 16."""

    def test_stop_threshold_stops_loop_with_exit_code_1(self, tmp_path):
        """FR-CTX-08: context_pct >= context_stop_pct emits context.limit_reached and exits 1."""
        config = _make_config(tmp_path)  # usable = 100,000, stop = 95%
        registry = ToolRegistry()
        registry.register(
            ToolEntry(
                name="read_file",
                function=lambda args, cfg: ToolResult("", "ok"),
                approval_category="auto",
                path_arg_names=[],
                json_schema={"name": "read_file", "input_schema": {"type": "object", "properties": {}}},
            )
        )
        # Turn 1 calls a tool and returns 96,000 tokens (96% >= 95% stop).
        # Turn 2 pre_call_check must stop before making the 2nd API call.
        provider = MockProvider([
            ModelResponse(
                content_blocks=[ToolUseBlock(id="t1", name="read_file", input={})],
                input_tokens=94_000,
                output_tokens=2_000,
            ),
            ModelResponse(content_blocks=[_FakeTextBlock("Should not run")], input_tokens=10, output_tokens=5),
        ])
        emitter, events = _collect_emitter()
        ctx = ContextManager(config)

        code = run_loop("go", config, emitter, provider, registry, PermissionChecker(), ctx)

        assert code == 1
        assert provider._index == 1  # 2nd API call never happened
        limit_events = [e for e in events if e.name == "context.limit_reached"]
        assert len(limit_events) == 1
        assert limit_events[0].payload["context_pct"] == pytest.approx(96.0)

    def test_post_summarization_still_above_stop_stops_cleanly(self, tmp_path):
        """FR-CTX-08: if pct_after >= context_stop_pct after summarization, emit context.limit_reached and stop."""
        # usable = 1,000; warn = 75% (750), stop = 95% (950)
        config = _make_config(
            tmp_path,
            context_window=1_500,
            max_output_tokens_reserved=500,
            summarization_keep_turns=1,
        )
        ctx = ContextManager(config)
        ctx.record(input_tokens=800, output_tokens=50, cache_read_input_tokens=0)  # 85% (< stop)

        # Retained 1 turn has > 4,000 chars (> 1,000 tokens -> > 100% >= 95% stop)
        history = _make_turns_history(3, content_len=4_200)
        provider = _CapturingProvider([
            ModelResponse(
                content_blocks=[_FakeTextBlock("Summary.")],
                input_tokens=100,
                output_tokens=10,
            )
        ])
        emitter, events = _collect_emitter()

        result = ctx.pre_call_check(history, 0, emitter, provider, turn=4)

        assert result == "stop"
        assert any(e.name == "context.limit_reached" for e in events)

    def test_summarization_failure_keeps_history_unchanged_and_proceeds_below_stop(self, tmp_path):
        """Decision 16 / architecture section 4.4: failed summarization keeps history intact and proceeds if < stop."""
        config = _make_config(tmp_path, summarization_keep_turns=2)
        ctx = ContextManager(config)
        ctx.record(input_tokens=80_000, output_tokens=0, cache_read_input_tokens=0)  # 80% (< 95%)

        history = _make_turns_history(4)
        original_snapshot = list(history)
        provider = _CapturingProvider([FatalProviderError("API exploded")])
        emitter, events = _collect_emitter()

        result = ctx.pre_call_check(history, 0, emitter, provider, turn=5)

        assert result == "proceed"
        assert history == original_snapshot
        errors = [e for e in events if e.name == "tool.error"]
        assert len(errors) == 1
        assert "unchanged" in errors[0].payload["error"].lower()


# ── Loop integration & PromptTooLong / HTTP 400 handling ──────────────────────


class TestLoopIntegrationAndPromptTooLong:
    """FR-CTX-03 (new_chars fix), Decision 17 (HTTP 400 / prompt too long)."""

    def test_loop_passes_real_new_chars_and_estimated_tokens(self, tmp_path):
        """FR-CTX-03, FR-EVENT-02: loop computes new_chars from role='user' tool_result and non-zero estimated_tokens."""
        config = _make_config(
            tmp_path,
            context_window=2_000,
            max_output_tokens_reserved=500,  # usable = 1,500
            context_warn_pct=75.0,
            context_stop_pct=95.0,
            summarization_keep_turns=1,
        )
        # Tool returns 2,000 chars (~500 tokens). After turn 1 (900 in + 100 out = 1,000 = 66.7%),
        # turn 2 estimate = (1,000 + 500) / 1,500 = 100.0% > 75% warn -> triggers pre-call summarization!
        big_text = "A" * 2_000
        registry = ToolRegistry()
        registry.register(
            ToolEntry(
                name="read_file",
                function=lambda args, cfg: ToolResult("", big_text),
                approval_category="auto",
                path_arg_names=[],
                json_schema={"name": "read_file", "input_schema": {"type": "object", "properties": {}}},
            )
        )
        # Need 2 turns before pre-call check triggers on turn 3, so keep_turns=1 has a prefix!
        # Wait: turn 1 returns small tool output, turn 2 returns big tool output -> turn 3 triggers!
        calls = 0

        def _read_varying(args, cfg):
            nonlocal calls
            calls += 1
            return ToolResult("", "tiny" if calls == 1 else big_text)

        registry = ToolRegistry()
        registry.register(
            ToolEntry(
                name="read_file",
                function=_read_varying,
                approval_category="auto",
                path_arg_names=[],
                json_schema={"name": "read_file", "input_schema": {"type": "object", "properties": {}}},
            )
        )

        provider = _CapturingProvider([
            # Turn 1 main call (below warn: 500/1500 = 33.3%)
            ModelResponse(
                content_blocks=[ToolUseBlock(id="t1", name="read_file", input={})],
                input_tokens=450,
                output_tokens=50,
            ),
            # Turn 2 main call (below warn: 1000/1500 = 66.7%), tool 2 returns 2000 chars -> est 100% > 75%!
            ModelResponse(
                content_blocks=[ToolUseBlock(id="t2", name="read_file", input={})],
                input_tokens=900,
                output_tokens=100,
            ),
            # Out-of-loop summarization call before Turn 3
            ModelResponse(
                content_blocks=[_FakeTextBlock("Short summary.")],
                input_tokens=200,
                output_tokens=20,
            ),
            # Turn 3 main call finishes
            ModelResponse(
                content_blocks=[_FakeTextBlock("All done.")],
                input_tokens=700,
                output_tokens=30,
            ),
        ])
        emitter, events = _collect_emitter()
        ctx = ContextManager(config)

        code = run_loop("read files", config, emitter, provider, registry, PermissionChecker(), ctx)

        assert code == 0
        assert any(e.name == "context.summarized" for e in events)
        req_events = [e for e in events if e.name == "loop.api_request"]
        assert all(e.payload["estimated_tokens"] > 0 for e in req_events)

    def test_prompt_too_long_in_loop_emits_limit_reached_and_exits_1(self, tmp_path, capsys):
        """Decision 17, NFR-USE-01: PromptTooLongError emits context.limit_reached, prints clear reason, exits 1."""
        config = _make_config(tmp_path)
        registry = ToolRegistry()
        provider = _CapturingProvider([
            PromptTooLongError(
                "Prompt exceeded the model's context limit (HTTP 400): prompt is too long.  "
                "The agent will stop cleanly without making further API calls."
            )
        ])
        emitter, events = _collect_emitter()
        display = DisplayListener()
        emitter.on("context.limit_reached", display.handle)
        ctx = ContextManager(config)

        code = run_loop("huge task", config, emitter, provider, registry, PermissionChecker(), ctx)

        assert code == 1
        assert len(provider.calls) == 1  # no retries, no summarization retry
        limit_events = [e for e in events if e.name == "context.limit_reached"]
        assert len(limit_events) == 1
        out = capsys.readouterr().out
        assert "context limit" in out.lower()
        assert "stop" in out.lower()

    def test_provider_http_400_fails_fast_without_retries(self, tmp_path):
        """Decision 17 / architecture section 5: HTTP 400 BadRequestError fails immediately on 1st attempt."""
        config = _make_config(tmp_path)
        prov = AnthropicProvider(config)

        resp_prompt_too_long = SimpleNamespace(
            status_code=400,
            headers={},
            request=SimpleNamespace(method="POST", url="https://api.anthropic.com/v1/messages"),
        )
        err_ptl = anthropic.BadRequestError(
            "Error code: 400 - {'error': {'message': 'prompt is too long: 210000 tokens > 200000 maximum'}}",
            response=resp_prompt_too_long,  # type: ignore[arg-type]
            body={"error": {"message": "prompt is too long: 210000 tokens > 200000 maximum"}},
        )

        with mock.patch.object(prov._client.messages, "create", side_effect=err_ptl) as m_create:
            with pytest.raises(PromptTooLongError):
                prov.complete([Message(role="user", content="hi")], [], "sys")
            assert m_create.call_count == 1

        err_other_400 = anthropic.BadRequestError(
            "Error code: 400 - {'error': {'message': 'invalid max_tokens'}}",
            response=resp_prompt_too_long,  # type: ignore[arg-type]
            body={"error": {"message": "invalid max_tokens"}},
        )
        with mock.patch.object(prov._client.messages, "create", side_effect=err_other_400) as m_create:
            with pytest.raises(FatalProviderError) as exc_info:
                prov.complete([Message(role="user", content="hi")], [], "sys")
            assert not isinstance(exc_info.value, PromptTooLongError)
            assert m_create.call_count == 1


"""Tests — Phase 4: Sub-agents, concurrency semaphore, isolation, and cancellation.

All tests run offline using mock providers (no network calls, no API key).
Every test names the requirement ID(s) it proves.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from devagent.cli import _build_registry
from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.listeners.logger import LoggerListener
from devagent.loop import run_loop
from devagent.models import Config, Event, Message, ModelResponse, ToolResult, ToolUseBlock
from devagent.permissions import PermissionChecker
from devagent.registry import ToolEntry, ToolRegistry
from devagent.subagent import SubAgentRunner, run_subagents


# ── Helpers ───────────────────────────────────────────────────────────────────


class _FakeTextBlock:
    """Minimal stand-in for an SDK TextBlock."""

    def __init__(self, text: str) -> None:
        self.type = "text"
        self.text = text


def _make_config(
    tmp_path: Path,
    *,
    max_turns: int = 10,
    max_subagent_concurrency: int = 5,
    context_window: int = 108_192,
    max_output_tokens_reserved: int = 8_192,
) -> Config:
    return Config(
        model="claude-sonnet-4-5",
        max_turns=max_turns,
        context_window=context_window,
        max_output_tokens_reserved=max_output_tokens_reserved,
        context_warn_pct=75.0,
        context_stop_pct=95.0,
        tool_output_cap_chars=20_000,
        shell_output_cap_bytes=51_200,
        shell_timeout_seconds=60,
        summarization_keep_turns=4,
        max_subagent_concurrency=max_subagent_concurrency,
        skip_approval=True,
        approval_required=("write_file", "run_shell_command"),
        log_file="devagent.log",
        shell_blocklist=(),
        working_dir=tmp_path,
        api_key="test-key",
    )


class _RoutedProvider:
    """Thread-safe mock provider that routes responses by task/messages and records calls."""

    def __init__(self, handler) -> None:
        self._handler = handler
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        messages: list[Message],
        tool_schemas: list[dict[str, Any]],
        system_prompt: str,
    ) -> ModelResponse:
        with self._lock:
            self.calls.append(
                {
                    "messages": list(messages),
                    "tool_schemas": list(tool_schemas),
                    "system_prompt": system_prompt,
                }
            )
        return self._handler(messages, tool_schemas, system_prompt)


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
        "tool.denied",
        "subagent.started",
        "subagent.finished",
        "subagent.failed",
        "loop.finished",
        "loop.turn_limit_reached",
        "loop.interrupted",
    ]:
        emitter.on(name, lambda e: events.append(e))
    return emitter, events


# ── FR-TOOL-01: Full 6-tool registration ──────────────────────────────────────


class TestToolRegistryPhase4:
    """FR-TOOL-01, FR-TOOL-10, FR-PERM-01."""

    def test_cli_registry_contains_exact_six_tools(self, tmp_path):
        """FR-TOOL-01: all 6 tools including create_sub_agent are registered; create_sub_agent is auto."""
        config = _make_config(tmp_path)
        registry = _build_registry(config)
        names = {s["name"] for s in registry.get_schemas()}
        assert names == {
            "read_file",
            "write_file",
            "list_directory",
            "search_files",
            "run_shell_command",
            "create_sub_agent",
        }
        entry = registry.get("create_sub_agent")
        assert entry is not None
        assert entry.approval_category == "auto"
        assert entry.path_arg_names == []


# ── FR-SUB-01, FR-SUB-05, FR-TOOL-10: Single sub-agent & parent history ───────


class TestSingleSubAgentAndHistoryIsolation:
    """FR-SUB-01, FR-SUB-05, FR-TOOL-10."""

    def test_single_subagent_reads_file_and_returns_final_answer_only(self, tmp_path):
        """FR-SUB-01, FR-SUB-05, FR-TOOL-10: sub-agent has empty history, reads file, parent gets final answer only."""
        (tmp_path / "secret_note.txt").write_text("alpha-42", encoding="utf-8")
        config = _make_config(tmp_path)
        registry = _build_registry(config)

        parent_saw_subagent_intermediate: list[Any] = []
        subagent_first_call_msgs: list[list[Message]] = []

        def handler(messages: list[Message], tool_schemas: list[dict], system_prompt: str) -> ModelResponse:
            names = {s["name"] for s in tool_schemas}
            if "create_sub_agent" in names:
                # Parent loop
                if len(messages) == 1:
                    return ModelResponse(
                        content_blocks=[
                            ToolUseBlock(
                                id="parent_sub_1",
                                name="create_sub_agent",
                                input={"task": f"Read {tmp_path / 'secret_note.txt'} and report its value"},
                            )
                        ],
                        input_tokens=100,
                        output_tokens=20,
                    )
                parent_saw_subagent_intermediate.extend(messages)
                tool_res_text = messages[-1].content[0]["content"]  # type: ignore[index]
                return ModelResponse(
                    content_blocks=[_FakeTextBlock(f"Parent received: {tool_res_text}")],
                    input_tokens=150,
                    output_tokens=25,
                )
            else:
                # Sub-agent loop
                if len(messages) == 1:
                    subagent_first_call_msgs.append(list(messages))
                    return ModelResponse(
                        content_blocks=[
                            ToolUseBlock(
                                id="sub_read_1",
                                name="read_file",
                                input={"path": str(tmp_path / "secret_note.txt")},
                            )
                        ],
                        input_tokens=60,
                        output_tokens=15,
                    )
                file_text = messages[-1].content[0]["content"]  # type: ignore[index]
                return ModelResponse(
                    content_blocks=[_FakeTextBlock(f"Final answer: {file_text}")],
                    input_tokens=80,
                    output_tokens=18,
                )

        provider = _RoutedProvider(handler)
        emitter, events = _collect_emitter()
        ctx = ContextManager(config)

        code = run_loop("Inspect secret_note.txt using a sub-agent", config, emitter, provider, registry, PermissionChecker(), ctx)

        assert code == 0
        # Sub-agent's first API call had ONLY its own task description (FR-SUB-01)
        assert len(subagent_first_call_msgs) == 1
        assert len(subagent_first_call_msgs[0]) == 1
        assert "secret_note.txt" in str(subagent_first_call_msgs[0][0].content)
        assert "Inspect secret_note.txt using a sub-agent" not in str(subagent_first_call_msgs[0][0].content)

        # Parent history contains ONLY final answer for create_sub_agent (FR-SUB-05)
        user_tool_res_msg = parent_saw_subagent_intermediate[-1]
        assert len(user_tool_res_msg.content) == 1
        assert user_tool_res_msg.content[0]["content"] == "Final answer: alpha-42"
        assert "sub_read_1" not in json.dumps(user_tool_res_msg.content)

        finished = [e for e in events if e.name == "loop.finished"][-1]
        assert "Final answer: alpha-42" in finished.payload["final_message"]


# ── FR-SUB-03, FR-LOOP-06: Concurrency, ordering, and semaphore limit ─────────


class TestConcurrencyAndOrdering:
    """FR-SUB-03, FR-LOOP-06."""

    def test_parallel_subagents_overlap_and_preserve_tool_result_order(self, tmp_path):
        """FR-SUB-03, FR-LOOP-06: mixed regular + parallel sub-agents preserve exact 1:1 result order."""
        (tmp_path / "local.txt").write_text("local-content", encoding="utf-8")
        config = _make_config(tmp_path, max_subagent_concurrency=3)
        registry = _build_registry(config)

        barrier = threading.Barrier(2, timeout=5.0)
        parent_final_messages: list[Message] = []

        def handler(messages: list[Message], tool_schemas: list[dict], system_prompt: str) -> ModelResponse:
            names = {s["name"] for s in tool_schemas}
            if "create_sub_agent" in names:
                if len(messages) == 1:
                    return ModelResponse(
                        content_blocks=[
                            ToolUseBlock(id="id_sub_a", name="create_sub_agent", input={"task": "task-A"}),
                            ToolUseBlock(id="id_read", name="read_file", input={"path": str(tmp_path / "local.txt")}),
                            ToolUseBlock(id="id_sub_b", name="create_sub_agent", input={"task": "task-B"}),
                        ],
                        input_tokens=50,
                        output_tokens=20,
                    )
                parent_final_messages.extend(messages)
                return ModelResponse(
                    content_blocks=[_FakeTextBlock("All done.")],
                    input_tokens=70,
                    output_tokens=10,
                )
            else:
                # Both sub-agents MUST reach this barrier concurrently; fails with BrokenBarrierError if sequential!
                barrier.wait()
                task_str = str(messages[0].content)
                return ModelResponse(
                    content_blocks=[_FakeTextBlock(f"Result for {task_str}")],
                    input_tokens=30,
                    output_tokens=5,
                )

        provider = _RoutedProvider(handler)
        emitter, _events = _collect_emitter()
        ctx = ContextManager(config)

        code = run_loop("Run mixed tools", config, emitter, provider, registry, PermissionChecker(), ctx)

        assert code == 0
        tool_result_blocks = parent_final_messages[-1].content
        assert isinstance(tool_result_blocks, list)
        assert [b["tool_use_id"] for b in tool_result_blocks] == ["id_sub_a", "id_read", "id_sub_b"]
        assert tool_result_blocks[0]["content"] == "Result for task-A"
        assert tool_result_blocks[1]["content"] == "local-content"
        assert tool_result_blocks[2]["content"] == "Result for task-B"

    def test_semaphore_enforces_max_subagent_concurrency_deterministically(self, tmp_path):
        """FR-SUB-03: with max_subagent_concurrency=2 and 4 tasks, at most 2 run simultaneously."""
        config = _make_config(tmp_path, max_subagent_concurrency=2)
        state_lock = threading.Lock()
        active = 0
        max_active = 0
        wave1_barrier = threading.Barrier(2, timeout=5.0)
        wave2_barrier = threading.Barrier(2, timeout=5.0)
        wave1_count = 0

        def handler(messages: list[Message], tool_schemas: list[dict], system_prompt: str) -> ModelResponse:
            nonlocal active, max_active, wave1_count
            with state_lock:
                active += 1
                max_active = max(max_active, active)
                my_wave = 1 if wave1_count < 2 else 2
                if my_wave == 1:
                    wave1_count += 1
            try:
                # Deterministically prove 2 run at once in wave 1, then 2 in wave 2,
                # while max_active never exceeds 2.
                if my_wave == 1:
                    wave1_barrier.wait()
                else:
                    wave2_barrier.wait()
                return ModelResponse(
                    content_blocks=[_FakeTextBlock(f"Done: {messages[0].content}")],
                    input_tokens=10,
                    output_tokens=5,
                )
            finally:
                with state_lock:
                    active -= 1

        provider = _RoutedProvider(handler)
        emitter, _events = _collect_emitter()

        tasks = ["t1", "t2", "t3", "t4"]
        results = run_subagents(tasks, config, provider, emitter)

        assert len(results) == 4
        assert max_active == 2
        assert [r.final_answer for r in results] == [f"Done: {t}" for t in tasks]


# ── FR-SUB-02, FR-SUB-04, FR-SUB-07, FR-SUB-08: Isolation & Security ──────────


class TestSubAgentIsolationAndGuards:
    """FR-SUB-02, FR-SUB-04, FR-SUB-07, FR-SUB-08."""

    def test_subagent_only_receives_readonly_tools_and_cannot_write_or_shell(self, tmp_path):
        """FR-SUB-02: sub-agent schema has only read/list/search; write_file & run_shell_command fail."""
        config = _make_config(tmp_path)
        observed_schemas: list[set[str]] = []
        target_file = tmp_path / "forbidden.txt"

        def handler(messages: list[Message], tool_schemas: list[dict], system_prompt: str) -> ModelResponse:
            observed_schemas.append({s["name"] for s in tool_schemas})
            if len(messages) == 1:
                return ModelResponse(
                    content_blocks=[
                        ToolUseBlock(id="w1", name="write_file", input={"path": str(target_file), "content": "hack"}),
                        ToolUseBlock(id="s1", name="run_shell_command", input={"command": "echo hi"}),
                    ],
                    input_tokens=20,
                    output_tokens=10,
                )
            tool_results = messages[-1].content
            return ModelResponse(
                content_blocks=[_FakeTextBlock(json.dumps(tool_results))],
                input_tokens=30,
                output_tokens=10,
            )

        provider = _RoutedProvider(handler)
        emitter, _ = _collect_emitter()
        results = run_subagents(["try forbidden tools"], config, provider, emitter)

        assert observed_schemas == [{"read_file", "list_directory", "search_files"}] * 2
        assert not target_file.exists()
        assert results[0].error is None
        parsed = json.loads(results[0].final_answer)
        assert parsed[0]["is_error"] is True
        assert "unknown tool: write_file" in parsed[0]["content"]
        assert parsed[1]["is_error"] is True
        assert "unknown tool: run_shell_command" in parsed[1]["content"]

    def test_recursion_guard_blocks_create_sub_agent_inside_subagent(self, tmp_path):
        """FR-SUB-04: Step 3 recursion guard blocks create_sub_agent when is_subagent=True."""
        # 1. Direct PermissionChecker check (FR-SUB-04)
        sub_config = Config(
            model="claude-sonnet-4-5",
            max_turns=10,
            context_window=200_000,
            max_output_tokens_reserved=8_192,
            context_warn_pct=75.0,
            context_stop_pct=95.0,
            tool_output_cap_chars=20_000,
            shell_output_cap_bytes=51_200,
            shell_timeout_seconds=60,
            summarization_keep_turns=4,
            max_subagent_concurrency=5,
            skip_approval=True,
            approval_required=(),
            log_file="devagent.log",
            shell_blocklist=(),
            working_dir=tmp_path,
            api_key="test-key",
            is_subagent=True,
        )
        checker = PermissionChecker()
        entry = ToolEntry(
            name="create_sub_agent",
            function=lambda a, c: ToolResult("", "should not run"),
            approval_category="auto",
            path_arg_names=[],
            json_schema={},
        )
        approved, denial = checker.check("create_sub_agent", {"task": "nested"}, sub_config, entry)
        assert not approved
        assert denial is not None
        assert "recursion" in denial.content.lower() or "sub-agent" in denial.content.lower()

        # 2. Inside a real sub-agent loop run, calling create_sub_agent returns error without spawning
        call_count = 0

        def handler(messages: list[Message], tool_schemas: list[dict], system_prompt: str) -> ModelResponse:
            nonlocal call_count
            call_count += 1
            if len(messages) == 1:
                return ModelResponse(
                    content_blocks=[
                        ToolUseBlock(id="rec1", name="create_sub_agent", input={"task": "spawn nested"})
                    ],
                    input_tokens=15,
                    output_tokens=5,
                )
            tool_res = messages[-1].content[0]  # type: ignore[index]
            return ModelResponse(
                content_blocks=[_FakeTextBlock(f"Blocked: {tool_res['is_error']}: {tool_res['content']}")],
                input_tokens=20,
                output_tokens=5,
            )

        provider = _RoutedProvider(handler)
        emitter, _ = _collect_emitter()
        results = run_subagents(["attempt recursion"], _make_config(tmp_path), provider, emitter)

        assert call_count == 2  # no nested sub-agent ever called provider
        assert results[0].final_answer.startswith("Blocked: True:")

    def test_subagent_enforces_working_dir_boundary(self, tmp_path):
        """FR-SUB-07: sub-agent read_file outside working_dir is rejected by boundary check."""
        config = _make_config(tmp_path)
        outside = str(tmp_path.parent / "outside_secret.txt")

        def handler(messages: list[Message], tool_schemas: list[dict], system_prompt: str) -> ModelResponse:
            if len(messages) == 1:
                return ModelResponse(
                    content_blocks=[
                        ToolUseBlock(id="r1", name="read_file", input={"path": outside})
                    ],
                    input_tokens=10,
                    output_tokens=5,
                )
            res = messages[-1].content[0]  # type: ignore[index]
            return ModelResponse(
                content_blocks=[_FakeTextBlock(f"error={res['is_error']} msg={res['content']}")],
                input_tokens=15,
                output_tokens=5,
            )

        provider = _RoutedProvider(handler)
        emitter, _ = _collect_emitter()
        results = run_subagents(["escape working dir"], config, provider, emitter)

        assert "error=True" in results[0].final_answer
        assert "outside the working directory" in results[0].final_answer


# ── FR-SUB-06, FR-SUB-09, FR-LOOP-09: Failures, tokens, cancellation, locks ───


class TestFailuresTokensCancellationAndLocks:
    """FR-SUB-06, FR-SUB-09, FR-LOOP-09, FR-EVENT-01."""

    def test_one_subagent_hits_turn_limit_while_sibling_succeeds(self, tmp_path):
        """FR-SUB-06: failing sub-agent returns structured JSON error while sibling succeeds."""
        config = _make_config(tmp_path, max_turns=2)
        registry = _build_registry(config)
        parent_tool_results: list[Any] = []

        def handler(messages: list[Message], tool_schemas: list[dict], system_prompt: str) -> ModelResponse:
            names = {s["name"] for s in tool_schemas}
            if "create_sub_agent" in names:
                if len(messages) == 1:
                    return ModelResponse(
                        content_blocks=[
                            ToolUseBlock(id="fail_id", name="create_sub_agent", input={"task": "fail-task"}),
                            ToolUseBlock(id="ok_id", name="create_sub_agent", input={"task": "ok-task"}),
                        ],
                        input_tokens=50,
                        output_tokens=10,
                    )
                parent_tool_results.extend(messages[-1].content)  # type: ignore[arg-type]
                return ModelResponse(
                    content_blocks=[_FakeTextBlock("Parent recovered.")],
                    input_tokens=80,
                    output_tokens=10,
                )
            task_str = str(messages[0].content)
            if "fail-task" in task_str:
                # Keep calling list_directory until max_turns=2 triggers turn_limit_reached
                return ModelResponse(
                    content_blocks=[
                        ToolUseBlock(id=f"ld_{len(messages)}", name="list_directory", input={"path": str(tmp_path)})
                    ],
                    input_tokens=20,
                    output_tokens=5,
                )
            return ModelResponse(
                content_blocks=[_FakeTextBlock("Sibling succeeded")],
                input_tokens=25,
                output_tokens=8,
            )

        provider = _RoutedProvider(handler)
        emitter, events = _collect_emitter()
        ctx = ContextManager(config)

        code = run_loop("mixed batch", config, emitter, provider, registry, PermissionChecker(), ctx)

        assert code == 0
        assert len(parent_tool_results) == 2
        fail_res, ok_res = parent_tool_results
        assert fail_res["tool_use_id"] == "fail_id"
        assert fail_res["is_error"] is True
        err_payload = json.loads(fail_res["content"])
        assert err_payload["error"] == "sub-agent exceeded turn limit"
        assert err_payload["turns_completed"] == 2

        assert ok_res["tool_use_id"] == "ok_id"
        assert ok_res["is_error"] is False
        assert ok_res["content"] == "Sibling succeeded"

        assert any(e.name == "subagent.failed" for e in events)
        assert any(e.name == "subagent.finished" for e in events)

    def test_subagent_tokens_added_to_session_totals_not_parent_context_pct(self, tmp_path):
        """FR-SUB-09: sub-agent tokens add to UsageTotals; parent context_pct stays unchanged."""
        config = _make_config(tmp_path)  # usable = 100,000
        registry = _build_registry(config)
        pct_after_parent_turn_1: list[float] = []
        pct_right_before_parent_turn_2: list[float] = []

        class _CheckingContextManager(ContextManager):
            def pre_call_check(self, history, new_tool_result_chars, emitter, provider, turn=None):
                if turn == 2:
                    pct_right_before_parent_turn_2.append(self.context_pct())
                return super().pre_call_check(history, new_tool_result_chars, emitter, provider, turn=turn)

        def handler(messages: list[Message], tool_schemas: list[dict], system_prompt: str) -> ModelResponse:
            names = {s["name"] for s in tool_schemas}
            if "create_sub_agent" in names:
                if len(messages) == 1:
                    return ModelResponse(
                        content_blocks=[
                            ToolUseBlock(id="s1", name="create_sub_agent", input={"task": "worker-1"}),
                            ToolUseBlock(id="s2", name="create_sub_agent", input={"task": "worker-2"}),
                        ],
                        input_tokens=1_000,
                        output_tokens=200,
                    )
                return ModelResponse(
                    content_blocks=[_FakeTextBlock("Done.")],
                    input_tokens=1_500,
                    output_tokens=100,
                )
            # Each sub-agent uses 4,000 input + 500 output
            return ModelResponse(
                content_blocks=[_FakeTextBlock("Sub done")],
                input_tokens=4_000,
                output_tokens=500,
            )

        provider = _RoutedProvider(handler)
        emitter, events = _collect_emitter()
        emitter.on(
            "loop.api_response",
            lambda e: pct_after_parent_turn_1.append(e.payload["context_pct"]) if e.turn == 1 else None,
        )
        ctx = _CheckingContextManager(config)

        code = run_loop("aggregate tokens", config, emitter, provider, registry, PermissionChecker(), ctx)

        assert code == 0
        # Parent turn 1: 1,200 / 100,000 = 1.2%. Before turn 2 (after batch aggregation), still 1.2%!
        assert pct_after_parent_turn_1 == [pytest.approx(1.2)]
        assert pct_right_before_parent_turn_2 == [pytest.approx(1.2)]

        # Final session totals = parent (1,000 + 1,500 = 2,500 in; 200 + 100 = 300 out)
        #                      + 2 sub-agents (2 * 4,000 = 8,000 in; 2 * 500 = 1,000 out)
        assert ctx.session_input_tokens == 10_500
        assert ctx.session_output_tokens == 1_300

    def test_cancellation_event_set_before_start_returns_cancelled_result(self, tmp_path):
        """FR-LOOP-09: pre-set cancel_event skips execution and returns cancellation SubAgentResult."""
        config = _make_config(tmp_path)
        cancel_event = threading.Event()
        cancel_event.set()

        provider = _RoutedProvider(lambda *_: pytest.fail("provider must not be called when cancelled"))
        emitter, events = _collect_emitter()

        results = run_subagents(["t1", "t2"], config, provider, emitter, cancel_event=cancel_event)

        assert len(results) == 2
        assert all(r.error is not None and "cancel" in r.error.lower() for r in results)
        assert len(provider.calls) == 0
        assert len([e for e in events if e.name == "subagent.failed"]) == 2

    def test_concurrent_event_delivery_does_not_interleave_log_lines(self, tmp_path):
        """Decision 20, FR-EVENT-01, FR-LOG-01: concurrent worker emits write valid non-interleaved JSON lines."""
        config = _make_config(tmp_path)
        logger = LoggerListener(config)
        emitter = EventEmitter()
        emitter.on("subagent.started", logger.handle)
        emitter.on("subagent.finished", logger.handle)

        seen_order: list[str] = []
        emitter.on("subagent.started", lambda e: seen_order.append(e.payload["agent_id"]))

        def emit_many(worker_idx: int) -> None:
            for j in range(25):
                emitter.emit(
                    Event(
                        name="subagent.started" if j % 2 == 0 else "subagent.finished",
                        turn=None,
                        timestamp="2026-11-30T00:00:00+00:00",
                        payload={"agent_id": f"w-{worker_idx}", "seq": j},
                    )
                )

        threads = [threading.Thread(target=emit_many, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        logger.close()

        lines = (tmp_path / config.log_file).read_text(encoding="utf-8").splitlines()
        assert len(lines) == 6 * 25
        for line in lines:
            parsed = json.loads(line)  # every line must parse cleanly with no interleaving
            assert "agent_id" in parsed["payload"]


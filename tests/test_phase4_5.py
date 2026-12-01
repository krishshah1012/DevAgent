"""Tests — Task 4.5 Interactive Session, Shared History & History Repair.

Covers: FR-SESS-01, FR-SESS-04, FR-SESS-05, FR-SESS-08, FR-LOOP-01..04,
FR-LOOP-08, FR-CTX-08, FR-CLI-01, FR-CLI-06, NFR-TEST-04.
All tests run offline with MockProvider and injected I/O.
"""

from __future__ import annotations

import builtins
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from devagent import cli
from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.loop import run_loop
from devagent.models import (
    Config,
    Event,
    Message,
    ModelResponse,
    ToolResult,
    ToolUseBlock,
)
from devagent.permissions import PermissionChecker
from devagent.provider import FatalProviderError, InvalidApiKeyError, MockProvider
from devagent.registry import ToolEntry, ToolRegistry
from devagent.session import Session
from devagent.tools.read_file import READ_FILE_SCHEMA, read_file


class _FakeTextBlock:
    def __init__(self, text: str) -> None:
        self.type = "text"
        self.text = text


def _text_resp(
    text: str = "Done.", input_tok: int = 100, output_tok: int = 20
) -> ModelResponse:
    return ModelResponse(
        content_blocks=[_FakeTextBlock(text)],
        input_tokens=input_tok,
        output_tokens=output_tok,
    )


def _make_config(
    tmp_path: Path,
    *,
    max_turns: int = 10,
    context_window: int = 200_000,
    context_warn_pct: float = 75.0,
    context_stop_pct: float = 95.0,
    summarization_keep_turns: int = 2,
) -> Config:
    return Config(
        model="claude-test",
        max_turns=max_turns,
        context_window=context_window,
        max_output_tokens_reserved=0,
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
        working_dir=Path(os.path.realpath(str(tmp_path))),
        api_key="test-key",
    )


def _make_registry(read_fn: Any = read_file) -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(
        ToolEntry(
            name="read_file",
            function=read_fn,
            approval_category="auto",
            path_arg_names=["path"],
            json_schema=READ_FILE_SCHEMA,
        )
    )
    return reg


class _RecordingProvider(MockProvider):
    """MockProvider that records exact message lists sent to complete()."""

    def __init__(self, responses: list[ModelResponse | Exception]) -> None:
        super().__init__(responses)
        self.recorded_messages: list[list[Message]] = []

    def complete(
        self,
        messages: list[Message],
        tool_schemas: list[dict[str, Any]],
        system_prompt: str,
    ) -> ModelResponse:
        # Snapshot copies so later mutations to caller's history are observable separately
        self.recorded_messages.append(
            [Message(role=m.role, content=m.content) for m in messages]
        )
        return super().complete(messages, tool_schemas, system_prompt)


# ── Shared history & turn reset ───────────────────────────────────────────────


def test_multi_prompt_shared_history_and_turn_reset(tmp_path: Path) -> None:
    target = tmp_path / "secret.txt"
    target.write_text("ALPHA_42", encoding="utf-8")

    config = _make_config(tmp_path)
    emitter = EventEmitter()
    turn_starts: list[int | None] = []
    assistant_texts: list[str] = []
    emitter.on("loop.turn_started", lambda e: turn_starts.append(e.turn))
    emitter.on("loop.assistant_text", lambda e: assistant_texts.append(e.payload["text"]))

    provider = _RecordingProvider(
        [
            # Prompt 1 turn 1: text alongside tool_use + read_file
            ModelResponse(
                content_blocks=[
                    _FakeTextBlock("Let me read secret.txt."),
                    ToolUseBlock(id="t1", name="read_file", input={"path": str(target)}),
                ],
                input_tokens=50,
                output_tokens=15,
            ),
            # Prompt 1 turn 2: final answer
            _text_resp("It says ALPHA_42.", input_tok=80, output_tok=10),
            # Prompt 2 turn 1: uses memory without any tool call
            _text_resp("The code was ALPHA_42.", input_tok=110, output_tok=12),
        ]
    )

    outputs: list[str] = []
    session = Session(
        config=config,
        provider=provider,
        emitter=emitter,
        registry=_make_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=["read secret.txt", "what did it say?", "/exit"],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    assert session.state.prompts_completed == 2
    assert assistant_texts == ["Let me read secret.txt."]
    # Prompt 1 ran turns 1, 2; Prompt 2 reset turn counter back to 1
    assert turn_starts == [1, 2, 1]
    # 3rd API call saw full prior prompt + tool call + tool result + answer + new prompt
    third_call = provider.recorded_messages[2]
    assert third_call[0].role == "user" and third_call[0].content == "read secret.txt"
    assert third_call[-1].role == "user" and third_call[-1].content == "what did it say?"
    assert len(third_call) == 5


# ── Strict MockProvider validation ────────────────────────────────────────────


def test_strict_mock_provider_rejects_broken_tool_pairs() -> None:
    p1 = MockProvider([_text_resp("ok")])
    broken_unclosed = [
        Message(role="user", content="hi"),
        Message(
            role="assistant",
            content=[{"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {}}],
        ),
    ]
    with pytest.raises(FatalProviderError, match="no following tool_result"):
        p1.complete(broken_unclosed, [], "sys")

    p2 = MockProvider([_text_resp("ok")])
    broken_orphan = [
        Message(role="user", content="hi"),
        Message(
            role="user",
            content=[{"type": "tool_result", "tool_use_id": "tu_missing", "content": "x", "is_error": False}],
        ),
    ]
    with pytest.raises(FatalProviderError, match="orphaned tool_result"):
        p2.complete(broken_orphan, [], "sys")


# ── History repair on max_turns & interrupt ───────────────────────────────────


def test_max_turns_repairs_history_without_executing_tools_and_accepts_next_prompt(
    tmp_path: Path,
) -> None:
    executed: list[str] = []

    def spy_read(args: dict[str, Any], _cfg: Config) -> ToolResult:
        executed.append(str(args.get("path", "")))
        return ToolResult(tool_use_id="", content="data", is_error=False)

    config = _make_config(tmp_path, max_turns=1)
    emitter = EventEmitter()
    provider = _RecordingProvider(
        [
            # Prompt 1 turn 1 (at max_turns=1): returns two tool calls -> must NOT execute
            ModelResponse(
                content_blocks=[
                    ToolUseBlock(id="tu_a", name="read_file", input={"path": "a.txt"}),
                    ToolUseBlock(id="tu_b", name="read_file", input={"path": "b.txt"}),
                ],
                input_tokens=40,
                output_tokens=20,
            ),
            # Prompt 2 turn 1: strict MockProvider accepts repaired history
            _text_resp("Continuing cleanly."),
        ]
    )

    outputs: list[str] = []
    session = Session(
        config=config,
        provider=provider,
        emitter=emitter,
        registry=_make_registry(read_fn=spy_read),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=["do two reads", "next prompt", "/exit"],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    assert executed == []  # neither tool executed when max_turns stopped
    assert any("Turn limit reached" in line for line in outputs)

    # Check repaired history passed to prompt 2
    p2_msgs = provider.recorded_messages[1]
    repaired_msg = p2_msgs[2]
    assert repaired_msg.role == "user"
    assert isinstance(repaired_msg.content, list)
    assert [b["tool_use_id"] for b in repaired_msg.content] == ["tu_a", "tu_b"]
    assert all(b["is_error"] is True for b in repaired_msg.content)
    assert all(b["content"] == "stopped: turn limit reached" for b in repaired_msg.content)


def test_interrupt_mid_prompt_repairs_history_and_allows_next_prompt(
    tmp_path: Path,
) -> None:
    cancel = threading.Event()
    calls: list[str] = []

    def interrupting_read(args: dict[str, Any], _cfg: Config) -> ToolResult:
        path = str(args.get("path", ""))
        calls.append(path)
        cancel.set()  # interrupt arrives right after first tool runs
        return ToolResult(tool_use_id="", content=f"contents of {path}", is_error=False)

    first = str(tmp_path / "first.txt")
    second = str(tmp_path / "second.txt")
    config = _make_config(tmp_path, max_turns=5)
    emitter = EventEmitter()
    provider = _RecordingProvider(
        [
            ModelResponse(
                content_blocks=[
                    ToolUseBlock(id="tu_1", name="read_file", input={"path": first}),
                    ToolUseBlock(id="tu_2", name="read_file", input={"path": second}),
                ],
                input_tokens=50,
                output_tokens=20,
            ),
            _text_resp("Resumed after interrupt."),
        ]
    )
    history: list[Message] = []
    ctx = ContextManager(config)
    reg = _make_registry(read_fn=interrupting_read)
    perms = PermissionChecker()

    exit1 = run_loop(
        task="read two files",
        config=config,
        emitter=emitter,
        provider=provider,
        registry=reg,
        permission_checker=perms,
        context_manager=ctx,
        cancel_event=cancel,
        history=history,
    )
    assert exit1 == 130
    assert calls == [first]  # second.txt never ran

    # History has valid 1:1 pairing: real result for tu_1, synthetic interrupted for tu_2
    assert isinstance(history[-1].content, list)
    assert history[-1].content[0]["tool_use_id"] == "tu_1"
    assert history[-1].content[0]["is_error"] is False
    assert history[-1].content[1]["tool_use_id"] == "tu_2"
    assert history[-1].content[1]["is_error"] is True
    assert history[-1].content[1]["content"] == "interrupted"

    cancel.clear()
    exit2 = run_loop(
        task="continue now",
        config=config,
        emitter=emitter,
        provider=provider,
        registry=reg,
        permission_checker=perms,
        context_manager=ctx,
        cancel_event=cancel,
        history=history,
    )
    assert exit2 == 0


# ── Context limit, /compact, /clear, /context, /exit, EOF ─────────────────────


def test_context_stop_stays_in_session_and_suggests_compact_or_clear(
    tmp_path: Path,
) -> None:
    # 100-token window -> 96 tokens puts context at 96% (>= 95% stop threshold)
    config = _make_config(
        tmp_path,
        context_window=100,
        context_warn_pct=75,
        context_stop_pct=95,
    )
    emitter = EventEmitter()
    provider = _RecordingProvider(
        [
            # Turn 1 finishes at 96% context usage
            _text_resp("Heavy reply.", input_tok=90, output_tok=6),
            # Turn 1 of prompt 2 will be blocked by pre_call_check before calling provider!
            # After /clear, prompt 3 runs cleanly:
            _text_resp("Fresh start.", input_tok=10, output_tok=5),
        ]
    )
    outputs: list[str] = []
    session = Session(
        config=config,
        provider=provider,
        emitter=emitter,
        registry=_make_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=["fill context", "blocked prompt", "/clear", "after clear", "/exit"],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    assert any("/compact" in line and "/clear" in line for line in outputs)
    assert len(provider.recorded_messages) == 2  # blocked prompt made 0 API calls


def test_compact_too_few_turns_and_successful_compaction(tmp_path: Path) -> None:
    config = _make_config(tmp_path, summarization_keep_turns=1)
    emitter = EventEmitter()
    # Provider only gets 1 response for actual compaction (too_few_turns must make 0 calls)
    provider = _RecordingProvider(
        [
            _text_resp("Reply 1", input_tok=100, output_tok=10),
            _text_resp("Reply 2", input_tok=200, output_tok=10),
            _text_resp("Summary of turn 1.", input_tok=40, output_tok=15),
        ]
    )
    outputs: list[str] = []
    ctx = ContextManager(config)
    session = Session(
        config=config,
        provider=provider,
        emitter=emitter,
        registry=_make_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ctx,
        input_lines=["/compact", "prompt 1", "prompt 2", "/compact", "/exit"],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    assert "too few turns" in outputs[0].lower()
    assert any("Compacted context:" in line for line in outputs)
    # 2 normal replies + 1 summarization call = 3 total calls (first /compact made 0)
    assert len(provider.recorded_messages) == 3
    # Summary replaced prefix, keeping prompt 2 + reply 2
    assert "[Conversation summary so far]" in str(session.state.history[0].content)
    assert session.state.history[-1].content == [{"type": "text", "text": "Reply 2"}]


def test_clear_resets_history_and_pct_keeps_totals_and_prompt_count(
    tmp_path: Path,
) -> None:
    config = _make_config(tmp_path, context_window=10_000)
    emitter = EventEmitter()
    provider = _RecordingProvider(
        [
            _text_resp("First.", input_tok=1000, output_tok=200),
            _text_resp("Second.", input_tok=50, output_tok=10),
        ]
    )
    ctx = ContextManager(config)
    outputs: list[str] = []
    session = Session(
        config=config,
        provider=provider,
        emitter=emitter,
        registry=_make_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ctx,
        input_lines=["first", "/clear", "/context", "second", "/exit"],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    assert session.state.prompts_completed == 2
    assert ctx.session_input_tokens == 1050
    assert ctx.session_output_tokens == 210
    # After /clear, /context reported 0.0% and kept 1,000 in / 200 out
    ctx_line = next(line for line in outputs if line.startswith("Context:"))
    assert "0.0%" in ctx_line
    assert "1,000 in / 200 out" in ctx_line
    # Second prompt started with empty history (saw only "second")
    assert len(provider.recorded_messages[1]) == 1
    assert provider.recorded_messages[1][0].content == "second"


def test_eof_exits_zero_and_unknown_slash_ignored(tmp_path: Path) -> None:
    config = _make_config(tmp_path)
    emitter = EventEmitter()
    seen_events: list[str] = []
    emitter.on("session.started", lambda e: seen_events.append(e.name))
    emitter.on("session.finished", lambda e: seen_events.append(e.name))

    provider = _RecordingProvider([])
    outputs: list[str] = []
    # Empty input_lines hits EOF immediately
    session = Session(
        config=config,
        provider=provider,
        emitter=emitter,
        registry=_make_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=["   ", "/unknown"],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    assert seen_events == ["session.started", "session.finished"]
    assert provider.recorded_messages == []
    assert any("Unknown command: /unknown" in line for line in outputs)


# ── CLI integration: 401 exit 1, positional task, no-task REPL ────────────────


def test_cli_initial_task_and_401_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        'model = "claude-test"\nlog_file = "devagent.log"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.chdir(tmp_path)

    # Case 1: initial positional task runs, then interactive /exit returns 0
    mock_ok = _RecordingProvider([_text_resp("Initial done.")])
    monkeypatch.setattr(cli, "AnthropicProvider", lambda _cfg: mock_ok)
    monkeypatch.setattr(builtins, "input", lambda _prompt="": "/exit")

    with pytest.raises(SystemExit) as exc1:
        cli.main(["initial task", "--yes", "--config", str(cfg_path)])
    assert exc1.value.code == 0
    assert mock_ok.recorded_messages[0][0].content == "initial task"

    # Case 2: no positional task + 401 InvalidApiKeyError exits 1
    mock_fail = _RecordingProvider([InvalidApiKeyError("Authentication failed (401)")])
    monkeypatch.setattr(cli, "AnthropicProvider", lambda _cfg: mock_fail)
    lines = iter(["try something"])
    monkeypatch.setattr(builtins, "input", lambda _prompt="": next(lines))

    with pytest.raises(SystemExit) as exc2:
        cli.main(["--yes", "--config", str(cfg_path)])
    assert exc2.value.code == 1

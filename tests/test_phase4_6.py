"""Tests — Task 4.6 Settings Slash Commands, Two-Stage Ctrl+C & API Error Recovery.

Every test documents the requirement ID(s) it verifies and runs offline using
MockProvider, injected I/O, injected clock, and helper threads/Timers for SIGINT.
"""

from __future__ import annotations

import builtins
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from devagent import cli
from devagent.config import load_config, validate_max_turns, validate_model
from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.listeners.display import DisplayListener
from devagent.models import (
    Config,
    Message,
    ModelResponse,
    ToolResult,
    ToolUseBlock,
)
from devagent.permissions import PermissionChecker
from devagent.provider import (
    AnthropicProvider,
    FatalProviderError,
    InvalidApiKeyError,
    MockProvider,
)
from devagent.registry import ToolEntry, ToolRegistry
from devagent.session import Session
from devagent.tools.create_sub_agent import CREATE_SUB_AGENT_SCHEMA, create_sub_agent
from devagent.tools.read_file import READ_FILE_SCHEMA, read_file
from devagent.tools.run_shell_command import (
    RUN_SHELL_COMMAND_SCHEMA,
    run_shell_command,
)
from devagent.tools.write_file import WRITE_FILE_SCHEMA, write_file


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
    model: str = "claude-initial",
    max_turns: int = 10,
    skip_approval: bool = False,
    api_key: str = "sk-ant-secret-key-xyz",
) -> Config:
    return Config(
        model=model,
        max_turns=max_turns,
        context_window=10_000,
        max_output_tokens_reserved=2_000,
        context_warn_pct=75.0,
        context_stop_pct=95.0,
        tool_output_cap_chars=20_000,
        shell_output_cap_bytes=51_200,
        shell_timeout_seconds=60,
        summarization_keep_turns=2,
        max_subagent_concurrency=3,
        skip_approval=skip_approval,
        approval_required=("write_file", "run_shell_command"),
        log_file="devagent.log",
        shell_blocklist=(),
        working_dir=Path(os.path.realpath(str(tmp_path))),
        api_key=api_key,
    )


def _make_full_registry(
    *,
    read_fn: Any = read_file,
    write_fn: Any = write_file,
    shell_fn: Any = run_shell_command,
) -> ToolRegistry:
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
    reg.register(
        ToolEntry(
            name="write_file",
            function=write_fn,
            approval_category="requires",
            path_arg_names=["path"],
            json_schema=WRITE_FILE_SCHEMA,
        )
    )
    reg.register(
        ToolEntry(
            name="run_shell_command",
            function=shell_fn,
            approval_category="requires",
            path_arg_names=[],
            json_schema=RUN_SHELL_COMMAND_SCHEMA,
        )
    )
    reg.register(
        ToolEntry(
            name="create_sub_agent",
            function=create_sub_agent,
            approval_category="auto",
            path_arg_names=[],
            json_schema=CREATE_SUB_AGENT_SCHEMA,
        )
    )
    return reg


class _RecordingProvider(MockProvider):
    """MockProvider capturing active model & copied message histories per call."""

    def __init__(self, responses: list[ModelResponse | Exception], config: Config) -> None:
        super().__init__(responses)
        self._config = config
        self.calls: list[tuple[str, list[Message]]] = []

    def update_config(self, config: Config) -> None:
        self._config = config

    def complete(
        self,
        messages: list[Message],
        tool_schemas: list[dict[str, Any]],
        system_prompt: str,
    ) -> ModelResponse:
        self.calls.append(
            (self._config.model, [Message(role=m.role, content=m.content) for m in messages])
        )
        return super().complete(messages, tool_schemas, system_prompt)


# ── FR-SESS-02: /help & unknown commands ──────────────────────────────────────


def test_fr_sess_02_help_and_unknown_slash_zero_api_calls(tmp_path: Path) -> None:
    """FR-SESS-02: /help lists all commands; /unknown points to /help; 0 API calls."""
    config = _make_config(tmp_path)
    provider = _RecordingProvider([], config)
    outputs: list[str] = []

    session = Session(
        config=config,
        provider=provider,
        emitter=EventEmitter(),
        registry=_make_full_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=["/help", "/does-not-exist", "/exit"],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    assert session.state.prompts_completed == 0
    assert provider.calls == []
    help_text = outputs[0]
    for cmd in (
        "/help",
        "/model",
        "/max-turns",
        "/yes",
        "/settings",
        "/context",
        "/compact",
        "/clear",
        "/exit",
    ):
        assert cmd in help_text
    assert "/help" in outputs[1]
    assert "/does-not-exist" in outputs[1]


# ── FR-SESS-03, FR-CFG-04, FR-CFG-05, FR-CFG-06: /model & /max-turns ─────────


def test_fr_sess_03_fr_cfg_04_model_and_max_turns_validation_and_bare(
    tmp_path: Path,
) -> None:
    """FR-SESS-03, FR-CFG-04, FR-CFG-05, FR-CFG-06: validators reused; next-prompt effect."""
    # Startup validator rejects empty string for model cleanly
    with pytest.raises(ValueError, match="model"):
        validate_model("   ")
    with pytest.raises(ValueError, match="max_turns"):
        validate_max_turns(0)
    with pytest.raises(ValueError, match="max_turns"):
        validate_max_turns(True)

    config = _make_config(tmp_path, model="claude-start", max_turns=5)
    target = tmp_path / "note.txt"
    target.write_text("hi", encoding="utf-8")

    provider = _RecordingProvider(
        [
            # Prompt 1 uses startup model claude-start and max_turns=5
            _text_resp("First ok."),
            # Prompt 2 uses custom unrecognized model & max_turns=1 -> hits turn limit
            ModelResponse(
                content_blocks=[
                    ToolUseBlock(id="tu_1", name="read_file", input={"path": str(target)})
                ],
                input_tokens=50,
                output_tokens=10,
            ),
            # Prompt 3 confirms history stays valid after turn-limit stop
            _text_resp("After limit ok."),
        ],
        config,
    )
    outputs: list[str] = []

    session = Session(
        config=config,
        provider=provider,
        emitter=EventEmitter(),
        registry=_make_full_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=[
            "/model",
            "/max-turns",
            '/model ""',
            "/max-turns banana",
            "/max-turns 0",
            "prompt one",
            "/model claude-custom-xyz",
            "/max-turns 1",
            "prompt two",
            "prompt three",
            "/exit",
        ],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    assert any("Active model: claude-start" in o for o in outputs)
    assert any("Active max_turns: 5" in o for o in outputs)
    assert any("Invalid model:" in o and "Keeping model='claude-start'" in o for o in outputs)
    assert sum(1 for o in outputs if "Invalid max_turns:" in o and "Keeping max_turns=5" in o) == 2

    # Provider received startup model on prompt 1, and new unrecognized model on prompts 2 & 3
    assert provider.calls[0][0] == "claude-start"
    assert provider.calls[1][0] == "claude-custom-xyz"
    assert provider.calls[2][0] == "claude-custom-xyz"
    assert session.state.config.model == "claude-custom-xyz"
    assert session.state.config.max_turns == 1


# ── FR-SESS-03, FR-PERM-02, FR-PERM-03: /yes on|off & never-allowed ───────────


def test_fr_sess_03_fr_perm_02_yes_bare_on_off_and_never_allowed(
    tmp_path: Path,
) -> None:
    """FR-SESS-03, FR-PERM-02, FR-PERM-03: bare /yes, warning on /yes on, sudo & ../ blocked."""
    config = _make_config(tmp_path, skip_approval=False)
    gate_calls: list[str] = []
    perms = PermissionChecker()
    perms.approval_gate = lambda tool_name, _args, _cfg: (
        gate_calls.append(tool_name) or True
    )

    out_file = tmp_path / "created.txt"
    outside_file = tmp_path.parent / "outside.txt"
    provider = _RecordingProvider(
        [
            # Prompt 1 (bare /yes kept skip_approval=False): triggers approval gate
            ModelResponse(
                content_blocks=[
                    ToolUseBlock(
                        id="tu_w1",
                        name="write_file",
                        input={"path": str(out_file), "content": "one"},
                    )
                ],
                input_tokens=30,
                output_tokens=10,
            ),
            _text_resp("Wrote one."),
            # Prompt 2 (/yes on): auto-approves write_file, still blocks sudo & ../
            ModelResponse(
                content_blocks=[
                    ToolUseBlock(
                        id="tu_w2",
                        name="write_file",
                        input={"path": str(out_file), "content": "two"},
                    ),
                    ToolUseBlock(
                        id="tu_sudo",
                        name="run_shell_command",
                        input={"command": "sudo echo nope"},
                    ),
                    ToolUseBlock(
                        id="tu_out",
                        name="read_file",
                        input={"path": str(outside_file)},
                    ),
                ],
                input_tokens=40,
                output_tokens=15,
            ),
            _text_resp("Handled never-allowed."),
            # Prompt 3 (/yes off): approval gate invoked again
            ModelResponse(
                content_blocks=[
                    ToolUseBlock(
                        id="tu_w3",
                        name="write_file",
                        input={"path": str(out_file), "content": "three"},
                    )
                ],
                input_tokens=30,
                output_tokens=10,
            ),
            _text_resp("Wrote three."),
        ],
        config,
    )
    outputs: list[str] = []

    session = Session(
        config=config,
        provider=provider,
        emitter=EventEmitter(),
        registry=_make_full_registry(),
        permission_checker=perms,
        context_manager=ContextManager(config),
        input_lines=[
            "/yes",
            "write one",
            "/yes on",
            "write two and try blocked",
            "/yes off",
            "write three",
            "/exit",
        ],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    assert any("currently off" in o for o in outputs)
    warning_line = next(o for o in outputs if o.startswith("Warning:"))
    assert "skip-approval" in warning_line.lower()
    assert "never-allowed" in warning_line.lower()
    # Approval gate ran for prompt 1 and prompt 3, skipped ONLY on prompt 2
    assert gate_calls == ["write_file", "write_file"]
    # Verify sudo and path boundary returned errors in prompt 2's tool_results
    p2_turn2_msgs = provider.calls[3][1]
    tool_results_p2 = p2_turn2_msgs[-1].content
    assert isinstance(tool_results_p2, list)
    assert tool_results_p2[0]["is_error"] is False  # write_file ran
    assert tool_results_p2[1]["is_error"] is True and "sudo" in tool_results_p2[1]["content"].lower()
    assert tool_results_p2[2]["is_error"] is True and "outside" in tool_results_p2[2]["content"].lower()


# ── FR-SESS-03, NFR-SAFE-02: /settings excludes API key ───────────────────────


def test_fr_sess_03_settings_shows_values_and_hides_api_key(tmp_path: Path) -> None:
    """FR-SESS-03, NFR-SAFE-02: /settings prints effective fields and omits api_key."""
    secret = "sk-ant-do-not-leak-999"
    config = _make_config(tmp_path, model="claude-s", max_turns=7, api_key=secret)
    outputs: list[str] = []

    session = Session(
        config=config,
        provider=_RecordingProvider([], config),
        emitter=EventEmitter(),
        registry=_make_full_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=["/model claude-updated", "/settings", "/exit"],
        output_fn=outputs.append,
    )
    code = session.run()

    assert code == 0
    settings_out = next(o for o in outputs if "Effective session settings:" in o)
    assert "claude-updated" in settings_out
    assert "7" in settings_out
    assert secret not in "\n".join(outputs)


# ── FR-SESS-06, NFR-TEST-04: idle double Ctrl+C window & resets ───────────────


def test_fr_sess_06_idle_double_ctrl_c_clock_window_and_resets(tmp_path: Path) -> None:
    """FR-SESS-06, NFR-TEST-04: deterministic 3s idle window, >3s reset, typing & prompt reset."""
    config = _make_config(tmp_path)
    outputs: list[str] = []
    now = [100.0]

    # Scenario A: 2 presses inside 3.0s (at 100.0 then 102.5) quit cleanly with exit 0
    events_a = iter(["KI:100.0", "KI:102.5"])

    def input_a() -> str:
        item = next(events_a)
        kind, ts = item.split(":")
        now[0] = float(ts)
        if kind == "KI":
            raise KeyboardInterrupt
        return item

    s_exit = Session(
        config=config,
        provider=_RecordingProvider([], config),
        emitter=EventEmitter(),
        registry=_make_full_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_fn=input_a,
        output_fn=outputs.append,
        clock=lambda: now[0],
    )
    assert s_exit.run() == 0
    assert outputs.count("Press Ctrl+C again to exit") == 1
    assert any("Session ended | Prompts: 0" in o for o in outputs)

    # Scenario B: >3s elapsed resets timer; typing /help resets timer; active cancel resets timer
    outputs_b: list[str] = []
    steps_b = iter(
        [
            "KI:10.0",     # 1st press -> hint
            "KI:13.5",     # +3.5s (>3.0s) -> expired, prints hint again
            "CMD:14.0:/help",  # typing command resets timer
            "KI:14.5",     # 0.5s after typing -> still only 1st press, prints hint!
            "CMD:15.0:run prompt",  # starts active prompt which cancels via SIGINT
            "KI:15.5",     # 0.5s after cancelled prompt -> NOT 2nd press, prints hint!
            "EOF:16.0",
        ]
    )

    def cancel_read(args: dict[str, Any], _cfg: Config) -> ToolResult:
        # Cancel active prompt mid-tool without exiting
        signal.raise_signal(signal.SIGINT)
        return ToolResult(tool_use_id="", content="read ok", is_error=False)

    def input_b() -> str:
        try:
            item = next(steps_b)
        except StopIteration:
            raise EOFError
        parts = item.split(":", 2)
        now[0] = float(parts[1])
        if parts[0] == "KI":
            raise KeyboardInterrupt
        if parts[0] == "EOF":
            raise EOFError
        return parts[2]

    f = tmp_path / "a.txt"
    f.write_text("hi", encoding="utf-8")
    provider_b = _RecordingProvider(
        [
            ModelResponse(
                content_blocks=[
                    ToolUseBlock(id="t1", name="read_file", input={"path": str(f)}),
                    ToolUseBlock(id="t2", name="read_file", input={"path": str(f)}),
                ],
                input_tokens=20,
                output_tokens=10,
            ),
        ],
        config,
    )
    s_reset = Session(
        config=config,
        provider=provider_b,
        emitter=EventEmitter(),
        registry=_make_full_registry(read_fn=cancel_read),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_fn=input_b,
        output_fn=outputs_b.append,
        clock=lambda: now[0],
    )
    assert s_reset.run() == 0
    # Four separate "first" presses all printed the hint rather than exiting!
    assert outputs_b.count("Press Ctrl+C again to exit") == 4


# ── FR-SESS-07, FR-SESS-05: single-prompt & parallel sub-agent SIGINT cancel ─


def test_fr_sess_07_fr_sess_05_sigint_single_and_parallel_subagents_then_followup(
    tmp_path: Path,
) -> None:
    """FR-SESS-07, FR-SESS-05: real SIGINT cancels single prompt & parallel sub-agents cleanly."""
    config = _make_config(tmp_path)
    f = tmp_path / "data.txt"
    f.write_text("hello", encoding="utf-8")

    # Part 1: Single-agent prompt cancelled by helper Timer sending real SIGINT during tool 1
    tool1_started = threading.Event()
    proceed_tool1 = threading.Event()
    emitter1 = EventEmitter()
    interrupted_events: list[int | None] = []
    emitter1.on("loop.interrupted", lambda e: interrupted_events.append(e.turn))

    def slow_read(args: dict[str, Any], _cfg: Config) -> ToolResult:
        tool1_started.set()
        proceed_tool1.wait(timeout=2.0)
        return ToolResult(tool_use_id="", content="tool1 ok", is_error=False)

    def trigger_sigint() -> None:
        assert tool1_started.wait(timeout=2.0)
        signal.raise_signal(signal.SIGINT)
        # Allow sync tool 1 to finish right after SIGINT marks cancelling/interrupted
        proceed_tool1.set()

    timer1 = threading.Thread(target=trigger_sigint, daemon=True)
    timer1.start()

    provider1 = _RecordingProvider(
        [
            ModelResponse(
                content_blocks=[
                    ToolUseBlock(id="s1", name="read_file", input={"path": str(f)}),
                    ToolUseBlock(id="s2", name="read_file", input={"path": str(f)}),
                ],
                input_tokens=40,
                output_tokens=15,
            ),
            # Prompt 2 must succeed under strict MockProvider with repaired history
            _text_resp("Follow-up after single cancel ok."),
        ],
        config,
    )
    session1 = Session(
        config=config,
        provider=provider1,
        emitter=emitter1,
        registry=_make_full_registry(read_fn=slow_read),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=["prompt 1", "prompt 2", "/exit"],
        output_fn=lambda _s: None,
    )
    assert session1.run() == 0
    timer1.join(timeout=2.0)
    assert interrupted_events == [1]
    p2_msgs = provider1.calls[1][1]
    assert p2_msgs[2].content[0]["tool_use_id"] == "s1"
    assert p2_msgs[2].content[0]["is_error"] is False
    assert p2_msgs[2].content[1]["tool_use_id"] == "s2"
    assert p2_msgs[2].content[1]["content"] == "interrupted"
    assert p2_msgs[2].content[1]["is_error"] is True

    # Part 2: Parallel sub-agents cancelled by SIGINT, then follow-up prompt succeeds
    sub_entered = threading.Event()
    sub_release = threading.Event()

    def sub_cancel_trigger() -> None:
        assert sub_entered.wait(timeout=2.0)
        signal.raise_signal(signal.SIGINT)
        sub_release.set()

    class _ParallelCancelProvider(MockProvider):
        def __init__(self) -> None:
            super().__init__(
                [
                    ModelResponse(
                        content_blocks=[
                            ToolUseBlock(id="sa_1", name="create_sub_agent", input={"task": "sub 1"}),
                            ToolUseBlock(id="sa_2", name="create_sub_agent", input={"task": "sub 2"}),
                        ],
                        input_tokens=40,
                        output_tokens=20,
                    ),
                    ModelResponse(
                        content_blocks=[ToolUseBlock(id="sub_r1", name="read_file", input={"path": str(f)})],
                        input_tokens=20,
                        output_tokens=5,
                    ),
                    ModelResponse(
                        content_blocks=[ToolUseBlock(id="sub_r2", name="read_file", input={"path": str(f)})],
                        input_tokens=20,
                        output_tokens=5,
                    ),
                    _text_resp("Sub 1 partial"),
                    _text_resp("Sub 2 partial"),
                    _text_resp("Follow-up after sub-agent cancel ok."),
                ]
            )

        def complete(
            self, messages: list[Message], tool_schemas: list[dict[str, Any]], system_prompt: str
        ) -> ModelResponse:
            if len(messages) == 1 and str(messages[0].content).startswith("sub "):
                sub_entered.set()
                sub_release.wait(timeout=2.0)
            return super().complete(messages, tool_schemas, system_prompt)

    timer2 = threading.Thread(target=sub_cancel_trigger, daemon=True)
    timer2.start()

    outputs2: list[str] = []
    session2 = Session(
        config=config,
        provider=_ParallelCancelProvider(),
        emitter=EventEmitter(),
        registry=_make_full_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=["run subagents", "follow up prompt", "/exit"],
        output_fn=outputs2.append,
    )
    assert session2.run() == 0
    timer2.join(timeout=2.0)
    # Prompt 2 started with repaired history and received final answer cleanly
    assert session2.state.prompts_completed == 2


# ── FR-SESS-07, FR-CLI-06: 2nd Ctrl+C during cancelling force-quits 130 ───────


class _SimulatedForceExit(BaseException):
    """Test stand-in for os._exit(130) that terminates the call immediately."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def test_fr_sess_07_fr_cli_06_second_ctrl_c_force_quits_130_quickly(
    tmp_path: Path,
) -> None:
    """FR-SESS-07, FR-CLI-06: 2nd SIGINT while cancelling force-quits 130 fast & flushes log."""
    config = _make_config(tmp_path)
    f = tmp_path / "wait.txt"
    f.write_text("x", encoding="utf-8")

    started = threading.Event()
    cleanup_called = threading.Event()

    def hanging_tool(args: dict[str, Any], _cfg: Config) -> ToolResult:
        started.set()
        # Simulate slow blocking work: main thread yields so Windows/POSIX signal handler runs
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            time.sleep(0.02)
        return ToolResult(tool_use_id="", content="late", is_error=False)

    def send_double_sigint() -> None:
        assert started.wait(timeout=1.5)
        signal.raise_signal(signal.SIGINT)  # 1st SIGINT -> cancelling=True
        time.sleep(0.05)
        signal.raise_signal(signal.SIGINT)  # 2nd SIGINT -> force-exit 130

    def _force_exit(code: int) -> None:
        raise _SimulatedForceExit(code)

    provider = _RecordingProvider(
        [
            ModelResponse(
                content_blocks=[ToolUseBlock(id="hang1", name="read_file", input={"path": str(f)})],
                input_tokens=10,
                output_tokens=5,
            )
        ],
        config,
    )

    session = Session(
        config=config,
        provider=provider,
        emitter=EventEmitter(),
        registry=_make_full_registry(read_fn=hanging_tool),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        initial_task="run hanging tool",
        input_lines=["/exit"],
        force_exit_fn=_force_exit,
        on_force_exit=cleanup_called.set,
    )

    t0 = time.monotonic()
    sender = threading.Thread(target=send_double_sigint, daemon=True)
    sender.start()
    with pytest.raises(_SimulatedForceExit) as exc_info:
        session.run()
    elapsed = time.monotonic() - t0
    sender.join(timeout=1.0)

    assert exc_info.value.code == 130
    assert cleanup_called.is_set()
    # Must force-quit rapidly without waiting for the 5-second tool timeout
    assert elapsed < 2.0


# ── FR-CLI-03: Ctrl+C at approval prompt denies & cancels prompt ──────────────


def test_fr_cli_03_approval_prompt_ctrl_c_denies_and_cancels_prompt(
    tmp_path: Path,
) -> None:
    """FR-CLI-03: Ctrl+C during DisplayListener.approval_prompt denies write and cancels prompt."""
    config = _make_config(tmp_path, skip_approval=False)
    target = tmp_path / "must_not_exist.txt"

    in_prompt_ev = threading.Event()
    interrupted_seen = threading.Event()

    def approval_input(_prompt: str) -> str:
        in_prompt_ev.set()
        # Wait in small slices so Windows/POSIX SIGINT handler runs promptly
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            time.sleep(0.01)
        return "y"

    def send_sigint_at_approval() -> None:
        assert in_prompt_ev.wait(timeout=1.5)
        signal.raise_signal(signal.SIGINT)

    display = DisplayListener(input_fn=approval_input)
    emitter = EventEmitter()
    emitter.on("loop.interrupted", lambda _e: interrupted_seen.set())

    perms = PermissionChecker()
    perms.approval_gate = display.approval_prompt

    provider = _RecordingProvider(
        [
            ModelResponse(
                content_blocks=[
                    ToolUseBlock(
                        id="tu_write",
                        name="write_file",
                        input={"path": str(target), "content": "danger"},
                    ),
                    ToolUseBlock(
                        id="tu_read",
                        name="read_file",
                        input={"path": str(target)},
                    ),
                ],
                input_tokens=30,
                output_tokens=10,
            ),
            # Prompt 2 succeeds on strict MockProvider using repaired history
            _text_resp("Recovered cleanly after approval interrupt."),
        ],
        config,
    )

    t = threading.Thread(target=send_sigint_at_approval, daemon=True)
    t.start()

    session = Session(
        config=config,
        provider=provider,
        emitter=emitter,
        registry=_make_full_registry(),
        permission_checker=perms,
        context_manager=ContextManager(config),
        input_lines=["write a file", "next prompt", "/exit"],
        output_fn=lambda _s: None,
        display=display,
    )
    code = session.run()
    t.join(timeout=1.5)

    assert code == 0
    assert not target.exists()  # write_file never touched disk
    assert interrupted_seen.is_set()
    assert session.state.idle_ctrl_c_at is None
    # Strict MockProvider received repaired error results ("interrupted") on prompt 2
    p2_msgs = provider.calls[1][1]
    repaired_results = p2_msgs[2].content
    assert isinstance(repaired_results, list)
    assert [r["tool_use_id"] for r in repaired_results] == ["tu_write", "tu_read"]
    assert all(r["is_error"] is True and r["content"] == "interrupted" for r in repaired_results)


# ── FR-SESS-08, NFR-USE-01, FR-CLI-06: non-401 API error recovery vs 401 exit ─


def test_fr_sess_08_non_401_api_error_recovery_and_401_exit_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-SESS-08, NFR-USE-01: bad /model error stops prompt & removes duplicate; 401 exits 1."""
    f = tmp_path / "info.txt"
    f.write_text("ok", encoding="utf-8")

    # Part A: Mistyped /model -> Turn-1 404 error -> fixed /model -> retried prompt succeeds without duplicate user message
    config = _make_config(tmp_path, model="claude-good")
    provider_a = _RecordingProvider(
        [
            FatalProviderError("API client error (HTTP 404): model not found"),
            _text_resp("Succeeded with good model."),
        ],
        config,
    )
    outputs_a: list[str] = []
    session_a = Session(
        config=config,
        provider=provider_a,
        emitter=EventEmitter(),
        registry=_make_full_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=[
            "/model claude-typo-999",
            "explain info",
            "/model claude-good",
            "explain info",
            "/exit",
        ],
        output_fn=outputs_a.append,
    )
    assert session_a.run() == 0

    err_line = next(o for o in outputs_a if "API request failed" in o)
    assert "claude-typo-999" in err_line
    assert "/model" in err_line
    assert "stays open" in err_line or "remains open" in err_line

    # Failed Turn 1 prompt was removed from history so retry did not duplicate "explain info"
    model_used, retry_msgs = provider_a.calls[1]
    assert model_used == "claude-good"
    assert [m.content for m in retry_msgs if m.role == "user"] == ["explain info"]

    # Part B: Mid-prompt Turn-2 non-401 error preserves valid Turn-1 tool_use/tool_result history
    provider_b = _RecordingProvider(
        [
            ModelResponse(
                content_blocks=[ToolUseBlock(id="t1", name="read_file", input={"path": str(f)})],
                input_tokens=20,
                output_tokens=10,
            ),
            FatalProviderError("API call failed after 3 attempts (503)"),
            _text_resp("Recovered mid-prompt."),
        ],
        config,
    )
    session_b = Session(
        config=config,
        provider=provider_b,
        emitter=EventEmitter(),
        registry=_make_full_registry(),
        permission_checker=PermissionChecker(),
        context_manager=ContextManager(config),
        input_lines=["first", "second", "/exit"],
        output_fn=lambda _s: None,
    )
    assert session_b.run() == 0
    # Prompt 2 saw prompt 1 + Turn 1 assistant + Turn 1 tool_result + "second"
    assert len(provider_b.calls[2][1]) == 4

    # Part C: HTTP 401 InvalidApiKeyError exits process cleanly with code 1
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('model = "claude-good"\nlog_file = "devagent.log"\n', encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "bad-key")
    monkeypatch.chdir(tmp_path)

    provider_401 = _RecordingProvider(
        [InvalidApiKeyError("Authentication failed (HTTP 401)")],
        config,
    )
    monkeypatch.setattr(cli, "AnthropicProvider", lambda _cfg: provider_401)
    monkeypatch.setattr(builtins, "input", lambda _p="": "hello")

    with pytest.raises(SystemExit) as exc:
        cli.main(["--yes", "--config", str(cfg_path)])
    assert exc.value.code == 1


# ── FR-SESS-09: Quit summary on /exit, EOF, and idle double Ctrl+C ────────────


def test_fr_sess_09_quit_summary_on_normal_exits(tmp_path: Path) -> None:
    """FR-SESS-09: /exit, EOF, and idle double Ctrl+C all emit session.finished and print summary."""
    config = _make_config(tmp_path)

    for label, mode in (("exit", "cmd"), ("eof", "eof"), ("double_cc", "cc")):
        outputs: list[str] = []
        finished_payloads: list[dict[str, Any]] = []
        emitter = EventEmitter()
        emitter.on("session.finished", lambda e: finished_payloads.append(e.payload))
        now = [10.0]

        if mode == "cmd":
            kw: dict[str, Any] = {"input_lines": ["hello", "/exit"]}
        elif mode == "eof":
            kw = {"input_lines": ["hello"]}
        else:
            seq = iter(["hello", "KI:10.0", "KI:11.0"])

            def _inp() -> str:
                v = next(seq)
                if v.startswith("KI:"):
                    now[0] = float(v.split(":")[1])
                    raise KeyboardInterrupt
                return v

            kw = {"input_fn": _inp, "clock": lambda: now[0]}

        session = Session(
            config=config,
            provider=_RecordingProvider([_text_resp("Hi!", input_tok=160, output_tok=40)], config),
            emitter=emitter,
            registry=_make_full_registry(),
            permission_checker=PermissionChecker(),
            context_manager=ContextManager(config),
            output_fn=outputs.append,
            **kw,
        )
        assert session.run() == 0, label
        summary = outputs[-1]
        assert "Prompts: 1" in summary
        assert "160 in / 40 out" in summary
        assert "2.5%" in summary  # 200 / (10000 - 2000) * 100
        assert finished_payloads[-1]["exit_code"] == 0


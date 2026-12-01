"""DevAgent — Agent Loop.

The core control loop.  Responsibilities:
  • Own and maintain message History.
  • Call the provider, dispatch tool calls, emit events.
  • Check stop conditions (turn limit, SIGINT flag, context limit).
  • Never do any I/O, logging, or user prompting directly (FR-LOOP-07).
    All external effects go through the EventEmitter.

Returns an exit code (int): 0 = done/turn-limit, 1 = fatal error,
130 = interrupted (FR-CLI-06).
"""

from __future__ import annotations

import signal
import sys
import threading
from datetime import datetime, timezone
from typing import Any, Callable

from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.models import (
    AgentState,
    Config,
    Event,
    Message,
    ModelResponse,
    ToolResult,
    ToolUseBlock,
)
from devagent.permissions import PermissionChecker
from devagent.prompts import SYSTEM_PROMPT
from devagent.provider import FatalProviderError, PromptTooLongError
from devagent.registry import ToolRegistry
from devagent.subagent import SubAgentRunner
from devagent.tools.create_sub_agent import subagent_result_to_tool_result


def _now() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _make_event(name: str, turn: int | None, payload: dict[str, Any]) -> Event:
    return Event(name=name, turn=turn, timestamp=_now(), payload=payload)


def _append_tool_results(history: list[Message], results: list[ToolResult]) -> None:
    """Append tool_result blocks as one user message (Anthropic API invariant)."""
    if not results:
        return
    tool_result_content: list[dict[str, Any]] = [
        {
            "type": "tool_result",
            "tool_use_id": tr.tool_use_id,
            "content": tr.content,
            "is_error": tr.is_error,
        }
        for tr in results
    ]
    history.append(Message(role="user", content=tool_result_content))


def _fill_unexecuted_results(
    tool_use_blocks: list[ToolUseBlock],
    result_slots: list[ToolResult | None],
    reason: str,
) -> list[ToolResult]:
    """Ensure every pending tool_use gets a ToolResult (synthetic error if unexecuted)."""
    completed: list[ToolResult] = []
    for tb, existing in zip(tool_use_blocks, result_slots):
        if existing is not None:
            completed.append(existing)
        else:
            completed.append(
                ToolResult(tool_use_id=tb.id, content=reason, is_error=True)
            )
    return completed


def run_loop(
    task: str,
    config: Config,
    emitter: EventEmitter,
    provider: Any,          # Provider protocol; Any avoids circular import
    registry: ToolRegistry,
    permission_checker: PermissionChecker,
    context_manager: ContextManager,
    cancel_event: threading.Event | None = None,
    history: list[Message] | None = None,
    state: AgentState | None = None,
    manage_sigint: bool = True,
) -> int:
    """Run the agent loop for the given task description.

    When ``history`` is provided, appends the new user message to it in place
    and preserves all tool_use/tool_result invariants across outcomes so the
    caller can continue the session with subsequent prompts.
    When ``manage_sigint`` is False (e.g. driven by Session), the caller owns
    signal handling and passes its per-prompt ``state`` and ``cancel_event``.

    Returns an exit code: 0 = done/turn-limit, 1 = context limit, 130 = interrupted.
    """
    state = state if state is not None else AgentState()
    runner_cancel_event = cancel_event if cancel_event is not None else threading.Event()
    subagent_runner = SubAgentRunner(
        config=config,
        provider=provider,
        emitter=emitter,
        cancel_event=runner_cancel_event,
    )

    def _is_interrupted() -> bool:
        return state.interrupted or runner_cancel_event.is_set()

    # Install SIGINT handler — sets the interrupted flag and notifies sub-agents
    def _sigint_handler(signum: int, frame: Any) -> None:
        state.interrupted = True
        runner_cancel_event.set()

    prev_sigint_handler: Any = None
    sigint_installed = False
    # Only install signal handler when standalone in the main thread (Session owns SIGINT otherwise)
    if manage_sigint:
        try:
            prev_sigint_handler = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, _sigint_handler)
            sigint_installed = True
        except (OSError, ValueError):
            # ValueError raised when not in main thread; sub-agents skip handler
            pass

    # Build or extend history with the new user prompt (FR-LOOP-01, FR-SESS-02)
    if history is None:
        history = [Message(role="user", content=task)]
    else:
        history.append(Message(role="user", content=task))
    system_prompt = SYSTEM_PROMPT.format(working_dir=config.working_dir)
    tool_schemas = registry.get_schemas()

    # Emit loop.started
    emitter.emit(_make_event("loop.started", None, {"task": task}))

    try:
        return _execute_turns(
            state=state,
            history=history,
            system_prompt=system_prompt,
            tool_schemas=tool_schemas,
            config=config,
            emitter=emitter,
            provider=provider,
            registry=registry,
            permission_checker=permission_checker,
            context_manager=context_manager,
            subagent_runner=subagent_runner,
            is_interrupted=_is_interrupted,
        )
    finally:
        if sigint_installed and prev_sigint_handler is not None:
            try:
                signal.signal(signal.SIGINT, prev_sigint_handler)
            except (OSError, ValueError):
                pass


def _execute_turns(
    state: AgentState,
    history: list[Message],
    system_prompt: str,
    tool_schemas: list[dict[str, Any]],
    config: Config,
    emitter: EventEmitter,
    provider: Any,
    registry: ToolRegistry,
    permission_checker: PermissionChecker,
    context_manager: ContextManager,
    subagent_runner: SubAgentRunner,
    is_interrupted: Callable[[], bool],
) -> int:
    """Execute turns for a single prompt until completion, limit, or interrupt."""
    while True:
        state.turn += 1

        # ── SIGINT check at start of turn ────────────────────────────────
        if is_interrupted():
            emitter.emit(
                _make_event("loop.interrupted", state.turn, {"turn": state.turn})
            )
            return 130

        # ── Turn started ─────────────────────────────────────────────────
        emitter.emit(_make_event("loop.turn_started", state.turn, {"turn": state.turn}))

        # ── Context pre-call check (FR-CTX-03, FR-CTX-05..08) ────────────
        # Tool results are appended to history as role="user" messages whose
        # content is a list of {"type": "tool_result", ...} dicts (Decision 18).
        new_chars = 0
        if state.turn > 1 and history and isinstance(history[-1].content, list):
            new_chars = sum(
                len(str(block.get("content", "")))
                for block in history[-1].content
                if isinstance(block, dict) and block.get("type") == "tool_result"
            )

        ctx_result = context_manager.pre_call_check(
            history, new_chars, emitter, provider, turn=state.turn
        )
        if ctx_result == "stop":
            # Context limit reached — exit 1 (FR-CTX-08)
            return 1

        # ── API call ──────────────────────────────────────────────────────
        estimated_tokens = context_manager.estimate_tokens(new_chars, history=history)
        emitter.emit(
            _make_event(
                "loop.api_request",
                state.turn,
                {
                    "model": config.model,
                    "message_count": len(history),
                    "estimated_tokens": estimated_tokens,
                },
            )
        )

        try:
            response: ModelResponse = provider.complete(
                messages=history,
                tool_schemas=tool_schemas,
                system_prompt=system_prompt,
            )
        except PromptTooLongError as exc:
            # HTTP 400 prompt too long — emit context.limit_reached and stop cleanly (exit 1)
            emitter.emit(
                _make_event(
                    "context.limit_reached",
                    state.turn,
                    {
                        "context_pct": context_manager.context_pct(),
                        "reason": str(exc),
                    },
                )
            )
            return 1
        except FatalProviderError:
            # Provider exhausted retries or hit a fatal error — stop loop
            # The CLI entry point will display the fatal reason
            raise

        # ── Record tokens in context manager ──────────────────────────────
        context_manager.record(
            response.input_tokens,
            response.output_tokens,
            response.cache_read_input_tokens,
        )

        # ── Emit api_response ─────────────────────────────────────────────
        emitter.emit(
            _make_event(
                "loop.api_response",
                state.turn,
                {
                    "input_tokens": response.input_tokens,
                    "output_tokens": response.output_tokens,
                    "context_pct": context_manager.context_pct(),
                    "session_input_tokens": context_manager.session_input_tokens,
                    "session_output_tokens": context_manager.session_output_tokens,
                },
            )
        )

        # ── Append assistant message to history ───────────────────────────
        # Build the assistant content: list of raw content block dicts
        assistant_content: list[dict[str, Any]] = []
        text_parts: list[str] = []
        tool_use_blocks: list[ToolUseBlock] = []

        for block in response.content_blocks:
            if isinstance(block, ToolUseBlock):
                tool_use_blocks.append(block)
                assistant_content.append(
                    {
                        "type": "tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": block.input,
                    }
                )
            else:
                # TextBlock from SDK
                text = getattr(block, "text", "")
                if text:
                    text_parts.append(text)
                assistant_content.append({"type": "text", "text": text})

        final_text = "\n\n".join(text_parts)
        history.append(Message(role="assistant", content=assistant_content))

        if tool_use_blocks and final_text:
            emitter.emit(
                _make_event(
                    "loop.assistant_text",
                    state.turn,
                    {"turn": state.turn, "text": final_text},
                )
            )

        # ── Stop: no tool calls → task complete ───────────────────────────
        if not tool_use_blocks:
            emitter.emit(
                _make_event(
                    "loop.finished",
                    state.turn,
                    {"turn": state.turn, "final_message": final_text},
                )
            )
            return 0

        # ── Turn limit check ──────────────────────────────────────────────
        if state.turn >= config.max_turns:
            synthetic_results = _fill_unexecuted_results(
                tool_use_blocks,
                [None] * len(tool_use_blocks),
                "stopped: turn limit reached",
            )
            _append_tool_results(history, synthetic_results)
            emitter.emit(
                _make_event(
                    "loop.turn_limit_reached", state.turn, {"turn": state.turn}
                )
            )
            return 0

        # ── Dispatch tool calls sequentially (deferring sub-agents to batch) ──
        result_slots: list[ToolResult | None] = [None] * len(tool_use_blocks)
        pending_subagents: list[tuple[int, ToolUseBlock, str]] = []

        for idx, tool_block in enumerate(tool_use_blocks):
            # Check SIGINT before each tool (FR-LOOP-09: "at the start of each tool dispatch")
            if is_interrupted():
                repaired = _fill_unexecuted_results(
                    tool_use_blocks, result_slots, "interrupted"
                )
                _append_tool_results(history, repaired)
                emitter.emit(
                    _make_event(
                        "loop.interrupted", state.turn, {"turn": state.turn}
                    )
                )
                return 130

            tool_name = tool_block.name
            tool_args = tool_block.input
            tool_id = tool_block.id

            # Look up registry entry (needed by permission checker for path_arg_names)
            entry = registry.get(tool_name)

            # Permission check — pass emitter so P&A can emit approval events
            # (tool.approval_requested, tool.approved) without importing the loop
            approved, denial = permission_checker.check(
                tool_name, tool_args, config, entry, emitter
            )

            if not approved:
                if is_interrupted():
                    emitter.emit(
                        _make_event(
                            "tool.denied",
                            state.turn,
                            {
                                "tool_name": tool_name,
                                "args": tool_args,
                                "reason": "interrupted by user",
                            },
                        )
                    )
                    repaired = _fill_unexecuted_results(
                        tool_use_blocks, result_slots, "interrupted"
                    )
                    _append_tool_results(history, repaired)
                    emitter.emit(
                        _make_event(
                            "loop.interrupted", state.turn, {"turn": state.turn}
                        )
                    )
                    return 130

                # denial is a ToolResult from the permission checker
                assert denial is not None
                denial.tool_use_id = tool_id  # type: ignore[misc]
                # ToolResult is a dataclass; we need a mutable copy
                denied_result = ToolResult(
                    tool_use_id=tool_id,
                    content=denial.content,
                    is_error=True,
                )
                emitter.emit(
                    _make_event(
                        "tool.denied",
                        state.turn,
                        {
                            "tool_name": tool_name,
                            "args": tool_args,
                            "reason": denial.content,
                        },
                    )
                )
                result_slots[idx] = denied_result
                continue

            # Execute the tool (or queue create_sub_agent for concurrent fan-out)
            emitter.emit(
                _make_event(
                    "tool.started",
                    state.turn,
                    {"tool_name": tool_name, "args": tool_args},
                )
            )

            if tool_name == "create_sub_agent" and entry is not None:
                sub_task = str(tool_args.get("task", "")).strip()
                if not sub_task:
                    err_res = ToolResult(
                        tool_use_id=tool_id,
                        content="missing required argument: task",
                        is_error=True,
                    )
                    emitter.emit(
                        _make_event(
                            "tool.error",
                            state.turn,
                            {"tool_name": tool_name, "error": err_res.content},
                        )
                    )
                    result_slots[idx] = err_res
                else:
                    pending_subagents.append((idx, tool_block, sub_task))
                continue

            try:
                if entry is not None:
                    result = entry.function(tool_args, config)
                else:
                    # Unknown tool name — produce error result, loop continues (FR-LOOP-05)
                    result = ToolResult(
                        tool_use_id=tool_id,
                        content=f"unknown tool: {tool_name}",
                        is_error=True,
                    )
            except Exception as exc:
                # Uncaught tool exception → error result; loop continues (FR-LOOP-05)
                result = ToolResult(
                    tool_use_id=tool_id,
                    content=str(exc),
                    is_error=True,
                )
                emitter.emit(
                    _make_event(
                        "tool.error",
                        state.turn,
                        {"tool_name": tool_name, "error": str(exc)},
                    )
                )
                result_slots[idx] = result
                continue

            # Stamp the tool_use_id onto the result
            result = ToolResult(
                tool_use_id=tool_id,
                content=result.content,
                is_error=result.is_error,
            )

            if result.is_error:
                emitter.emit(
                    _make_event(
                        "tool.error",
                        state.turn,
                        {"tool_name": tool_name, "error": result.content},
                    )
                )
            else:
                emitter.emit(
                    _make_event(
                        "tool.finished",
                        state.turn,
                        {
                            "tool_name": tool_name,
                            "result_summary": result.content[:200],
                        },
                    )
                )

            result_slots[idx] = result

        # ── Fan out queued create_sub_agent calls concurrently (FR-SUB-03) ──
        if pending_subagents:
            if is_interrupted():
                repaired = _fill_unexecuted_results(
                    tool_use_blocks, result_slots, "interrupted"
                )
                _append_tool_results(history, repaired)
                emitter.emit(
                    _make_event(
                        "loop.interrupted", state.turn, {"turn": state.turn}
                    )
                )
                return 130

            batch_outcomes = subagent_runner.run_batch_with_turns(
                [sub_task for _idx, _tb, sub_task in pending_subagents]
            )

            # Aggregate sub-agent tokens into session totals without changing
            # the parent's context_pct (FR-SUB-09).
            total_sub_in = sum(res.input_tokens for res, _turns in batch_outcomes)
            total_sub_out = sum(res.output_tokens for res, _turns in batch_outcomes)
            context_manager.add_subagent_tokens(total_sub_in, total_sub_out)

            for (slot_idx, tb, _sub_task), (sub_res, turns_done) in zip(
                pending_subagents, batch_outcomes
            ):
                tr = subagent_result_to_tool_result(
                    sub_res, turns_completed=turns_done, tool_use_id=tb.id
                )
                if tr.is_error:
                    emitter.emit(
                        _make_event(
                            "tool.error",
                            state.turn,
                            {"tool_name": "create_sub_agent", "error": tr.content},
                        )
                    )
                else:
                    emitter.emit(
                        _make_event(
                            "tool.finished",
                            state.turn,
                            {
                                "tool_name": "create_sub_agent",
                                "result_summary": tr.content[:200],
                            },
                        )
                    )
                result_slots[slot_idx] = tr

            if is_interrupted():
                repaired = _fill_unexecuted_results(
                    tool_use_blocks, result_slots, "interrupted"
                )
                _append_tool_results(history, repaired)
                emitter.emit(
                    _make_event(
                        "loop.interrupted", state.turn, {"turn": state.turn}
                    )
                )
                return 130

        tool_results = _fill_unexecuted_results(
            tool_use_blocks, result_slots, "interrupted"
        )

        # ── Append all tool results to history (FR-LOOP-06) ──────────────
        _append_tool_results(history, tool_results)


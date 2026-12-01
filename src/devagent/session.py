"""DevAgent — Interactive Session Runner.

Owns the multi-prompt REPL loop and shared SessionState:
  • Runs an optional initial prompt from the CLI, then reads prompts line by line.
  • Shares a single History, ContextManager, and UsageTotals across prompts.
  • Handles Task 4.5 slash commands (/compact, /clear, /context, /exit).
  • Supports offline testing via injected input_lines / input_fn, output_fn,
    MockProvider, and clock (NFR-TEST-04).
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.loop import run_loop
from devagent.models import Config, Event, SessionState
from devagent.permissions import PermissionChecker
from devagent.registry import ToolRegistry


def _now() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _make_event(name: str, payload: dict[str, Any]) -> Event:
    return Event(name=name, turn=None, timestamp=_now(), payload=payload)


class Session:
    """Drives an interactive multi-prompt DevAgent session."""

    def __init__(
        self,
        config: Config,
        provider: Any,
        emitter: EventEmitter,
        registry: ToolRegistry,
        permission_checker: PermissionChecker,
        context_manager: ContextManager,
        initial_task: str | None = None,
        input_fn: Callable[[], str] | None = None,
        input_lines: Iterable[str] | None = None,
        output_fn: Callable[[str], None] = print,
        clock: Callable[[], float] = time.monotonic,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self._config = config
        self._provider = provider
        self._emitter = emitter
        self._registry = registry
        self._permission_checker = permission_checker
        self._context_manager = context_manager
        self._initial_task = initial_task
        self._input_fn = input_fn
        self._input_iter = iter(input_lines) if input_lines is not None else None
        self._output = output_fn
        self._clock = clock
        self._cancel_event = cancel_event

        self.state = SessionState(config=config)
        self._turn_limit_hit = False
        self._context_limit_hit = False

        emitter.on("loop.turn_limit_reached", self._on_turn_limit)
        emitter.on("context.limit_reached", self._on_context_limit)

    def _on_turn_limit(self, _event: Event) -> None:
        self._turn_limit_hit = True

    def _on_context_limit(self, _event: Event) -> None:
        self._context_limit_hit = True

    def _read_line(self) -> str | None:
        """Read one input line, returning None on EOF / end of scripted input."""
        if self._input_iter is not None:
            try:
                return next(self._input_iter)
            except StopIteration:
                return None

        try:
            if self._input_fn is not None:
                return self._input_fn()
            return input("\n> ")
        except EOFError:
            return None

    def _run_prompt(self, task: str) -> int:
        """Execute one user prompt through the agent loop using shared history."""
        self._turn_limit_hit = False
        self._context_limit_hit = False
        self.state.in_prompt = True
        try:
            exit_code = run_loop(
                task=task,
                config=self._config,
                emitter=self._emitter,
                provider=self._provider,
                registry=self._registry,
                permission_checker=self._permission_checker,
                context_manager=self._context_manager,
                cancel_event=self._cancel_event,
                history=self.state.history,
            )
        finally:
            self.state.in_prompt = False

        self.state.prompts_completed += 1

        if exit_code == 0 and self._turn_limit_hit:
            self._output(
                "Turn limit reached for this prompt. Send another prompt to continue or /exit to quit."
            )
        elif exit_code == 1 or self._context_limit_hit:
            self._output(
                "Context limit reached for this prompt. Use /compact to summarize older turns, /clear to start fresh, or /exit to quit."
            )

        return exit_code

    def _handle_command(self, line: str) -> bool:
        """Execute a Task 4.5 slash command. Returns True if session should exit."""
        cmd = line.strip().split()[0].lower()

        if cmd == "/exit":
            return True

        if cmd == "/clear":
            self.state.history.clear()
            self._context_manager.clear_current_context()
            self._output(
                f"Context cleared (0.0%). Session totals kept: "
                f"{self._context_manager.session_input_tokens:,} in / "
                f"{self._context_manager.session_output_tokens:,} out tokens "
                f"across {self.state.prompts_completed} prompt(s)."
            )
            return False

        if cmd == "/context":
            pct = self._context_manager.context_pct()
            sin = self._context_manager.session_input_tokens
            sout = self._context_manager.session_output_tokens
            self._output(
                f"Context: {pct:.1f}% | Session totals: {sin:,} in / {sout:,} out tokens "
                f"| Messages: {len(self.state.history)}"
            )
            return False

        if cmd == "/compact":
            outcome, info = self._context_manager.compact(
                self.state.history, self._emitter, self._provider, turn=None
            )
            if outcome == "too_few_turns":
                self._output(
                    "Nothing to compact: conversation has too few turns to summarize."
                )
            elif outcome == "summarized":
                self._output(
                    f"Compacted context: {info['pct_before']:.1f}% -> {info['pct_after']:.1f}%."
                )
            elif outcome == "stop":
                self._output(
                    f"Context still above limit ({info['pct_after']:.1f}%) after compaction. Consider /clear."
                )
            else:
                self._output("Compaction failed; history kept unchanged.")
            return False

        self._output(
            f"Unknown command: {cmd}. Available commands: /compact, /clear, /context, /exit."
        )
        return False

    def run(self) -> int:
        """Run the interactive session until /exit, EOF, or fatal error."""
        self._emitter.emit(
            _make_event(
                "session.started",
                {
                    "model": self._config.model,
                    "working_dir": self._config.working_dir,
                },
            )
        )

        exit_code = 0
        try:
            if self._initial_task is not None and self._initial_task.strip():
                self._run_prompt(self._initial_task)

            while True:
                try:
                    raw = self._read_line()
                except KeyboardInterrupt:
                    exit_code = 130
                    break

                if raw is None:
                    break

                stripped = raw.strip()
                if not stripped:
                    continue

                if stripped.startswith("/"):
                    if self._handle_command(stripped):
                        break
                    continue

                self._run_prompt(stripped)
        finally:
            self._emitter.emit(
                _make_event(
                    "session.finished",
                    {
                        "prompts_completed": self.state.prompts_completed,
                        "session_input_tokens": self._context_manager.session_input_tokens,
                        "session_output_tokens": self._context_manager.session_output_tokens,
                        "exit_code": exit_code,
                    },
                )
            )

        return exit_code


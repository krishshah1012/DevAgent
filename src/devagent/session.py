"""DevAgent — Interactive Session Runner.

Owns the multi-prompt REPL loop, session-scoped settings, two-stage Ctrl+C
state machine, and shared SessionState:
  • Runs an optional initial prompt from the CLI, then reads prompts line by line.
  • Shares a single History, ContextManager, and UsageTotals across prompts.
  • Handles all slash commands (/help, /model, /max-turns, /yes, /settings,
    /context, /compact, /clear, /exit) locally without calling the LLM.
  • Owns the session-wide SIGINT handler across idle, active, and cancelling states.
  • Supports offline testing via injected input_lines / input_fn, output_fn,
    clock, and force_exit_fn (NFR-TEST-04).
"""

from __future__ import annotations

import dataclasses
import os
import signal
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from devagent.config import validate_max_turns, validate_model
from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.loop import run_loop
from devagent.models import AgentState, Config, Event, SessionState
from devagent.permissions import PermissionChecker
from devagent.provider import FatalProviderError, InvalidApiKeyError
from devagent.registry import ToolRegistry

_IDLE_EXIT_WINDOW_SECONDS = 3.0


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
        display: Any = None,
        force_exit_fn: Callable[[int], Any] | None = None,
        on_force_exit: Callable[[], None] | None = None,
        manage_sigint: bool = True,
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
        self._external_cancel_event = cancel_event
        self._active_cancel_event = (
            cancel_event if cancel_event is not None else threading.Event()
        )
        self._display = (
            display
            if display is not None
            else getattr(permission_checker.approval_gate, "__self__", None)
        )
        self._force_exit_fn = force_exit_fn if force_exit_fn is not None else os._exit
        self._on_force_exit = on_force_exit
        self._manage_sigint = manage_sigint

        self.state = SessionState(config=config)
        self._active_agent_state: AgentState | None = None
        self._turn_limit_hit = False
        self._context_limit_hit = False

        emitter.on("loop.turn_limit_reached", self._on_turn_limit)
        emitter.on("context.limit_reached", self._on_context_limit)

        # Wire approval Ctrl+C to active prompt cancellation (FR-CLI-03)
        set_handler = getattr(self._display, "set_interrupt_handler", None)
        if callable(set_handler):
            set_handler(self._trigger_active_cancel)

    def _on_turn_limit(self, _event: Event) -> None:
        self._turn_limit_hit = True

    def _on_context_limit(self, _event: Event) -> None:
        self._context_limit_hit = True

    def _apply_config(self, new_config: Config) -> None:
        """Update session config and refresh components that read config fields."""
        self.state.config = new_config
        self._config = new_config
        for component in (self._provider, self._context_manager):
            update_fn = getattr(component, "update_config", None)
            if callable(update_fn):
                update_fn(new_config)

    def _trigger_active_cancel(self) -> None:
        """Mark active prompt as cancelling/interrupted and notify sub-agents."""
        if self._active_agent_state is not None:
            self._active_agent_state.cancelling = True
            self._active_agent_state.interrupted = True
        self._active_cancel_event.set()

    def _is_in_approval(self) -> bool:
        return bool(
            self._display is not None
            and getattr(self._display, "in_approval", False)
        )

    def _sigint_handler(self, signum: int, frame: Any) -> None:
        """Session-wide two-stage SIGINT handler across idle, active, and cancelling states."""
        if self.state.in_prompt:
            agent_state = self._active_agent_state
            if agent_state is not None and agent_state.cancelling:
                # 2nd Ctrl+C while cancellation teardown is still running -> force exit 130
                if self._on_force_exit is not None:
                    try:
                        self._on_force_exit()
                    except Exception:
                        pass
                self._force_exit_fn(130)
                return

            self._trigger_active_cancel()
            # Unblock input() immediately when SIGINT arrives during approval_prompt
            if self._is_in_approval():
                raise KeyboardInterrupt
            return

        # Idle prompt: raise KeyboardInterrupt so input() wakes up on POSIX and Windows
        raise KeyboardInterrupt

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
        self.state.idle_ctrl_c_at = None
        self._turn_limit_hit = False
        self._context_limit_hit = False

        if self._external_cancel_event is None:
            self._active_cancel_event = threading.Event()
        agent_state = AgentState()
        self._active_agent_state = agent_state
        self.state.in_prompt = True

        try:
            exit_code = run_loop(
                task=task,
                config=self.state.config,
                emitter=self._emitter,
                provider=self._provider,
                registry=self._registry,
                permission_checker=self._permission_checker,
                context_manager=self._context_manager,
                cancel_event=self._active_cancel_event,
                history=self.state.history,
                state=agent_state,
                manage_sigint=False,
            )
        except InvalidApiKeyError:
            # 401 cannot be fixed inside the session — propagate to CLI exit 1
            raise
        except FatalProviderError as exc:
            # Persistent non-401 API error: keep session open; pop unanswered prompt message
            # so a retry does not duplicate it, while preserving valid mid-prompt turns.
            if (
                self.state.history
                and self.state.history[-1].role == "user"
                and self.state.history[-1].content == task
            ):
                self.state.history.pop()
            self.state.prompts_completed += 1
            self._output(
                f"API request failed for model '{self.state.config.model}': {exc}. "
                f"Current prompt stopped and session remains open; "
                f"check /model or retry your prompt."
            )
            return 1
        finally:
            agent_state.cancelling = False
            self._active_agent_state = None
            self.state.in_prompt = False
            # Active prompt cancellation must not count as 1st idle Ctrl+C press
            self.state.idle_ctrl_c_at = None
            if self._external_cancel_event is not None and agent_state.interrupted:
                self._active_cancel_event.clear()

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

    def _cmd_model(self, arg: str) -> None:
        if not arg:
            self._output(f"Active model: {self.state.config.model}")
            return
        model_arg = "" if arg in ('""', "''") else arg
        try:
            new_model = validate_model(model_arg)
        except ValueError as exc:
            self._output(f"Invalid model: {exc} Keeping model='{self.state.config.model}'.")
            return
        self._apply_config(dataclasses.replace(self.state.config, model=new_model))
        self._output(
            f"Model set to '{new_model}' for this session (applies from the next prompt)."
        )

    def _cmd_max_turns(self, arg: str) -> None:
        if not arg:
            self._output(f"Active max_turns: {self.state.config.max_turns}")
            return
        try:
            parsed: Any = int(arg)
        except ValueError:
            parsed = arg
        try:
            new_max = validate_max_turns(parsed)
        except ValueError as exc:
            self._output(
                f"Invalid max_turns: {exc} Keeping max_turns={self.state.config.max_turns}."
            )
            return
        self._apply_config(dataclasses.replace(self.state.config, max_turns=new_max))
        self._output(
            f"max_turns set to {new_max} for this session (applies from the next prompt)."
        )

    def _cmd_yes(self, arg: str) -> None:
        if not arg:
            state_str = "on" if self.state.config.skip_approval else "off"
            self._output(f"Skip-approval mode is currently {state_str}.")
            return
        mode = arg.lower()
        if mode == "on":
            self._apply_config(dataclasses.replace(self.state.config, skip_approval=True))
            self._output(
                "Warning: skip-approval mode is ON for this session (applies from the next prompt). "
                "Interactive tool approvals are disabled; never-allowed rules (sudo, shell_blocklist) "
                "and the working-directory boundary still apply."
            )
        elif mode == "off":
            self._apply_config(dataclasses.replace(self.state.config, skip_approval=False))
            self._output(
                "Skip-approval mode is OFF for this session (applies from the next prompt)."
            )
        else:
            self._output(
                f"Invalid /yes option '{arg}'. Use '/yes on', '/yes off', or bare '/yes'."
            )

    def _cmd_settings(self) -> None:
        cfg = self.state.config
        self._output(
            "Effective session settings:\n"
            f"  model                      : {cfg.model}\n"
            f"  max_turns                  : {cfg.max_turns}\n"
            f"  skip_approval              : {cfg.skip_approval}\n"
            f"  approval_required          : {list(cfg.approval_required)}\n"
            f"  context_window             : {cfg.context_window}\n"
            f"  max_output_tokens_reserved : {cfg.max_output_tokens_reserved}\n"
            f"  context_warn_pct           : {cfg.context_warn_pct}\n"
            f"  context_stop_pct           : {cfg.context_stop_pct}\n"
            f"  tool_output_cap_chars      : {cfg.tool_output_cap_chars}\n"
            f"  shell_output_cap_bytes     : {cfg.shell_output_cap_bytes}\n"
            f"  shell_timeout_seconds      : {cfg.shell_timeout_seconds}\n"
            f"  summarization_keep_turns   : {cfg.summarization_keep_turns}\n"
            f"  max_subagent_concurrency   : {cfg.max_subagent_concurrency}\n"
            f"  log_file                   : {cfg.log_file}\n"
            f"  shell_blocklist            : {list(cfg.shell_blocklist)}\n"
            f"  working_dir                : {cfg.working_dir}"
        )

    def _cmd_help(self) -> None:
        self._output(
            "Available slash commands:\n"
            "  /help              Show this help message\n"
            "  /model [<name>]    Show or change active model for this session\n"
            "  /max-turns [<n>]   Show or change per-prompt turn limit\n"
            "  /yes [on|off]      Show or toggle skip-approval mode\n"
            "  /settings          Show all active session settings\n"
            "  /context           Show context usage and cumulative token totals\n"
            "  /compact           Summarize older conversation turns now\n"
            "  /clear             Clear history and reset context usage to 0.0%\n"
            "  /exit              Exit the session"
        )

    def _handle_command(self, line: str) -> bool:
        """Execute a slash command locally. Returns True if session should exit."""
        stripped = line.strip()
        cmd = stripped.split()[0].lower()
        arg = stripped[len(cmd):].strip()

        if cmd == "/exit":
            return True
        if cmd == "/help":
            self._cmd_help()
            return False
        if cmd == "/model":
            self._cmd_model(arg)
            return False
        if cmd == "/max-turns":
            self._cmd_max_turns(arg)
            return False
        if cmd == "/yes":
            self._cmd_yes(arg)
            return False
        if cmd == "/settings":
            self._cmd_settings()
            return False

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
            f"Unknown command: {cmd}. Type /help to list available commands."
        )
        return False

    def _print_quit_summary(self) -> None:
        """Print concise end-of-session summary on normal quit (FR-SESS-09)."""
        pct = self._context_manager.context_pct()
        sin = self._context_manager.session_input_tokens
        sout = self._context_manager.session_output_tokens
        self._output(
            f"\nSession ended | Prompts: {self.state.prompts_completed} | "
            f"Tokens: {sin:,} in / {sout:,} out | Final context: {pct:.1f}%"
        )

    def run(self) -> int:
        """Run the interactive session until /exit, Ctrl+D, double Ctrl+C, or fatal error."""
        self._emitter.emit(
            _make_event(
                "session.started",
                {
                    "model": self.state.config.model,
                    "working_dir": self.state.config.working_dir,
                },
            )
        )

        prev_sigint: Any = None
        sigint_installed = False
        if self._manage_sigint:
            try:
                prev_sigint = signal.getsignal(signal.SIGINT)
                signal.signal(signal.SIGINT, self._sigint_handler)
                sigint_installed = True
            except (OSError, ValueError):
                pass

        exit_code = 1
        normal_quit = False
        try:
            if self._initial_task is not None and self._initial_task.strip():
                self._run_prompt(self._initial_task)

            while True:
                try:
                    raw = self._read_line()
                except KeyboardInterrupt:
                    now = self._clock()
                    if (
                        self.state.idle_ctrl_c_at is not None
                        and (now - self.state.idle_ctrl_c_at) <= _IDLE_EXIT_WINDOW_SECONDS
                    ):
                        normal_quit = True
                        break
                    self.state.idle_ctrl_c_at = now
                    self._output("Press Ctrl+C again to exit")
                    continue

                if raw is None:
                    normal_quit = True
                    break

                stripped = raw.strip()
                if not stripped:
                    continue

                # Any non-empty input resets the idle Ctrl+C hint (FR-SESS-06)
                self.state.idle_ctrl_c_at = None

                if stripped.startswith("/"):
                    if self._handle_command(stripped):
                        normal_quit = True
                        break
                    continue

                self._run_prompt(stripped)
            exit_code = 0
        finally:
            if sigint_installed and prev_sigint is not None:
                try:
                    signal.signal(signal.SIGINT, prev_sigint)
                except (OSError, ValueError):
                    pass

            if normal_quit:
                self._print_quit_summary()

            self._emitter.emit(
                _make_event(
                    "session.finished",
                    {
                        "prompts_completed": self.state.prompts_completed,
                        "session_input_tokens": self._context_manager.session_input_tokens,
                        "session_output_tokens": self._context_manager.session_output_tokens,
                        "context_pct": self._context_manager.context_pct(),
                        "exit_code": exit_code,
                    },
                )
            )

        return exit_code

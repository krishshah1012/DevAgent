"""DevAgent — Display Listener.

Renders human-readable output to stdout for each event the loop emits.
This listener does NO I/O other than printing; it must NOT control the loop
or write to the log file (FR-LOOP-07, architecture component table).

Task 1: minimal display only.
Task 2: adds approval prompt (FR-CLI-03, NFR-USE-02) and approval events display.
Task 3: replaces placeholder context line with real numbers.
Task 5: adds subagent events, full final summary, all shutdown paths.
"""

from __future__ import annotations

from typing import Any, Callable

from devagent.models import Config, Event


class DisplayListener:
    """Prints turn progress, tool activity, approval prompts, and a final summary.

    Register handle() with the EventEmitter for observer events.
    Wire approval_prompt() to PermissionChecker.approval_gate for approval decisions.
    """

    def __init__(
        self,
        input_fn: Callable[[str], str] | None = None,
        on_interrupt: Callable[[], None] | None = None,
    ) -> None:
        # Store last api_response payload and turn so final-summary events can read them
        self._last_api_response: dict = {}
        self._last_turn: int = 0
        self._input_fn = input_fn
        self._on_interrupt = on_interrupt
        self.in_approval: bool = False

    def set_interrupt_handler(self, handler: Callable[[], None] | None) -> None:
        """Register a callback invoked when Ctrl+C interrupts approval_prompt."""
        self._on_interrupt = handler

    def stop(self) -> None:
        """Stop any active terminal display (no-op placeholder until Task 5 rich Live)."""
        return None

    def handle(self, event: Event) -> None:
        """Dispatch to the appropriate render method by event name."""
        name = event.name
        p = event.payload

        if name == "loop.turn_started":
            self._last_turn = p.get("turn", self._last_turn)
            print(f"\n── Turn {p['turn']} ──────────────────────────────────────")

        elif name == "loop.api_response":
            self._last_api_response = p
            ctx = p.get("context_pct", 0.0)
            sin = p.get("session_input_tokens", 0)
            sout = p.get("session_output_tokens", 0)
            print(f"Context: {ctx:.1f}% | Session: {sin:,} in / {sout:,} out tokens")

        elif name == "tool.approval_requested":
            # Already handled via approval_prompt() — no duplicate print here
            pass

        elif name == "tool.approved":
            print(f"  ✔ Approved: {p['tool_name']}")

        elif name == "tool.started":
            print(f"  → Calling tool: {p['tool_name']}")

        elif name == "tool.finished":
            summary = p.get("result_summary", "")
            short = summary[:120].replace("\n", " ")
            print(f"  ✓ {p['tool_name']} completed: {short!r}")

        elif name == "tool.error":
            print(f"  ✗ {p['tool_name']} error: {p['error'][:200]}")

        elif name == "tool.denied":
            print(f"  ✗ {p['tool_name']} denied: {p['reason'][:200]}")

        elif name == "loop.finished":
            msg = p.get("final_message", "")
            if msg:
                print(f"\nAgent: {msg}")
            self._print_final_summary(
                reason="Task complete",
                turn=p.get("turn", 0),
            )

        elif name == "loop.turn_limit_reached":
            self._print_final_summary(
                reason="Turn limit reached",
                turn=p.get("turn", 0),
            )

        elif name == "loop.interrupted":
            print("\nInterrupted. Stopping after current operation.")
            self._print_final_summary(
                reason="Interrupted by user",
                turn=p.get("turn", 0),
            )

        elif name == "context.warn":
            pct = p.get("context_pct", 0.0)
            threshold = p.get("threshold", 0.0)
            if p.get("post_summarization"):
                print(
                    f"\n⚠  Context still at {pct:.1f}% after summarisation "
                    f"(warn threshold: {threshold:.1f}%) — proceeding without re-summarising."
                )
            else:
                print(
                    f"\n⚠  Context at {pct:.1f}% (warn threshold: {threshold:.1f}%) "
                    "— summarising…"
                )

        elif name == "context.summarizing":
            print("   Summarising conversation history…")

        elif name == "context.summarized":
            removed = p.get("messages_removed", 0)
            tokens = p.get("summary_length_tokens", 0)
            pct_before = p.get("pct_before", 0.0)
            pct_after = p.get("pct_after", 0.0)
            print(
                f"   Summarised: removed {removed} messages, ~{tokens} token summary "
                f"({pct_before:.1f}% -> {pct_after:.1f}%)."
            )

        elif name == "context.limit_reached":
            pct = p.get("context_pct", 0.0)
            reason = p.get("reason")
            if reason:
                print(f"\n✗ Context limit reached: {reason}")
            else:
                print(
                    f"\n✗ Context limit reached ({pct:.1f}%). "
                    "Agent stopping without further API calls."
                )
            self._print_final_summary(
                reason="Context limit reached",
                turn=event.turn if event.turn is not None else self._last_turn,
            )

    def approval_prompt(self, tool_name: str, args: dict[str, Any], config: Config) -> bool:
        """Synchronous approval prompt for requires-approval tools (FR-CLI-03, NFR-USE-02).

        Registered as the approval_gate on PermissionChecker.
        Returns True (approved) or False (denied).
        KeyboardInterrupt is treated as a denial (FR-CLI-03).
        """
        print(f"\n┌─ Approval required ──────────────────────────────────────")
        print(f"│  Tool   : {tool_name}")

        for k, v in args.items():
            if tool_name == "write_file" and k == "content":
                # For write_file, show first 20 lines of content (NFR-USE-02, FR-CLI-03)
                lines = str(v).splitlines()
                preview = "\n│    ".join(lines[:20])
                print(f"│  {k}  (first 20 lines):\n│    {preview}")
                if len(lines) > 20:
                    print(f"│    … ({len(lines) - 20} more lines not shown)")
            else:
                print(f"│  {k}: {v}")

        print("└──────────────────────────────────────────────────────────")

        self.in_approval = True
        try:
            prompt_fn = self._input_fn if self._input_fn is not None else input
            answer = prompt_fn("  Approve? [y/N]: ").strip().lower()
        except KeyboardInterrupt:
            print("\n  (Ctrl+C — cancelling prompt)")
            if self._on_interrupt is not None:
                self._on_interrupt()
            return False
        except EOFError:
            print("\n  (EOF — treating as denial)")
            return False
        finally:
            self.in_approval = False

        return answer == "y"

    def _print_final_summary(self, reason: str, turn: int) -> None:
        """Print the stop-reason block with token and context fields.

        Task 1: shows reason and turn count; token fields are 0 until Task 3.
        Task 5: fills in all 5 fields with real values.
        """
        p = self._last_api_response
        ctx = p.get("context_pct", 0.0)
        sin = p.get("session_input_tokens", 0)
        sout = p.get("session_output_tokens", 0)

        print("\n" + "═" * 50)
        print(f"Stop reason : {reason}")
        print(f"Turns       : {turn}")
        print(f"Input tokens: {sin:,}")
        print(f"Output tokens: {sout:,}")
        print(f"Context     : {ctx:.1f}%")
        print("═" * 50)

    def print_fatal(self, reason: str) -> None:
        """Display a fatal-error message before the CLI exits with code 1."""
        print(f"\n[devagent] Fatal error: {reason}", flush=True)
        print("[devagent] The agent is stopping.  No further API calls will be made.")
        self._print_final_summary(reason=f"Fatal error: {reason}", turn=0)

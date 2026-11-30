"""DevAgent — Display Listener (Task 1 minimal implementation).

Renders human-readable output to stdout for each event the loop emits.
This listener does NO I/O other than printing; it must NOT control the loop
or write to the log file (FR-LOOP-07, architecture component table).

Task 1: minimal display only.
Task 2: adds the approval prompt.
Task 3: replaces placeholder context line with real numbers.
Task 5: adds subagent events, full final summary, all shutdown paths.
"""

from __future__ import annotations

from devagent.models import Config, Event


class DisplayListener:
    """Prints turn progress, tool activity, and a final summary.

    Register handle() with the EventEmitter for each event name you need.
    The approval_prompt method is wired separately to PermissionChecker
    in Task 2; it is defined here as a placeholder.
    """

    def __init__(self) -> None:
        # Store last api_response payload so final-summary events can read it
        self._last_api_response: dict = {}

    def handle(self, event: Event) -> None:
        """Dispatch to the appropriate render method by event name."""
        name = event.name
        p = event.payload

        if name == "loop.turn_started":
            print(f"\n── Turn {p['turn']} ──────────────────────────────────────")

        elif name == "loop.api_response":
            self._last_api_response = p
            # Task 1: placeholder context line; Task 3 replaces with real numbers
            ctx = p.get("context_pct", 0.0)
            sin = p.get("session_input_tokens", 0)
            sout = p.get("session_output_tokens", 0)
            print(f"Context: {ctx:.1f}% | Session: {sin:,} in / {sout:,} out tokens")

            # Print any text the model returned
            # (content is not in the payload; we capture it via tool.started/finished)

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

    def _print_final_summary(self, reason: str, turn: int) -> None:
        """Print the stop-reason block.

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


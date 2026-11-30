"""DevAgent — Context Manager (Task 1 stub).

This module defines the full public interface of the Context Manager so the
Agent Loop and all later tasks can call it without changing call sites.

Task 1: all methods are no-ops or return zero values.
Task 3: fills in the real implementations.
"""

from __future__ import annotations

from typing import Any

from devagent.models import Config, UsageTotals


class ContextManager:
    """Tracks token usage, computes context percentage, and manages summarisation.

    Owned by one loop instance.  Not thread-safe; only the parent loop
    thread calls these methods (architecture §5).
    """

    def __init__(self, config: Config) -> None:
        """Initialise with config.  Real implementation used in Task 3."""
        self._config = config
        self.totals = UsageTotals()
        # Last response's token counts — used for pre-call estimates (FR-CTX-03)
        self._last_input: int = 0
        self._last_output: int = 0
        self._last_cache_read: int = 0

    # ── Methods called by the loop ─────────────────────────────────────────

    def record(
        self,
        input_tokens: int,
        output_tokens: int,
        cache_read_input_tokens: int,
    ) -> None:
        """Update running totals after a model response (FR-CTX-01, FR-CTX-02).

        Adds all three token counts to the session input total (cache reads are
        billed as input) and output_tokens to the output total.  Stores the
        per-call counts for context_pct() and the pre-call estimate.

        Task 1: minimal implementation — accumulates totals and computes pct.
        Task 3: pre-call estimate and summarisation hook added here.
        """
        # All three count toward context window consumption
        self._last_input = input_tokens
        self._last_output = output_tokens
        self._last_cache_read = cache_read_input_tokens

        # Accumulate session totals (FR-CTX-01)
        self.totals.input_tokens += input_tokens + cache_read_input_tokens
        self.totals.output_tokens += output_tokens

    def context_pct(self) -> float:
        """Return the most recently computed context percentage (FR-CTX-01).

        Uses the last recorded per-call token counts.
        Returns 0.0 until the first record() call.
        Task 3: same formula; pre-call estimate uses a separate path.
        """
        usable = self._config.context_window - self._config.max_output_tokens_reserved
        if usable <= 0:
            return 0.0
        consumed = self._last_input + self._last_cache_read + self._last_output
        return consumed / usable * 100.0

    def pre_call_check(
        self,
        history: list[Any],
        new_tool_result_chars: int,
        emitter: Any,
        provider: Any,
    ) -> str:
        """Check context before the next API call; trigger summarisation if needed.

        Returns "proceed" or "stop" (FR-CTX-05, FR-CTX-08).
        Task 1 stub: always returns "proceed".
        Task 3: runs the full check and may summarise.
        """
        return "proceed"

    def add_subagent_tokens(self, input_tokens: int, output_tokens: int) -> None:
        """Add a completed sub-agent's token counts to the session totals (FR-SUB-09).

        Task 1 stub: no-op.
        Task 3 / Task 4: adds to UsageTotals.
        """
        # Stub — Task 4 wires this after sub-agents finish

    # ── Convenience properties for event payloads ──────────────────────────

    @property
    def session_input_tokens(self) -> int:
        """Cumulative input tokens including sub-agents (Task 1 stub: 0)."""
        return self.totals.input_tokens

    @property
    def session_output_tokens(self) -> int:
        """Cumulative output tokens including sub-agents (Task 1 stub: 0)."""
        return self.totals.output_tokens


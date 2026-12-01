"""DevAgent — Context Manager (Task 3: token tracking and summarisation).

Tracks session token usage, computes context fill percentage, runs pre-call
safety estimates, and summarises old conversation turns when context approaches
the configured warn threshold (FR-CTX-01..08, architecture section 4.4).

Owned by one loop instance.  Not thread-safe; only the parent loop thread
reads and mutates these fields directly (architecture section 5).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from devagent.events import EventEmitter
from devagent.models import Config, Event, Message, UsageTotals
from devagent.prompts import SUMMARIZATION_PROMPT


def _now() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _message_chars(message: Message) -> int:
    """Estimate character length of one Message's content."""
    content = message.content
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, dict):
                if "text" in block:
                    total += len(str(block["text"]))
                elif "content" in block:
                    total += len(str(block["content"]))
                else:
                    total += len(str(block))
            else:
                total += len(str(block))
        return total
    return len(str(content))


def _estimate_history_tokens(history: list[Message]) -> int:
    """Approximate total tokens across history using chars // 4 (FR-CTX-03)."""
    return sum(_message_chars(m) for m in history) // 4


def _find_cut_index(history: list[Message], keep_turns: int) -> int:
    """Find the slice index separating old prefix from the newest keep_turns turns.

    Walks history backwards counting assistant turns so that an assistant
    message (with its tool_use blocks) and its following user message (with its
    matching tool_result blocks) always stay on the same side of the cut
    (FR-CTX-07, architecture section 4.4).

    Returns 0 if fewer than or equal to keep_turns complete turns exist, or if
    the resulting prefix has no user message to summarise.
    """
    if keep_turns <= 0:
        return len(history)

    turns_found = 0
    cut_idx = 0

    for i in range(len(history) - 1, -1, -1):
        if history[i].role == "assistant":
            turns_found += 1
            if turns_found == keep_turns:
                cut_idx = i
                break

    if turns_found < keep_turns or cut_idx == 0:
        return 0

    # Ensure prefix contains at least one user message so we never summarise an
    # isolated prior summary assistant message and violate API turn structure.
    if not any(m.role == "user" for m in history[:cut_idx]):
        return 0

    return cut_idx


def _extract_summary_text(content_blocks: list[Any]) -> str:
    """Join all text blocks returned by the summarisation call."""
    parts = [getattr(b, "text", "") for b in content_blocks if getattr(b, "text", "")]
    return "\n".join(parts).strip()


class ContextManager:
    """Tracks token usage, computes context percentage, and manages summarisation."""

    def __init__(self, config: Config) -> None:
        """Initialise with Config and zeroed UsageTotals."""
        self._config = config
        self.totals = UsageTotals()
        # Last response's token counts — used for context_pct() and pre-call estimates
        self._last_input: int = 0
        self._last_output: int = 0
        self._last_cache_read: int = 0
        self._last_summarize_failed: bool = False

    def update_config(self, config: Config) -> None:
        """Update active session config while keeping current fill and UsageTotals."""
        self._config = config

    def clear_current_context(self) -> None:
        """Reset current context fill to 0.0% after /clear, preserving UsageTotals."""
        self._last_input = 0
        self._last_output = 0
        self._last_cache_read = 0

    def _usable_window(self) -> int:
        """Return usable context tokens (total window minus reserved output)."""
        return self._config.context_window - self._config.max_output_tokens_reserved

    # ── Methods called by the loop ─────────────────────────────────────────

    def record(
        self,
        input_tokens: int,
        output_tokens: int,
        cache_read_input_tokens: int,
    ) -> None:
        """Update running totals after a model response (FR-CTX-01, FR-CTX-02)."""
        self._last_input = input_tokens
        self._last_output = output_tokens
        self._last_cache_read = cache_read_input_tokens

        # Cache reads count as billed input tokens for session totals (FR-CTX-02)
        self.totals.input_tokens += input_tokens + cache_read_input_tokens
        self.totals.output_tokens += output_tokens

    def context_pct(self) -> float:
        """Return the current context window fill percentage (FR-CTX-01, FR-CTX-02)."""
        usable = self._usable_window()
        if usable <= 0:
            return 0.0
        consumed = self._last_input + self._last_cache_read + self._last_output
        return consumed / usable * 100.0

    def estimate_tokens(
        self,
        new_tool_result_chars: int = 0,
        history: list[Message] | None = None,
    ) -> int:
        """Estimate tokens for the upcoming API call (FR-CTX-03, FR-EVENT-02)."""
        base = self._last_input + self._last_cache_read + self._last_output
        if base == 0 and history is not None:
            return _estimate_history_tokens(history)
        return base + (new_tool_result_chars // 4)

    def pre_call_check(
        self,
        history: list[Message],
        new_tool_result_chars: int,
        emitter: EventEmitter,
        provider: Any,
        turn: int | None = None,
    ) -> str:
        """Check context before the next API call; trigger summarisation if needed.

        Returns "proceed" or "stop" (FR-CTX-03, FR-CTX-05..08, architecture section 4.4).
        """
        usable = self._usable_window()
        if usable <= 0:
            return "proceed"

        actual_pct = self.context_pct()
        if actual_pct >= self._config.context_stop_pct:
            emitter.emit(
                Event(
                    name="context.limit_reached",
                    turn=turn,
                    timestamp=_now(),
                    payload={"context_pct": actual_pct},
                )
            )
            return "stop"

        est_tokens = self.estimate_tokens(new_tool_result_chars)
        estimate_pct = est_tokens / usable * 100.0
        trigger_pct = max(actual_pct, estimate_pct)

        if (
            actual_pct >= self._config.context_warn_pct
            or estimate_pct > self._config.context_warn_pct
        ):
            emitter.emit(
                Event(
                    name="context.warn",
                    turn=turn,
                    timestamp=_now(),
                    payload={
                        "context_pct": trigger_pct,
                        "threshold": self._config.context_warn_pct,
                    },
                )
            )
            return self._summarize(history, trigger_pct, emitter, provider, turn)

        return "proceed"

    def compact(
        self,
        history: list[Message],
        emitter: EventEmitter,
        provider: Any,
        turn: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Run history summarisation immediately (used by pre_call_check and /compact).

        Returns (outcome, info) where outcome is one of:
          "too_few_turns" - not enough turns to trim; zero API calls made
          "summarized"    - prefix replaced; info contains pct_before, pct_after
          "failed"        - summarisation call failed; history unchanged
          "stop"          - context_stop_pct reached/exceeded
        """
        cut_idx = _find_cut_index(history, self._config.summarization_keep_turns)
        if cut_idx == 0:
            return "too_few_turns", {}

        pct_before = self.context_pct()
        result = self._summarize(history, pct_before, emitter, provider, turn)
        if result == "stop":
            return "stop", {"pct_before": pct_before, "pct_after": self.context_pct()}
        if self._last_summarize_failed:
            return "failed", {"pct_before": pct_before, "pct_after": self.context_pct()}
        return "summarized", {"pct_before": pct_before, "pct_after": self.context_pct()}

    def _summarize(
        self,
        history: list[Message],
        pct_before: float,
        emitter: EventEmitter,
        provider: Any,
        turn: int | None,
    ) -> str:
        """Summarise older turns in place, preserving recent turns intact."""
        self._last_summarize_failed = False
        cut_idx = _find_cut_index(history, self._config.summarization_keep_turns)
        if cut_idx == 0:
            # Fewer than keep_turns turns exist — nothing older can be compressed.
            return "proceed"

        prefix = history[:cut_idx]
        tail = history[cut_idx:]

        emitter.emit(
            Event(
                name="context.summarizing",
                turn=turn,
                timestamp=_now(),
                payload={},
            )
        )

        summarization_messages = list(prefix) + [
            Message(
                role="user",
                content="Summarise the conversation above now.",
            )
        ]

        try:
            response = provider.complete(
                messages=summarization_messages,
                tool_schemas=[],
                system_prompt=SUMMARIZATION_PROMPT,
            )
            summary_text = _extract_summary_text(response.content_blocks)
            if not summary_text:
                raise ValueError("summarisation response contained no text")
        except Exception as exc:
            self._last_summarize_failed = True
            # Architecture section 4.4 / Decision 16: keep history unchanged on failure
            emitter.emit(
                Event(
                    name="tool.error",
                    turn=turn,
                    timestamp=_now(),
                    payload={
                        "tool_name": "context_summarization",
                        "error": f"Summarization failed ({exc}); keeping history unchanged.",
                    },
                )
            )
            if self.context_pct() >= self._config.context_stop_pct:
                emitter.emit(
                    Event(
                        name="context.limit_reached",
                        turn=turn,
                        timestamp=_now(),
                        payload={"context_pct": self.context_pct()},
                    )
                )
                return "stop"
            return "proceed"

        # Count summarisation call tokens in session totals without overwriting
        # parent prompt usage yet.
        self.totals.input_tokens += (
            response.input_tokens + response.cache_read_input_tokens
        )
        self.totals.output_tokens += response.output_tokens

        # Replace prefix with a single user summary message so history always
        # starts with role="user" and alternates roles cleanly for Anthropic APIs
        # (Decision 19: assistant-first history causes the model to disclaim its
        # own summary as having no user task).
        summary_msg = Message(
            role="user",
            content=f"[Conversation summary so far]\n{summary_text}",
        )
        history[:] = [summary_msg] + tail

        # Update stored token estimate so context_pct() reflects the compacted
        # history immediately before the next API call.
        self._last_input = _estimate_history_tokens(history)
        self._last_cache_read = 0
        self._last_output = 0
        pct_after = self.context_pct()

        emitter.emit(
            Event(
                name="context.summarized",
                turn=turn,
                timestamp=_now(),
                payload={
                    "messages_removed": cut_idx,
                    "summary_length_tokens": len(summary_text) // 4,
                    "pct_before": pct_before,
                    "pct_after": pct_after,
                },
            )
        )

        if pct_after >= self._config.context_stop_pct:
            emitter.emit(
                Event(
                    name="context.limit_reached",
                    turn=turn,
                    timestamp=_now(),
                    payload={"context_pct": pct_after},
                )
            )
            return "stop"

        if pct_after >= self._config.context_warn_pct:
            # Decision 15 / architecture section 4.4: proceed without re-summarising,
            # but emit a visible warning so the user knows context remains high.
            emitter.emit(
                Event(
                    name="context.warn",
                    turn=turn,
                    timestamp=_now(),
                    payload={
                        "context_pct": pct_after,
                        "threshold": self._config.context_warn_pct,
                        "post_summarization": True,
                    },
                )
            )

        return "proceed"

    def add_subagent_tokens(self, input_tokens: int, output_tokens: int) -> None:
        """Add a completed sub-agent's token counts to session totals (FR-SUB-09).

        Does not update context_pct or last-call counts because sub-agent history
        is isolated from the parent loop's context window.  Called from Task 4.
        """
        self.totals.input_tokens += input_tokens
        self.totals.output_tokens += output_tokens

    # ── Convenience properties for event payloads ──────────────────────────

    @property
    def session_input_tokens(self) -> int:
        """Cumulative input tokens (including cache reads and sub-agents)."""
        return self.totals.input_tokens

    @property
    def session_output_tokens(self) -> int:
        """Cumulative output tokens (including sub-agents)."""
        return self.totals.output_tokens

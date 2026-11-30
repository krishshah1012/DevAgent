"""DevAgent — Provider Wrapper.

Isolates all Anthropic SDK details so the loop never imports `anthropic`
directly (NFR-MAINT-02).  Retry logic lives here, not in the loop
(architecture section 8 decisions).

Both providers implement the same interface:
    complete(messages, tool_schemas, system_prompt) → ModelResponse

The MockProvider accepts a list of scripted ModelResponse objects and
returns them in order — it never makes network calls (NFR-TEST-01).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Protocol

import anthropic

from devagent.models import Config, Message, ModelResponse, ToolUseBlock

# ── Retry constants (NFR-REL-02, NFR-REL-03) ─────────────────────────────────

_MAX_ATTEMPTS = 3
_BACKOFF_SECONDS = [1, 2, 4]  # wait before attempt 2, 3, and after 3rd fail


class _FatalProviderError(RuntimeError):
    """Non-retryable error from the provider.  Caught by the Agent Loop."""
    pass


class PromptTooLongError(_FatalProviderError):
    """HTTP 400 caused by the prompt exceeding the model's context limit."""
    pass


# ── Provider protocol (NFR-MAINT-02) ─────────────────────────────────────────


class Provider(Protocol):
    """Interface that every provider must satisfy.

    The Agent Loop accepts any object matching this Protocol, so a mock
    can replace the real Anthropic client without changing any loop code.
    """

    def complete(
        self,
        messages: list[Message],
        tool_schemas: list[dict[str, Any]],
        system_prompt: str,
    ) -> ModelResponse:
        """Call the model and return a parsed response.  May raise _FatalProviderError."""
        ...


# ── Helpers ───────────────────────────────────────────────────────────────────


def _messages_to_api(messages: list[Message]) -> list[dict[str, Any]]:
    """Convert our Message objects to the dict format the Anthropic SDK expects."""
    result = []
    for m in messages:
        if isinstance(m.content, str):
            result.append({"role": m.role, "content": m.content})
        else:
            # content is already a list of content-block dicts
            result.append({"role": m.role, "content": m.content})
    return result


def _parse_response(raw: anthropic.types.Message) -> ModelResponse:
    """Convert an Anthropic SDK Message into our ModelResponse."""
    content_blocks = []
    for block in raw.content:
        if block.type == "text":
            content_blocks.append(block)
        elif block.type == "tool_use":
            # Wrap in our ToolUseBlock so callers don't import the SDK type
            content_blocks.append(
                ToolUseBlock(id=block.id, name=block.name, input=block.input)
            )

    usage = raw.usage
    return ModelResponse(
        content_blocks=content_blocks,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        # cache_read_input_tokens may be None in older SDK versions; default 0
        cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", None) or 0,
    )


# ── Real provider ─────────────────────────────────────────────────────────────


class AnthropicProvider:
    """Wraps the official Anthropic Python SDK.

    Retry policy (NFR-REL-02, NFR-REL-03, NFR-REL-04):
    - 5xx / network errors: exponential backoff (1 s, 2 s, 4 s), max 3 attempts.
    - HTTP 429 (rate limit): wait Retry-After header seconds if present, else
      apply the same backoff; counts as one attempt.
    - HTTP 401 (auth failure): raise fatal error immediately, no retry.
    - After 3 failures: raise fatal error.
    """

    def __init__(self, config: Config) -> None:
        """Create the SDK client.  api_key is read from config (already from env)."""
        self._config = config
        self._client = anthropic.Anthropic(api_key=config.api_key)

    def complete(
        self,
        messages: list[Message],
        tool_schemas: list[dict[str, Any]],
        system_prompt: str,
    ) -> ModelResponse:
        """Make one API call with retries.  Raises _FatalProviderError on fatal failure."""
        api_messages = _messages_to_api(messages)
        last_error: Exception | None = None

        for attempt in range(_MAX_ATTEMPTS):
            try:
                raw = self._client.messages.create(
                    model=self._config.model,
                    max_tokens=self._config.max_output_tokens_reserved,
                    messages=api_messages,  # type: ignore[arg-type]
                    system=system_prompt,
                    tools=tool_schemas,  # type: ignore[arg-type]
                )
                return _parse_response(raw)

            except anthropic.AuthenticationError as exc:
                # 401 — never retry; API key is wrong or revoked (NFR-REL-04)
                raise _FatalProviderError(
                    f"Authentication failed: the ANTHROPIC_API_KEY was rejected "
                    f"by the API (HTTP 401).  "
                    f"Check that the key is valid and try again.  "
                    f"Detail: {exc}"
                ) from exc

            except anthropic.BadRequestError as exc:
                # 400 — client request error; never retry (architecture section 5)
                msg_lower = str(exc).lower()
                if "prompt is too long" in msg_lower or "prompt too long" in msg_lower:
                    raise PromptTooLongError(
                        f"Prompt exceeded the model's context limit (HTTP 400): {exc}.  "
                        f"The agent will stop cleanly without making further API calls."
                    ) from exc
                raise _FatalProviderError(
                    f"API rejected the request (HTTP 400): {exc}.  "
                    f"The agent is stopping without retrying."
                ) from exc

            except anthropic.RateLimitError as exc:
                # 429 — respect Retry-After if present, else backoff (NFR-REL-03)
                last_error = exc
                wait = _retry_after_seconds(exc) or _BACKOFF_SECONDS[attempt]
                if attempt < _MAX_ATTEMPTS - 1:
                    time.sleep(wait)

            except anthropic.APIStatusError as exc:
                # Only 5xx server errors are transient; fail fast on any other 4xx
                if exc.status_code < 500:
                    raise _FatalProviderError(
                        f"API client error (HTTP {exc.status_code}): {exc}.  "
                        f"The agent is stopping without retrying."
                    ) from exc
                last_error = exc
                if attempt < _MAX_ATTEMPTS - 1:
                    time.sleep(_BACKOFF_SECONDS[attempt])

            except (anthropic.APIConnectionError, anthropic.APITimeoutError) as exc:
                # Network errors — retryable (NFR-REL-02)
                last_error = exc
                if attempt < _MAX_ATTEMPTS - 1:
                    time.sleep(_BACKOFF_SECONDS[attempt])

        # All attempts exhausted
        raise _FatalProviderError(
            f"API call failed after {_MAX_ATTEMPTS} consecutive attempts.  "
            f"The agent is stopping.  Last error: {last_error}"
        )


def _retry_after_seconds(exc: anthropic.RateLimitError) -> float | None:
    """Extract the Retry-After value (in seconds) from a 429 response header."""
    try:
        header = exc.response.headers.get("retry-after")
        if header is not None:
            return float(header)
    except Exception:
        pass
    return None


# ── Mock provider ─────────────────────────────────────────────────────────────


class MockProvider:
    """Returns scripted ModelResponse objects in sequence.

    Raises IndexError (or a custom message) if the script is exhausted.
    Used for all offline tests (NFR-TEST-01).
    """

    def __init__(self, responses: list[ModelResponse]) -> None:
        """responses: the ordered list to return, one per complete() call."""
        self._responses = list(responses)
        self._index = 0
        self._lock = threading.Lock()

    def complete(
        self,
        messages: list[Message],
        tool_schemas: list[dict[str, Any]],
        system_prompt: str,
    ) -> ModelResponse:
        """Return the next scripted response.  Raises if script is exhausted."""
        with self._lock:
            if self._index >= len(self._responses):
                raise _FatalProviderError(
                    f"MockProvider script exhausted after {self._index} calls."
                )
            response = self._responses[self._index]
            self._index += 1
            return response


# Re-export _FatalProviderError so the loop can catch it without importing provider internals
FatalProviderError = _FatalProviderError


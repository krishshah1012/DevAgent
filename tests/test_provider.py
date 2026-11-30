"""Tests — Provider (MockProvider and AnthropicProvider retry logic)."""

from __future__ import annotations

from devagent.models import Message, ModelResponse, ToolUseBlock
from devagent.provider import FatalProviderError, MockProvider


def _msg(role: str = "user", content: str = "hi") -> Message:
    return Message(role=role, content=content)


def _text_response(text: str = "done") -> ModelResponse:
    """Create a ModelResponse with no tool calls (simulates model finishing)."""

    class _FakeTextBlock:
        type = "text"

        def __init__(self, t: str) -> None:
            self.text = t

    return ModelResponse(
        content_blocks=[_FakeTextBlock(text)],
        input_tokens=10,
        output_tokens=5,
        cache_read_input_tokens=0,
    )


def _tool_response(tool_name: str, tool_id: str = "t1", input: dict | None = None) -> ModelResponse:
    """Create a ModelResponse with one tool-use block."""
    return ModelResponse(
        content_blocks=[
            ToolUseBlock(id=tool_id, name=tool_name, input=input or {})
        ],
        input_tokens=20,
        output_tokens=8,
    )


class TestMockProvider:
    def test_returns_responses_in_order(self):
        r1 = _text_response("first")
        r2 = _text_response("second")
        provider = MockProvider([r1, r2])
        assert provider.complete([], [], "") is r1
        assert provider.complete([], [], "") is r2

    def test_raises_when_script_exhausted(self):
        provider = MockProvider([_text_response()])
        provider.complete([], [], "")  # consume the one response
        try:
            provider.complete([], [], "")
            assert False, "Should have raised"
        except FatalProviderError:
            pass

    def test_accepts_messages_and_schemas(self):
        provider = MockProvider([_text_response()])
        messages = [_msg("user", "hello")]
        schemas = [{"name": "read_file"}]
        result = provider.complete(messages, schemas, "system prompt")
        assert isinstance(result, ModelResponse)

    def test_tool_response_contains_tool_use_block(self):
        provider = MockProvider([_tool_response("read_file", "id1", {"path": "/tmp/f"})])
        resp = provider.complete([], [], "")
        assert len(resp.content_blocks) == 1
        block = resp.content_blocks[0]
        assert isinstance(block, ToolUseBlock)
        assert block.name == "read_file"
        assert block.input == {"path": "/tmp/f"}

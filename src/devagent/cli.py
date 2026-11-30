"""DevAgent — CLI entry point.

Parses CLI arguments, loads config, wires all components, runs the loop,
and exits with the correct code (FR-CLI-01, FR-CLI-04, FR-CLI-06).

Nothing in this module contains business logic — it is a thin wiring layer.
"""

from __future__ import annotations

import argparse
import sys

from devagent.config import load_config
from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.listeners.display import DisplayListener
from devagent.listeners.logger import LoggerListener
from devagent.loop import run_loop
from devagent.permissions import PermissionChecker
from devagent.provider import AnthropicProvider, FatalProviderError, MockProvider
from devagent.registry import ToolEntry, ToolRegistry
from devagent.tools.read_file import READ_FILE_SCHEMA, read_file


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="devagent",
        description="A minimal terminal coding agent.",
    )
    parser.add_argument("task", help="Natural-language task description.")
    parser.add_argument("--model", metavar="NAME", help="Override model name.")
    parser.add_argument("--max-turns", type=int, metavar="N", help="Override turn limit.")
    parser.add_argument("--yes", action="store_true", help="Skip approval prompts.")
    parser.add_argument("--config", metavar="PATH", help="Path to config file.")
    # --dry-run: use mock provider (development convenience; not in requirements)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Use a mock provider (no API calls, exits after 1 turn).",
    )
    return parser


def _build_registry(config: ...) -> ToolRegistry:  # type: ignore[valid-type]
    """Create the tool registry and register all Task-1 tools."""
    registry = ToolRegistry()
    registry.register(
        ToolEntry(
            name="read_file",
            function=read_file,
            approval_category="auto",
            path_arg_names=["path"],
            json_schema=READ_FILE_SCHEMA,
        )
    )
    return registry


def main() -> None:
    """CLI entry point.  Wires components and runs the agent loop."""
    parser = _build_parser()
    args = parser.parse_args()

    # Load config (exits 1 on any validation or missing-key error)
    config = load_config(
        config_path=args.config,
        model=args.model,
        max_turns=args.max_turns,
        skip_approval=args.yes,
    )

    # Event emitter
    emitter = EventEmitter()

    # Display listener
    display = DisplayListener()
    for event_name in [
        "loop.started",
        "loop.turn_started",
        "loop.api_response",
        "tool.started",
        "tool.finished",
        "tool.error",
        "tool.denied",
        "loop.finished",
        "loop.turn_limit_reached",
        "loop.interrupted",
        "context.warn",
        "context.summarizing",
        "context.summarized",
        "context.limit_reached",
        "subagent.started",
        "subagent.finished",
        "subagent.failed",
    ]:
        emitter.on(event_name, display.handle)

    # Logger listener
    logger = LoggerListener(config)
    for event_name in [
        "loop.started",
        "loop.turn_started",
        "loop.api_request",
        "loop.api_response",
        "tool.approval_requested",
        "tool.approved",
        "tool.denied",
        "tool.started",
        "tool.finished",
        "tool.error",
        "context.warn",
        "context.summarizing",
        "context.summarized",
        "context.limit_reached",
        "loop.turn_limit_reached",
        "loop.interrupted",
        "loop.finished",
        "subagent.started",
        "subagent.finished",
        "subagent.failed",
    ]:
        emitter.on(event_name, logger.handle)

    # Provider
    if args.dry_run:
        # Mock: returns one "done" response with no tool calls
        from devagent.models import ModelResponse
        from devagent.provider import MockProvider
        provider = MockProvider(
            [ModelResponse(content_blocks=[], input_tokens=0, output_tokens=0)]
        )
    else:
        provider = AnthropicProvider(config)

    # Tool registry
    registry = _build_registry(config)

    # Permission checker stub
    permission_checker = PermissionChecker()
    # Task 2 wires the approval callable here

    # Context manager stub
    context_manager = ContextManager(config)

    # Run the loop
    exit_code = 1  # default to error; overwritten by run_loop
    try:
        exit_code = run_loop(
            task=args.task,
            config=config,
            emitter=emitter,
            provider=provider,
            registry=registry,
            permission_checker=permission_checker,
            context_manager=context_manager,
        )
    except FatalProviderError as exc:
        display.print_fatal(str(exc))
        exit_code = 1
    except Exception as exc:
        display.print_fatal(f"Unexpected error: {exc}")
        exit_code = 1
    finally:
        logger.close()

    sys.exit(exit_code)


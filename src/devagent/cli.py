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
from devagent.models import Config
from devagent.permissions import PermissionChecker
from devagent.provider import AnthropicProvider, FatalProviderError
from devagent.registry import ToolEntry, ToolRegistry
from devagent.session import Session
from devagent.tools.create_sub_agent import CREATE_SUB_AGENT_SCHEMA, create_sub_agent
from devagent.tools.list_directory import LIST_DIRECTORY_SCHEMA, list_directory
from devagent.tools.read_file import READ_FILE_SCHEMA, read_file
from devagent.tools.run_shell_command import RUN_SHELL_COMMAND_SCHEMA, run_shell_command
from devagent.tools.search_files import SEARCH_FILES_SCHEMA, search_files
from devagent.tools.write_file import WRITE_FILE_SCHEMA, write_file


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="devagent",
        description="A minimal terminal coding agent.",
    )
    parser.add_argument(
        "task",
        nargs="?",
        default=None,
        help="Optional initial task prompt; starts interactive session afterward.",
    )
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


def _build_registry(config: Config) -> ToolRegistry:
    """Create the tool registry and register all six tools (FR-TOOL-01, Task 4).

    Default classifications (FR-PERM-01):
      auto:     read_file, list_directory, search_files, create_sub_agent
      requires: write_file, run_shell_command
    Overridable via config.approval_required (FR-PERM-02).
    """
    registry = ToolRegistry()
    req = set(config.approval_required)

    def _cat(name: str) -> str:
        return "requires" if name in req else "auto"

    registry.register(ToolEntry(
        name="read_file",
        function=read_file,
        approval_category=_cat("read_file"),  # type: ignore[arg-type]
        path_arg_names=["path"],
        json_schema=READ_FILE_SCHEMA,
    ))
    registry.register(ToolEntry(
        name="write_file",
        function=write_file,
        approval_category=_cat("write_file"),  # type: ignore[arg-type]
        path_arg_names=["path"],
        json_schema=WRITE_FILE_SCHEMA,
    ))
    registry.register(ToolEntry(
        name="list_directory",
        function=list_directory,
        approval_category=_cat("list_directory"),  # type: ignore[arg-type]
        path_arg_names=["path"],
        json_schema=LIST_DIRECTORY_SCHEMA,
    ))
    registry.register(ToolEntry(
        name="search_files",
        function=search_files,
        approval_category=_cat("search_files"),  # type: ignore[arg-type]
        path_arg_names=["directory"],
        json_schema=SEARCH_FILES_SCHEMA,
    ))
    registry.register(ToolEntry(
        name="run_shell_command",
        function=run_shell_command,
        approval_category=_cat("run_shell_command"),  # type: ignore[arg-type]
        path_arg_names=[],
        json_schema=RUN_SHELL_COMMAND_SCHEMA,
    ))
    registry.register(ToolEntry(
        name="create_sub_agent",
        function=create_sub_agent,
        approval_category=_cat("create_sub_agent"),  # type: ignore[arg-type]
        path_arg_names=[],
        json_schema=CREATE_SUB_AGENT_SCHEMA,
    ))

    return registry


def main(argv: list[str] | None = None) -> None:
    """CLI entry point.  Wires components and runs the interactive session."""
    parser = _build_parser()
    args = parser.parse_args(argv)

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
        "session.started",
        "session.finished",
        "loop.started",
        "loop.turn_started",
        "loop.api_response",
        "loop.assistant_text",
        "tool.approval_requested",
        "tool.approved",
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
        "session.started",
        "session.finished",
        "loop.started",
        "loop.turn_started",
        "loop.api_request",
        "loop.api_response",
        "loop.assistant_text",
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

    # Permission checker — wire approval callable from display listener (Task 2)
    permission_checker = PermissionChecker()
    permission_checker.approval_gate = display.approval_prompt

    # Context manager
    context_manager = ContextManager(config)

    # Run the interactive session (FR-SESS-01)
    def _cleanup_on_force_exit() -> None:
        display.stop()
        logger.close()

    exit_code = 1  # default to error; overwritten by Session.run
    try:
        session = Session(
            config=config,
            provider=provider,
            emitter=emitter,
            registry=registry,
            permission_checker=permission_checker,
            context_manager=context_manager,
            initial_task=args.task,
            display=display,
            on_force_exit=_cleanup_on_force_exit,
        )
        exit_code = session.run()
    except FatalProviderError as exc:
        display.print_fatal(str(exc))
        exit_code = 1
    except Exception as exc:
        display.print_fatal(f"Unexpected error: {exc}")
        exit_code = 1
    finally:
        display.stop()
        logger.close()

    sys.exit(exit_code)


if __name__ == "__main__":
    main()

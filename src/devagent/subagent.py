"""DevAgent — Sub-agent Runner (Task 4).

Executes batches of read-only research sub-agents concurrently in worker
threads bounded by config.max_subagent_concurrency (FR-SUB-01..09,
architecture section 4.3, section 5).

Each worker runs a full Agent Loop with:
  • Its own empty History and its own ContextManager
  • A private EventEmitter (internal loop events stay isolated)
  • A read-only ToolRegistry (read_file, list_directory, search_files only)
  • Config with is_subagent=True (same model, working_dir, and thresholds)
"""

from __future__ import annotations

import concurrent.futures
import dataclasses
import threading
from datetime import datetime, timezone
from typing import Any

from devagent.context import ContextManager
from devagent.events import EventEmitter
from devagent.models import Config, Event, SubAgentResult
from devagent.permissions import PermissionChecker
from devagent.registry import ToolEntry, ToolRegistry
from devagent.tools.list_directory import LIST_DIRECTORY_SCHEMA, list_directory
from devagent.tools.read_file import READ_FILE_SCHEMA, read_file
from devagent.tools.search_files import SEARCH_FILES_SCHEMA, search_files


def _now() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _build_readonly_registry() -> ToolRegistry:
    """Create a read-only ToolRegistry for sub-agents (FR-SUB-02)."""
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
    registry.register(
        ToolEntry(
            name="list_directory",
            function=list_directory,
            approval_category="auto",
            path_arg_names=["path"],
            json_schema=LIST_DIRECTORY_SCHEMA,
        )
    )
    registry.register(
        ToolEntry(
            name="search_files",
            function=search_files,
            approval_category="auto",
            path_arg_names=["directory"],
            json_schema=SEARCH_FILES_SCHEMA,
        )
    )
    return registry


def _run_worker(
    agent_id: str,
    task: str,
    semaphore: threading.Semaphore,
    cancel_event: threading.Event,
    config: Config,
    provider: Any,
    parent_emitter: EventEmitter,
) -> tuple[SubAgentResult, int]:
    """Execute one sub-agent inside a semaphore slot and return (SubAgentResult, turns)."""
    # Import lazily to avoid circular import between loop.py and subagent.py
    from devagent.loop import run_loop

    semaphore.acquire()
    try:
        if cancel_event.is_set():
            err = "sub-agent cancelled by user (SIGINT)"
            parent_emitter.emit(
                Event(
                    name="subagent.failed",
                    turn=None,
                    timestamp=_now(),
                    payload={"agent_id": agent_id, "task": task, "error": err},
                )
            )
            return SubAgentResult("", 0, 0, error=err), 0

        parent_emitter.emit(
            Event(
                name="subagent.started",
                turn=None,
                timestamp=_now(),
                payload={"agent_id": agent_id, "task": task},
            )
        )

        # Share parent's model, thresholds, and working_dir (FR-SUB-07, FR-SUB-08),
        # mark is_subagent=True (FR-SUB-04), and keep read-only tools auto-approved.
        sub_config = dataclasses.replace(
            config, is_subagent=True, approval_required=()
        )
        sub_emitter = EventEmitter()
        sub_registry = _build_readonly_registry()
        sub_checker = PermissionChecker()
        sub_ctx = ContextManager(sub_config)

        outcome: dict[str, Any] = {
            "turns": 0,
            "final_answer": "",
            "status": None,
        }

        def _on_turn(ev: Event) -> None:
            outcome["turns"] = ev.payload.get("turn", outcome["turns"])

        def _on_finished(ev: Event) -> None:
            outcome["status"] = "finished"
            outcome["final_answer"] = ev.payload.get("final_message", "")
            outcome["turns"] = ev.payload.get("turn", outcome["turns"])

        def _on_turn_limit(ev: Event) -> None:
            outcome["status"] = "turn_limit"
            outcome["turns"] = ev.payload.get("turn", outcome["turns"])

        def _on_interrupted(ev: Event) -> None:
            outcome["status"] = "interrupted"
            outcome["turns"] = ev.payload.get("turn", outcome["turns"])

        def _on_context_limit(ev: Event) -> None:
            outcome["status"] = "context_limit"

        sub_emitter.on("loop.turn_started", _on_turn)
        sub_emitter.on("loop.finished", _on_finished)
        sub_emitter.on("loop.turn_limit_reached", _on_turn_limit)
        sub_emitter.on("loop.interrupted", _on_interrupted)
        sub_emitter.on("context.limit_reached", _on_context_limit)

        try:
            exit_code = run_loop(
                task=task,
                config=sub_config,
                emitter=sub_emitter,
                provider=provider,
                registry=sub_registry,
                permission_checker=sub_checker,
                context_manager=sub_ctx,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            err = f"sub-agent failed: {exc}"
            parent_emitter.emit(
                Event(
                    name="subagent.failed",
                    turn=None,
                    timestamp=_now(),
                    payload={"agent_id": agent_id, "task": task, "error": err},
                )
            )
            return (
                SubAgentResult(
                    final_answer="",
                    input_tokens=sub_ctx.session_input_tokens,
                    output_tokens=sub_ctx.session_output_tokens,
                    error=err,
                ),
                outcome["turns"],
            )

        in_tok = sub_ctx.session_input_tokens
        out_tok = sub_ctx.session_output_tokens
        turns = outcome["turns"]
        status = outcome["status"]

        if status == "finished" and exit_code == 0:
            answer = outcome["final_answer"]
            parent_emitter.emit(
                Event(
                    name="subagent.finished",
                    turn=None,
                    timestamp=_now(),
                    payload={"agent_id": agent_id, "task": task, "result": answer},
                )
            )
            return (
                SubAgentResult(
                    final_answer=answer,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    error=None,
                ),
                turns,
            )

        if status == "interrupted" or exit_code == 130:
            err = "sub-agent cancelled by user (SIGINT)"
        elif status == "turn_limit":
            err = "sub-agent exceeded turn limit"
        elif status == "context_limit" or exit_code == 1:
            err = "sub-agent reached context limit"
        else:
            err = f"sub-agent stopped unexpectedly (exit_code={exit_code})"

        parent_emitter.emit(
            Event(
                name="subagent.failed",
                turn=None,
                timestamp=_now(),
                payload={"agent_id": agent_id, "task": task, "error": err},
            )
        )
        return (
            SubAgentResult(
                final_answer="",
                input_tokens=in_tok,
                output_tokens=out_tok,
                error=err,
            ),
            turns,
        )
    finally:
        semaphore.release()


class SubAgentRunner:
    """Manages concurrent sub-agent execution and cancellation for one loop run."""

    def __init__(
        self,
        config: Config,
        provider: Any,
        emitter: EventEmitter,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self._config = config
        self._provider = provider
        self._emitter = emitter
        self._cancel_event = cancel_event if cancel_event is not None else threading.Event()
        self._semaphore = threading.Semaphore(config.max_subagent_concurrency)
        self._next_id = 0

    def cancel(self) -> None:
        """Signal all pending and running sub-agent workers to stop."""
        self._cancel_event.set()

    def run_batch_with_turns(self, tasks: list[str]) -> list[tuple[SubAgentResult, int]]:
        """Run all tasks concurrently (bounded by semaphore) and return (result, turns) in order."""
        if not tasks:
            return []

        agent_ids: list[str] = []
        for _ in tasks:
            self._next_id += 1
            agent_ids.append(f"subagent-{self._next_id}")

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            futures = [
                pool.submit(
                    _run_worker,
                    agent_id,
                    task,
                    self._semaphore,
                    self._cancel_event,
                    self._config,
                    self._provider,
                    self._emitter,
                )
                for agent_id, task in zip(agent_ids, tasks)
            ]
            return [fut.result() for fut in futures]


def run_subagents(
    tasks: list[str],
    config: Config,
    provider: Any,
    emitter: EventEmitter,
    cancel_event: threading.Event | None = None,
) -> list[SubAgentResult]:
    """Run a batch of sub-agent tasks concurrently and return SubAgentResults in order."""
    runner = SubAgentRunner(config, provider, emitter, cancel_event=cancel_event)
    return [result for result, _turns in runner.run_batch_with_turns(tasks)]


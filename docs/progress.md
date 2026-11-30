# DevAgent â€” Progress Tracker

## Status

| # | Task | Status | Date Finished |
|---|------|--------|---------------|
| 1 | Tracer Bullet: project setup, core loop, one tool, stubs | Done | 2026-11-30 |
| 2 | Remaining tools + full Permission & Approval | Not started | â€” |
| 3 | Context Manager (token tracking + summarization) | Not started | â€” |
| 4 | Sub-agents (runner, fan-out, cancellation) | Not started | â€” |
| 5 | Complete display (all events + final summary + shutdown paths) | Not started | â€” |
| 6 | Hardening (retries, edge cases, integration tests) | Not started | â€” |

## Current Position

- **Active task:** None â€” Task 1 is complete.
- **Next task:** Task 2 â€” Remaining tools + full Permission & Approval pipeline.

## Decision Log

1. 2026-11-30 | Task 1 | Decision: pyproject.toml uses `build-backend = "setuptools.build_meta"` | Reason: `setuptools.backends.legacy:build` does not exist in the installed setuptools version; `setuptools.build_meta` is the correct modern name | Alternative considered: hatchling
2. 2026-11-30 | Task 1 | Decision: `Config.approval_required` and `Config.shell_blocklist` stored as `tuple[str, ...]` | Reason: `Config` is `frozen=True`; plain `list` is not hashable and cannot be a field of a frozen dataclass | Alternative considered: `frozenset[str]`
3. 2026-11-30 | Task 1 | Decision: `FatalProviderError` is re-raised out of `run_loop()` to the CLI rather than caught inside the loop | Reason: the loop emits events only and does no I/O; the CLI is responsible for printing the fatal message and calling `sys.exit(1)` | Alternative considered: emit a `fatal_error` event inside the loop
4. 2026-11-30 | Task 1 | Decision: SIGINT test uses `signal.raise_signal(signal.SIGINT)` | Reason: `os.kill(os.getpid(), signal.SIGINT)` hangs inside pytest on Windows; `signal.raise_signal` is synchronous and cross-platform (Python 3.8+) | Alternative considered: skip test on Windows entirely
5. 2026-11-30 | Task 1 | Decision: `ToolResult` is a plain (non-frozen) dataclass | Reason: the agent loop stamps `tool_use_id` on the result after the tool returns; a frozen dataclass would require creating a new instance on every call | Alternative considered: pass `tool_use_id` as an argument to every tool function
6. 2026-11-30 | Task 1 | Decision: `Provider` defined as a `typing.Protocol` | Reason: allows both `AnthropicProvider` and `MockProvider` to implement `complete()` without inheriting from a common base class; keeps the mock entirely in the test/provider module | Alternative considered: abstract base class `ABC`

7. 2026-11-30 | Task 1 (bug fix post-completion) | Decision: implement `ContextManager.record()` and `context_pct()` now rather than waiting for Task 3 | Reason: `record()` was a no-op stub — the loop called it correctly but it never updated `UsageTotals` or stored last-call token counts, causing `session_input_tokens`, `session_output_tokens`, and `context_pct` to be 0 on every real run (FR-CTX-01, FR-CLI-02, FR-CLI-05). The real `Usage` object from the API contains `input_tokens`, `output_tokens`, `cache_read_input_tokens` — all non-zero; the stub was silently discarding them. Fix: `record()` now stores `_last_input/_last_output/_last_cache_read` and accumulates into `totals`; `context_pct()` computes `(input + cache_read + output) / (context_window − max_output_tokens_reserved) * 100`. Task 3 will add summarisation on top of this existing accumulation logic without changing the method signatures. | Alternative considered: add a separate `UsageAccumulator` class (rejected: unnecessary indirection)

8. 2026-11-30 | Task 1 (bug fix post-completion) | Decision: fix `loop.finished` display order — print model text reply before the summary box | Reason: `display.py` was printing `Agent: <text>` after `_print_final_summary()`, so the agent's answer appeared below the ══ box, violating FR-CLI-02 ("model's text reply shown with that turn"). Fix: in the `loop.finished` handler, `print(f"\nAgent: {msg}")` is now called before `_print_final_summary()`. | Alternative considered: emit a separate `loop.text_response` event from the loop so the display can print text at `loop.api_response` time (deferred to Task 5 if needed)

## Deviations

D1. **Windows dev environment** â€” `docs/requirements.md` section C1 states the target platform is Linux/macOS. Development and testing for Task 1 were performed on Windows (Python 3.12.10). All 50 offline tests pass. The symlink-outside-working-dir test is skipped on Windows (OSError/NotImplementedError from `os.symlink`). `shell_timeout_seconds` and `/bin/sh` are not exercised in Task 1 â€” they belong to Task 2.

## Needs Decision

*(Empty â€” no open questions blocking Task 2.)*

## Notes for the Next Agent

**How the agent loop works (loop.py):**
`run_loop(prompt, config, registry, emitter, provider, context_mgr)` runs a synchronous turn cycle. Each turn calls `provider.complete()` with the current message history, checks `stop_reason`, dispatches tool calls one by one (checking `AgentState.interrupted` before each dispatch), appends results, and loops. The loop exits when the model returns `"end_turn"` with no tool calls, the turn limit is reached, or SIGINT is received. The loop emits events (`loop_started`, `turn_started`, `api_response`, `tool_call`, `tool_result`, `loop_done`, `turn_limit_reached`, `loop_interrupted`) but does **no** printing, logging, or prompting itself.

**How events work (events.py):**
`EventEmitter.emit(event_name, payload, turn)` calls all registered listeners in registration order. Listener exceptions are caught and logged to `sys.stderr`; they never propagate or stop other listeners. Display and Logger subscribe to events via `emitter.on(event_name, handler)` before `run_loop` is called.

**How the PermissionChecker stub works (permissions.py):**
`PermissionChecker.check(tool_name, tool_input, config)` currently only enforces the path-boundary rule: any `path` argument that resolves outside `config.working_dir` (or is a symlink pointing outside) returns `(False, ToolResult(error="..."))`. All other tools return `(True, None)`. Task 2 replaces this stub with the full 7-step pipeline (auto-approved list, shell blocklist, approval_required prompting, etc.).

**How the ContextManager stub works (context.py):**
`ContextManager.check_and_summarize(messages, config, provider)` always returns `(messages, "proceed", 0.0)` â€” it does no token counting or summarization. Task 3 fills in the real implementation.

**What Task 2 will rely on from Task 1:**
- All shared dataclasses from `src/devagent/models.py` (especially `Config`, `ToolResult`, `Event`).
- `ToolRegistry` and `ToolEntry` from `src/devagent/registry.py` â€” Task 2 registers additional tools.
- `PermissionChecker.check()` interface in `src/devagent/permissions.py` â€” Task 2 replaces the stub body.
- The agent loop's tool dispatch pattern in `src/devagent/loop.py` â€” Task 2 adds `write_file`, `list_directory`, `search_files`, `run_shell_command`.
- `Config.shell_blocklist` and `Config.approval_required` already parsed and available on the config object.
- The event emitter and all event names are stable â€” do not rename them.

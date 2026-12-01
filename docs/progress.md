# DevAgent – Progress Tracker

## Status

| # | Task | Status | Date Finished |
|---|------|--------|---------------|
| 1 | Tracer Bullet: project setup, core loop, one tool, stubs | Done | 2026-11-30 |
| 2 | Remaining tools + full Permission & Approval | Done | 2026-11-30 |
| 3 | Context Manager (token tracking + summarization) | Done | 2026-11-30 |
| 4 | Sub-agents (runner, fan-out, cancellation) | Done | 2026-11-30 |
| 4.5 | Interactive Session runner, per-prompt loop & history repair | Done | 2026-12-01 |
| 4.6 | In-session settings slash commands & two-stage Ctrl+C | Not started | – |
| 5 | Live status display (`rich` + plain fallback), interim text & shutdown paths | Not started | – |
| 6 | Hardening (retries, edge cases, interactive integration tests) | Not started | – |

## Current Position

- **Last completed:** Task 4.5 – Interactive Session runner, per-prompt loop & history repair.
- **Next task:** Task 4.6 – In-session settings slash commands & two-stage Ctrl+C.

## Decision Log

1. 2026-11-30 | Task 1 | Decision: pyproject.toml uses `build-backend = "setuptools.build_meta"` | Reason: `setuptools.backends.legacy:build` does not exist in the installed setuptools version; `setuptools.build_meta` is the correct modern name | Alternative considered: hatchling
2. 2026-11-30 | Task 1 | Decision: `Config.approval_required` and `Config.shell_blocklist` stored as `tuple[str, ...]` | Reason: `Config` is `frozen=True`; plain `list` is not hashable and cannot be a field of a frozen dataclass | Alternative considered: `frozenset[str]`
3. 2026-11-30 | Task 1 | Decision: `FatalProviderError` is re-raised out of `run_loop()` to the CLI rather than caught inside the loop | Reason: the loop emits events only and does no I/O; the CLI is responsible for printing the fatal message and calling `sys.exit(1)` | Alternative considered: emit a `fatal_error` event inside the loop
4. 2026-11-30 | Task 1 | Decision: SIGINT test uses `signal.raise_signal(signal.SIGINT)` | Reason: `os.kill(os.getpid(), signal.SIGINT)` hangs inside pytest on Windows; `signal.raise_signal` is synchronous and cross-platform (Python 3.8+) | Alternative considered: skip test on Windows entirely
5. 2026-11-30 | Task 1 | Decision: `ToolResult` is a plain (non-frozen) dataclass | Reason: the agent loop stamps `tool_use_id` on the result after the tool returns; a frozen dataclass would require creating a new instance on every call | Alternative considered: pass `tool_use_id` as an argument to every tool function
6. 2026-11-30 | Task 1 | Decision: `Provider` defined as a `typing.Protocol` | Reason: allows both `AnthropicProvider` and `MockProvider` to implement `complete()` without inheriting from a common base class; keeps the mock entirely in the test/provider module | Alternative considered: abstract base class `ABC`

7. 2026-11-30 | Task 1 (bug fix post-completion) | Decision: implement `ContextManager.record()` and `context_pct()` now rather than waiting for Task 3 | Reason: `record()` was a no-op stub — the loop called it correctly but it never updated `UsageTotals` or stored last-call token counts, causing `session_input_tokens`, `session_output_tokens`, and `context_pct` to be 0 on every real run (FR-CTX-01, FR-CLI-02, FR-CLI-05). The real `Usage` object from the API contains `input_tokens`, `output_tokens`, `cache_read_input_tokens` — all non-zero; the stub was silently discarding them. Fix: `record()` now stores `_last_input/_last_output/_last_cache_read` and accumulates into `totals`; `context_pct()` computes `(input + cache_read + output) / (context_window − max_output_tokens_reserved) * 100`. Task 3 will add summarisation on top of this existing accumulation logic without changing the method signatures. | Alternative considered: add a separate `UsageAccumulator` class (rejected: unnecessary indirection)

8. 2026-11-30 | Task 1 (bug fix post-completion) | Decision: fix `loop.finished` display order — print model text reply before the summary box | Reason: `display.py` was printing `Agent: <text>` after `_print_final_summary()`, so the agent's answer appeared below the ══ box, violating FR-CLI-02 ("model's text reply shown with that turn"). Fix: in the `loop.finished` handler, `print(f"\nAgent: {msg}")` is now called before `_print_final_summary()`. | Alternative considered: emit a separate `loop.text_response` event from the loop so the display can print text at `loop.api_response` time (deferred to Task 5 if needed)

9. 2026-11-30 | Task 2 | Decision: `PermissionChecker.check()` receives `emitter` as an optional 5th parameter (default `None`) | Reason: the loop is the event-emission authority per architecture section 2; P&A must emit `tool.approval_requested` and `tool.approved` without coupling to loop internals — passing `emitter` in makes the dependency explicit while `None` default preserves backward compatibility with all existing Phase 1 tests that do not pass it | Alternative considered: have the loop emit these events itself after getting the approval result — rejected because the checker cannot distinguish "denied at gate" from "skip-approval approved" after the fact.

10. 2026-11-30 | Task 2 | Decision: `run_shell_command` uses `/bin/sh -c` on POSIX, `shell=True` on Windows (dev-only deviation D1) | Reason: C4 specifies `/bin/sh`; Windows does not have `/bin/sh`; a `shell=True` subprocess with the command string as the first positional arg is the simplest Windows-compatible equivalent | Alternative considered: `cmd.exe /c` explicitly — rejected because it uses a different escape model and would need separate testing.

11. 2026-11-30 | Task 2 | Decision: `search_files` tries to compile `pattern` as a regex first; if `re.error` is raised it falls back to `fnmatch.translate(pattern)` as a glob | Reason: FR-TOOL-05 says "glob or regex" — users most commonly write regex; treating a failed regex as glob is the most transparent fallback | Alternative considered: require an explicit `--regex` / `--glob` flag in the args dict — rejected as over-engineering.

12. 2026-11-30 | Task 2 | Decision: `run_shell_command` byte cap applied to combined stdout+stderr via a single `proc.communicate(timeout=…)` call | Reason: simplest safe approach; avoids chunk-reading complexity while still enforcing the cap; the cap suffix is appended to stdout bytes so the model always sees that output was cut | Alternative considered: read in chunks and stop early — rejected because it requires thread-based reading to avoid deadlock on large stderr.

13. 2026-11-30 | Task 2 (bug fix) | Decision: add explicit `os.path.isdir()` pre-check in `search_files` before calling `os.walk()` | Reason: on Windows, `os.walk()` silently returns no entries for a nonexistent directory instead of raising `FileNotFoundError`, causing `search_files` to return "no matches" (is_error=False) for a path that doesn't exist — a misleading non-error that the model cannot distinguish from a real empty result | Alternative considered: rely on `os.walk()` to raise — this is not portable across platforms.

14. 2026-11-30 | Task 2 (bug fix) | Decision: determine approval category from `config.approval_required` in both `cli._build_registry(config)` and `PermissionChecker.check()` Step 4 | Reason: FR-PERM-02 requires `approval_required` in config to override default tool classifications (`approval_required = []` lets `write_file` run without prompting); reading a hardcoded `ToolEntry.approval_category` ignored `config.approval_required`. Updating both keeps `ToolRegistry` accurate for inspection and guarantees direct `PermissionChecker.check()` callers respect `config.approval_required` | Alternative considered: derive category only in `_build_registry` — rejected because unit tests passing a default `ToolEntry` with a custom `Config` would still prompt.

15. 2026-11-30 | Task 3 | Decision: when history remains `>= context_warn_pct` (and `< context_stop_pct`) after summarization, proceed without re-summarizing and emit a visible `context.warn` event | Reason: architecture section 4.4 and `task.md` take precedence over the earlier wording of `FR-CTX-07` to prevent infinite summarization loops; `FR-CTX-07` in `requirements.md` updated to SHOULD | Alternative considered: loop or drop turns to force `< context_warn_pct`.

16. 2026-11-30 | Task 3 | Decision: on summarization failure, keep history unchanged; proceed if `< context_stop_pct`, stop cleanly with `context.limit_reached` and exit 1 if `>= context_stop_pct`; add `pct_before` and `pct_after` to `context.summarized` payload and display them | Reason: architecture section 4.4 / `task.md` specify preserving history on summarization failure (no turn-dropping fallback), while `pct_before`/`pct_after` make compression impact visible in display and logs (`FR-EVENT-02` updated) | Alternative considered: drop oldest turns on summarization failure (explicitly rejected by user).

17. 2026-11-30 | Task 3 | Decision: fail fast without retries on HTTP 400 (`BadRequestError`) and all non-429 4xx errors in `AnthropicProvider`, and handle `"prompt too long"` in `run_loop()` by emitting `context.limit_reached`, displaying an NFR-USE-01 message, and returning exit code 1 | Reason: retrying a 400 `"prompt too long"` wastes time on an identical doomed payload; only 429, 5xx, and network errors are transient (`architecture.md` retry table updated) | Alternative considered: summarize-and-retry on 400 (rejected by user).

18. 2026-11-30 | Task 3 | Decision: fix `loop.py` `new_chars` calculation to inspect the latest `user` tool-result message instead of `m.role == "tool"`, compute `estimated_tokens` for `loop.api_request`, and implement `ContextManager.add_subagent_tokens()` body now (wiring deferred to Task 4) | Reason: Anthropic tool results are stored in `Message(role="user", content=[{"type": "tool_result", ...}])`, so `m.role == "tool"` was always 0 and masked pre-call estimates (`FR-CTX-03`); `task.md` lists `add_subagent_tokens()` implementation in Task 3 Build and wiring in Task 4 | Alternative considered: change `loop.py` message roles (impossible — breaks Anthropic API format).

19. 2026-11-30 | Task 3 | Decision: append `"Summarise the conversation above now."` on the prefix copy sent to the summarisation API call, treat empty summary text as a failure, and store the resulting summary in `history` as `role="user"` (`"[Conversation summary so far]\\n..."`) | Reason: real-API runs with `claude-haiku-5-5` showed that sending a prefix ending in `tool_result` with `tools=[]` and no trailing user prompt yielded 1 empty output token, and placing a summary with `role="assistant"` at `history[0]` caused the model to treat the history as having no user prompt and disclaim the task (`task.md` had suggested `role="assistant"`) | Alternative considered: keep `role="assistant"` (failed real-API verification).

20. 2026-11-30 | Task 4 | Decision: guard `EventEmitter.on()` and `EventEmitter.emit()` with a `threading.RLock`, and emit `subagent.started` / `subagent.finished` / `subagent.failed` (including `agent_id`) from each worker thread inside the semaphore slot | Reason: `task.md` does not specify thread synchronisation for shared terminal/log listeners, and emitting start/finish inside the worker makes real concurrent overlap observable via timestamps and `agent_id` in `devagent.log` while the `RLock` prevents interleaved prints and JSON lines | Alternative considered: emit all `subagent.*` events sequentially on the parent thread before/after `wait_all` (would hide actual overlap timestamps).

21. 2026-11-30 | Task 4 | Decision: build sub-agent `Config` copies via `dataclasses.replace(config, is_subagent=True, approval_required=())` with a read-only `ToolRegistry` (`read_file`, `list_directory`, `search_files`) | Reason: ensures sub-agents share the parent's model, context limits, and `working_dir` (`FR-SUB-07`, `FR-SUB-08`) while never blocking on an interactive approval gate even if a parent config overrode `approval_required` (`FR-SUB-02`, `task.md` line 300); Step 3 recursion guard and omitted tool schemas both block `write_file`, `run_shell_command`, and `create_sub_agent` | Alternative considered: keep `config.approval_required` on sub-agent (risks denying `read_file` with no approval gate).

22. 2026-11-30 | Task 4 | Decision: add a `threading.Lock` around `MockProvider.complete()` and update `test_phase2.py`'s Phase 2 registry test to `.issubset` after `create_sub_agent` completed the 6-tool registry | Reason: `MockProvider._index += 1` would race under concurrent sub-agent threads without a lock, and `cli._build_registry()` now registers all 6 tools per `FR-TOOL-01` (verified exactly in `test_phase4.py`) | Alternative considered: remove the Phase 2 registry test (forbidden).

23. 2026-12-01 | Change Request (post-Task 4) | Decision: shift from single-task CLI to an interactive multi-prompt Session sharing History and ContextManager; split Task 4.5 (Session runner, per-prompt loop refactor, `/compact`/`/clear`/`/context`/`/exit`, valid-API `tool_result` repair on `max_turns`/interrupt) from Task 4.6 (`/model`/`/max-turns`/`/yes [on|off]`/`/settings`/`/help`, 3 s injectable idle double-Ctrl+C vs active cancel/130 force-quit, end-of-session summary); redefine Task 5 to use `rich` on TTY with plain-line non-TTY fallback, no turn numbers, interim text, `agent_id` labels, and quiet per-prompt footer; exclude extended thinking and persistence | Reason: owner change request; splitting Task 4.5 and 4.6 keeps each implementation session focused on one coherent layer and test suite | Alternative considered: one combined Task 4.5 (rejected as too large for one clean diff).
24. 2026-12-01 | Task 4.5 | Decision: `Session` uses plain single-line `input()` (`EOFError` exits 0), accepts injectable `input_fn`/`input_lines`/`output_fn`/`clock`, and `SessionState`/`AgentState` include only Task 4.5 fields (`idle_ctrl_c_at` and `cancelling` deferred to Task 4.6) | Reason: owner guidance for clean scoping between Tasks 4.5 and 4.6 (`NFR-TEST-04`) | Alternative considered: multi-line delimiter mode or pre-adding Task 4.6 fields (rejected per owner).
25. 2026-12-01 | Task 4.5 | Decision: `MockProvider.complete()` runs `_validate_messages_strict(messages)` to enforce 1:1 Anthropic `tool_use` / `tool_result` pairing | Reason: ensures unclosed `tool_use` or orphaned `tool_result` history corruption bugs fail immediately in offline tests just as the live API rejects them with HTTP 400 | Alternative considered: permissive `MockProvider` (masks history invariants).
26. 2026-12-01 | Task 4.5 | Decision: `run_loop()` accepts optional shared `history`, restores any previous `SIGINT` handler in `finally:`, and repairs unexecuted `tool_use` blocks with synthetic error `ToolResult`s (`"stopped: turn limit reached"` without running pending tools on `max_turns`; `"interrupted"` for unexecuted tools/sub-agents on `SIGINT`) | Reason: preserves valid API history across every prompt stop path while leaving standalone `run_loop(..., history=None)` callers unchanged | Alternative considered: popping the assistant `tool_use` message on interrupt/turn-limit (rejected: loses model's explanation and already-executed tool results).
27. 2026-12-01 | Task 4.5 | Decision: `FatalProviderError` propagates out of `Session.run()` to `cli.main()` (which prints the fatal message and exits 1), and `cli.py` adds `if __name__ == "__main__": main()` plus optional `argv` on `main()` | Reason: keeps all I/O/exit handling in `cli.py` consistent with Decision 3 and lets both `devagent` console script and `python -m devagent.cli` run cleanly | Alternative considered: catching `FatalProviderError` inside `Session.run()`.

## Deviations

D1. **Windows dev environment** – `docs/requirements.md` section C1 states the target platform is Linux/macOS. Development and testing for Tasks 1–4.5 were performed on Windows (Python 3.12.10). Offline tests pass with 1 skipped (`test_symlink_outside_rejected`, requires elevated privileges on Windows). `run_shell_command` uses `shell=True` on Windows instead of `/bin/sh -c` (C4); this is dev-only — the production target is POSIX.
D2. **Summary message role (`role="user"`)** – `task.md` Task 3 notes replacing the prefix with one `assistant` message; per Decision 19, `history[0]` uses `role="user"` so Anthropic models retain the user-task context and alternate `user`/`assistant` roles cleanly.

## Known Limitations

- **Multi-line paste:** multi-line paste submits each line as a separate prompt because Task 4.5 uses plain single-line `input()`. Workaround: ask the agent to read a file (`read_file`).

## Known Stubs

| Module | Method/function | Filled in task |
|--------|----------------|---------------|
| `src/devagent/session.py` | `_clock` stored for idle double-Ctrl+C timeout; Task 4.6 adds `SessionState.idle_ctrl_c_at`, `AgentState.cancelling`, settings slash commands, and quit summary | Task 4.6 |
| `src/devagent/listeners/display.py` | `subagent.*`, `session.*`, and `loop.assistant_text` subscribed in `cli.py` but not rendered yet | Task 5 |

## Needs Decision

*(Empty – no open questions blocking Task 4.6.)*

## Notes for the Next Agent (Task 4.6)

**How session, shared history, and history repair work (plain-English summary):**
`Session` owns one shared `SessionState` (`history`, `prompts_completed`, `in_prompt`) and one `ContextManager`, optionally runs an initial CLI task first, and then loops reading single lines via `input()` until `/exit` or `EOF`. Each normal prompt calls `run_loop(..., history=state.history)` with a fresh per-prompt `AgentState(turn=0)` so turn numbers reset per prompt while the message list and cumulative session tokens persist across prompts. If `max_turns` stops a prompt before pending tools run, `run_loop` skips execution and appends synthetic error `tool_result` blocks (`"stopped: turn limit reached"`). If `SIGINT` cancels a prompt mid-turn, real results already produced are kept and remaining unexecuted tools or queued sub-agents receive synthetic `"interrupted"` error `tool_result` blocks, keeping `tool_use` and `tool_result` paired 1:1 for the next prompt and enforced by strict `MockProvider`. Slash commands `/compact`, `/clear`, `/context`, and `/exit` run directly inside `Session` without sending prompts to the model.

**What Task 4.6 builds on from Task 4.5:**
- `Session` already accepts an injectable `clock` (`time.monotonic` by default) and `cancel_event`, plus `input_fn`/`input_lines`/`output_fn`.
- Add `idle_ctrl_c_at` to `SessionState` and `cancelling` to `AgentState` when wiring the 3 s idle double-Ctrl+C vs active cancel / `130` force-quit state machine.
- Config validation helpers in `src/devagent/config.py` (`validate_model`, `validate_max_turns`) are ready to extract from `load_config()` for `/model` and `/max-turns` (note `Config` is `frozen=True`, so `dataclasses.replace(self._config, ...)` updates settings cleanly — remember to rebuild or refresh any component that caches `config` if needed; `ContextManager` holds `self._config`, `SubAgentRunner` takes `config` per `run_loop`).
- `tests/test_loop.py` and `tests/test_phase3.py` currently pass without edits alongside `tests/test_phase4_5.py`; Task 4.6 will expand `tests/test_phase2.py`'s Ctrl+C at `approval_prompt` test when implementing prompt cancellation during approval.

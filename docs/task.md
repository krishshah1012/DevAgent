# DevAgent - Implementation Tasks

## How to Use This File

Every agent session follows this workflow, in order, without exception:

1. Read `task.md`, `progress.md`, `requirements.md`, and `architecture.md` in full before writing any code.
2. Find the first task not marked **done** in `progress.md`. Work on that task and only that task.
3. Mark it **in progress** in `progress.md` before writing any code.
4. Build everything listed under **Build**. Run every check under **Done when** and fix all failures before stopping.
5. Update `progress.md` (status â†’ done, date, any decisions or deviations recorded), then stop. Do not begin the next task.
6. If anything you need to build conflicts with `requirements.md` or `architecture.md`, or if those documents do not cover a choice you must make, **stop immediately**. Record the conflict or question under "Needs decision" in `progress.md`. Do not silently deviate from the documents.

---

## Shared Contracts (read before Task 1)

These shapes are fixed after Task 1. Later tasks add to them; they never reshape them.

**Data structures** (all defined in Task 1):
- `Config`: one field per setting in FR-CFG-02, plus `working_dir: Path`, `api_key: str`, `is_subagent: bool = False`
- `Message`: `role: str`, `content: str | list` - matches the Anthropic messages format exactly
- `ToolUseBlock`: `id: str`, `name: str`, `input: dict`
- `ModelResponse`: `content_blocks: list`, `input_tokens: int`, `output_tokens: int`, `cache_read_input_tokens: int`
- `ToolResult`: `tool_use_id: str`, `content: str`, `is_error: bool`
- `Event`: `name: str`, `turn: int | None`, `timestamp: str` (ISO 8601), `payload: dict`
- `UsageTotals`: `input_tokens: int`, `output_tokens: int` - mutable, owned by Context Manager
- `AgentState`: `turn: int`, `interrupted: bool`, `stop_reason: str | None`

**Tool registry entry shape** (defined in Task 1, used in Tasks 2 and 4):
- `name: str`, `function: Callable`, `approval_category: Literal["auto", "requires"]`, `path_arg_names: list[str]`, `json_schema: dict`
- Never-allowed conditions are checked in Permission & Approval before the registry category is consulted.

**Provider interface** (defined in Task 1):
- `complete(messages: list[Message], tool_schemas: list[dict], system_prompt: str) â†’ ModelResponse`
- Both the real Anthropic client and the mock implement this exact signature.

**Approval callable signature** (slot defined in Task 1, implemented in Task 2):
- `(tool_name: str, args: dict, config: Config) â†’ bool`
- Returns `True` (approved) or `False` (denied). Raises nothing; KeyboardInterrupt is caught inside the callable.

**Sub-agent result shape** (defined in Task 4):
- `SubAgentResult`: `final_answer: str`, `input_tokens: int`, `output_tokens: int`, `error: str | None`

**System prompt** (defined in Task 1):
- Module-level constant `SYSTEM_PROMPT` in `src/devagent/prompts.py`. Working directory is a template variable substituted at the start of each loop run. Text must include the four rules agreed in the Q&A session (read file before modifying; stay in working directory; fix errors before reporting failure; summarise when done). Do not change this constant in later tasks; note in progress.md if you think it needs adjustment.

---

## Task 1 - Tracer bullet: working end-to-end path with one tool and a mock provider

**Outcome:** `devagent "read requirements.md"` runs against a real or mock API, reads the file, prints what it's doing, and exits with code 0. The project is installable, the test harness is in place, and every shared data structure and contract is defined. All subsequent tasks build on this without reshaping any of these foundations.

**Depends on:** nothing

**Covers:** FR-CFG-01..06, FR-LOOP-01..08, FR-TOOL-01..02, FR-TOOL-09 (path check only), FR-EVENT-01..02 (all events except context.* and subagent.*), FR-EVENT-05, FR-CLI-01, FR-CLI-04, FR-CLI-06, FR-LOG-01..04, NFR-SAFE-02, NFR-MAINT-02, NFR-TEST-01, NFR-PERF-02, C2 (Python version check). Architecture Âsection 1 (overview), Âsection 2 (all components as stubs or first implementations), Âsection 3 (all data structures), Âsection 4.1 (normal turn - basic).

**Build:**

- **Project setup:** `pyproject.toml` with package name `devagent`, Python â‰¥ 3.11 requirement, console script `devagent = devagent.cli:main`, dev dependencies for testing. Installable with `pip install -e .`.

- **All shared data structures:** Define every type listed under "Shared Contracts" above as dataclasses or typed named tuples in `src/devagent/models.py`. These are the contracts all tasks use; get the field names and types right now.

- **System prompt constant:** `src/devagent/prompts.py` - `SYSTEM_PROMPT` string with `{working_dir}` placeholder. Include all four rules from the Q&A. This is the only place the prompt lives.

- **Config Loader** (`src/devagent/config.py`):
  - Searches for config file in the order: `--config` path â†’ `devagent.toml` in cwd â†’ `~/.config/devagent/config.toml`. Missing file (when not explicitly named by `--config`) is not an error.
  - Parses TOML using `tomllib` (Python 3.11 stdlib).
  - Applies all 15 settings from FR-CFG-02 (including `log_file` and `shell_blocklist`). Priority: CLI flags > config file > built-in defaults.
  - Validates all values: types, numeric ranges, `context_warn_pct` < `context_stop_pct`, `max_turns` â‰¥ 1, `shell_timeout_seconds` â‰¥ 1. Invalid values â†’ clear startup error naming the field, exit 1.
  - Reads `ANTHROPIC_API_KEY` from environment only. If missing â†’ error naming the variable, exit 1. Never store the key in any log or event payload.
  - Resolves `working_dir` as `os.path.realpath(os.getcwd())`.
  - Checks Python version â‰¥ 3.11 before anything else; exits 1 with a clear message if not.
  - Returns a frozen (or effectively immutable) `Config` object.

- **Event Emitter** (`src/devagent/events.py`):
  - Register any number of observer callables for a named event. Deliver synchronously in registration order.
  - Catch all exceptions from listeners: print the traceback to stderr, continue to the next listener. Never let a listener exception propagate to the loop (FR-EVENT-05).
  - `emit(event: Event)` is the only public emission method.

- **Provider Wrapper** (`src/devagent/provider.py`):
  - Real implementation wraps the `anthropic` Python SDK. Accepts the `Config` and reads `api_key` and `model` from it.
  - Mock implementation is a class that accepts a list of scripted `ModelResponse` objects and returns them in order. Used for all tests that do not need a real API.
  - Both implement the same `complete(messages, tool_schemas, system_prompt) â†’ ModelResponse` signature.
  - Retry logic lives here (not in the loop): exponential backoff 1 s, 2 s, 4 s for 5xx and network errors; max 3 attempts total. HTTP 429: wait `Retry-After` header seconds if present, else backoff; counts as one attempt. HTTP 401: raise a fatal (non-retryable) error immediately. After 3 failures: raise a fatal error. The loop catches fatal errors from the provider and shuts down cleanly.

- **Agent Loop** (`src/devagent/loop.py`):
  - Accepts: task description (str), `Config`, event emitter, provider, tool registry (dict of name â†’ ToolEntry), permission checker (callable; stub in this task: auto-approve everything, path boundary only), context manager (object; stub in this task: returns `context_pct=0.0`, `session_input_tokens=0`, `session_output_tokens=0` from every call, never triggers summarization).
  - Builds initial history: one user message with the task description.
  - System prompt: `SYSTEM_PROMPT.format(working_dir=config.working_dir)`.
  - Turn cycle (architecture Âsection 4.1): emit `loop.turn_started` â†’ (stub) context pre-call check â†’ emit `loop.api_request` â†’ call provider â†’ update context manager â†’ emit `loop.api_response` (with `context_pct`, `session_input_tokens`, `session_output_tokens`) â†’ dispatch tool calls sequentially â†’ append all ToolResults to history â†’ next turn.
  - Stop: no tool calls in response â†’ emit `loop.finished`, exit 0. Turn count = `max_turns` â†’ emit `loop.turn_limit_reached`, exit 0.
  - SIGINT: install a `signal.signal(SIGINT, ...)` handler that sets `AgentState.interrupted = True`. At the start of each tool dispatch, check the flag; if set, emit `loop.interrupted` and exit 130. Do not kill mid-tool.
  - Tool dispatch: for each tool_use block, call permission checker â†’ if approved, call tool function; if denied, produce error ToolResult. Wrap tool execution in try/except: uncaught exception â†’ `ToolResult(is_error=True, content=str(exception))`, loop continues. Unknown tool name â†’ `ToolResult(is_error=True, content="unknown tool: <name>")`.
  - Malformed model response (missing expected fields): raise fatal error; the CLI entry point catches this and exits 1.

- **Tool Registry** (`src/devagent/registry.py`):
  - A dict or class mapping tool name â†’ `ToolEntry`. Provides `get_schemas() â†’ list[dict]` for the API call and `execute(name, args) â†’ ToolResult` for dispatch.
  - Register one tool in this task: `read_file`.

- **`read_file` tool** (`src/devagent/tools/read_file.py`):
  - Accepts `path: str`, `config: Config`. Reads the file and returns its full text as `ToolResult(content=text, is_error=False)`.
  - Path boundary check is handled by the permission checker stub passed to the loop, not inside this function. The tool trusts that any path it receives has already been validated.
  - File not found or permission error â†’ `ToolResult(is_error=True, content="<clear error message>")`.

- **Permission & Approval stub** (`src/devagent/permissions.py`):
  - In this task: implement only the path boundary check (architecture Âsection 6, step 2): resolve path args via `os.path.realpath()`, reject if outside `config.working_dir`. Return denied ToolResult if violated. Otherwise, auto-approve.
  - Approval gate slot: defined as an attribute that holds one callable or `None`. Default to `None` (deny when empty). Do not implement the full 7-step pipeline yet; that is Task 2.

- **Context Manager stub** (`src/devagent/context.py`):
  - In this task: `record(...)`, `pre_call_check(...)`, and `add_subagent_tokens(...)` are no-ops or return zeroes.
  - Define the full interface (method signatures with correct parameter types) so the loop and later tasks can call it without changing call sites.

- **Display Listener** (`src/devagent/listeners/display.py`):
  - In this task: minimal display only. Print: turn number on `loop.turn_started`; model's text response (if any) and tool name on `loop.api_response` and `tool.started`; tool result status on `tool.finished` and `tool.error`; a placeholder context line `Context: 0.0% | Session: 0 in / 0 out tokens` on each turn. Final summary on `loop.finished` and `loop.turn_limit_reached`: print stop reason and turn count (other fields are 0 until Task 3).
  - Do not implement the approval prompt, the context display with real numbers, or the full final summary (those are Tasks 2 and 3).

- **Logger Listener** (`src/devagent/listeners/logger.py`):
  - Implement completely: write one JSON line per event to `config.log_file`. Each line: `{"timestamp": "...", "event": "...", "turn": ..., "payload": {...}}`. Catch all IO errors, print a one-time warning to stderr, continue.

- **CLI entry point** (`src/devagent/cli.py`):
  - `main()` function: parse `devagent "<task>" [--model M] [--max-turns N] [--yes] [--config PATH]`.
  - Load `Config` via Config Loader. Exit 1 on any config error.
  - Wire: create Event Emitter, register Display Listener (observer) and Logger Listener (observer). Create Provider Wrapper (real Anthropic or mock if `--dry-run` is passed - only add this flag for development convenience, not part of requirements). Create tool registry with `read_file`. Create permission stub. Create context stub. Run Agent Loop.
  - `sys.exit()` with the code the loop returns.

**Do NOT build:**
- write_file, list_directory, search_files, run_shell_command (Task 2)
- Full Permission & Approval pipeline (Task 2)
- Approval prompt in Display Listener (Task 2)
- Real Context Manager with token tracking and summarization (Task 3)
- Sub-agent Runner or create_sub_agent tool (Task 4)
- Final summary with all 5 fields (Task 5)

**Done when:**

1. `pip install -e .` succeeds.
2. `pytest` runs and all tests pass with no network calls. Tests must cover at minimum:
   - Config Loader: valid file, invalid type (`max_turns: "banana"`), invalid range (`context_warn_pct: 97` with stop at 95), missing API key, priority (CLI flag overrides file), `--config` path not found.
   - Event Emitter: two listeners on same event both called; listener exception does not stop delivery.
   - Provider mock: returns scripted responses in order.
   - Agent Loop with mock provider: (a) model returns no tool calls â†’ exits normally; (b) model calls `read_file` â†’ tool executes â†’ model responds without tools â†’ exits normally; (c) `max_turns=1` â†’ loop.turn_limit_reached; (d) SIGINT flag set before tool dispatch â†’ loop.interrupted, exit 130; (e) unknown tool name â†’ error result in history, loop continues.
   - `read_file`: valid path in working dir reads file; path outside working dir returns denied ToolResult; non-existent file returns error ToolResult.
   - Logger: JSON log file created; each event produces a valid JSON line.
3. Run manually: `devagent "What is in requirements.md?"` with a real `ANTHROPIC_API_KEY`. The agent reads the file, the display shows turn number and tool call, the log file is created. Exit code is 0.

**Hand-off notes for Task 2:**
- All shared data structures in `src/devagent/models.py` are finalized. Do not add fields without noting in progress.md.
- `src/devagent/registry.py` has the ToolEntry shape; add new tools by creating a ToolEntry and registering it.
- `src/devagent/permissions.py` has the stub with the path boundary check and the approval gate slot; Task 2 replaces the stub logic with the full 7-step pipeline.
- `src/devagent/context.py` has the full interface with no-op bodies; Task 3 fills in the bodies.
- The CLI wires everything; Task 2 must add new tools and the approval callable to the same wiring.

---

## Task 2 - Full tool set and Permission & Approval system

**Outcome:** All five tools work. Write and shell operations require approval before executing. The path-boundary, sudo, and blocklist checks run before any prompt is shown. Approvals are interactive (y/n in the terminal), with the first 20 lines of new content shown for `write_file`. Skip-approval mode bypasses prompts but not safety checks.

**Depends on:** Task 1

**Covers:** FR-TOOL-03..09, FR-TOOL-01 (complete), FR-PERM-01..05, FR-EVENT-03..04, NFR-SAFE-01, NFR-SAFE-03, NFR-MAINT-01, NFR-USE-02, NFR-TEST-02, NFR-TEST-03. Architecture Âsection 4.2 (full), Âsection 6 (steps 2â€“5).

**Build:**

- **Shared output utility** (`src/devagent/tools/utils.py`):
  - `truncate_output(text: str, cap_chars: int) â†’ tuple[str, int]`: returns `(possibly_truncated_text, chars_omitted)`. If truncated, appends `\n[... {n} characters truncated]` to the returned text. Used by every tool that returns variable-length text.

- **Four remaining tools:**
  - `write_file(path, content, config)`: create parent directories if needed; overwrite file. No output truncation needed (the write itself produces no large output). Returns a brief confirmation ToolResult.
  - `list_directory(path, config)`: list immediate children with `name` and `type` ("file" or "directory"). Return as formatted text. Apply `truncate_output` with `config.tool_output_cap_chars`.
  - `search_files(pattern, directory, config)`: accept either a glob or a regex string; search the given directory (default: `config.working_dir`); return matching file paths with matching line and line number. Apply `truncate_output` with `config.tool_output_cap_chars`. No separate match-count limit.
  - `run_shell_command(command, config)`: run via `/bin/sh -c` as a subprocess. Inherit cwd and all environment variables from agent start. Enforce `config.shell_timeout_seconds`: kill subprocess on timeout, return error ToolResult stating the command timed out. Cap combined stdout + stderr at `config.shell_output_cap_bytes` (read in chunks; stop reading at cap; note bytes omitted). Decode to string. Apply `truncate_output` with `config.tool_output_cap_chars` on the decoded string. Return `{stdout: ..., stderr: ..., exit_code: ...}` as formatted text in ToolResult. Non-zero exit code is not an error (return `is_error=False`; model decides).

- **Register all five tools** in the Tool Registry with their correct `approval_category` and `path_arg_names`. `read_file`: category=auto, path_args=["path"]. `write_file`: category=requires, path_args=["path"]. `list_directory`: category=auto, path_args=["path"]. `search_files`: category=auto, path_args=["directory"]. `run_shell_command`: category=requires, path_args=[].

- **Full Permission & Approval pipeline** (replace stub in `src/devagent/permissions.py`). Implement all 7 steps from architecture Âsection 4.2 in order:
  1. Path boundary: resolve each name in `path_arg_names` from the registry entry via `os.path.realpath()`; reject if outside `config.working_dir`. Return error ToolResult; emit `tool.denied`. Symlinks are followed to their target.
  2. Never-allowed shell patterns (`run_shell_command` only): command string starts with `"sudo"` â†’ blocked; command string starts with any prefix in `config.shell_blocklist` â†’ blocked. Return error ToolResult with specific reason; emit `tool.denied`. Never reached by user for approval.
  3. Recursion guard (`create_sub_agent` only): if `config.is_subagent` is True â†’ return error ToolResult; emit `tool.denied`. (Stub for now; `create_sub_agent` is added in Task 4.)
  4. Category lookup from registry.
  5. Auto-approved: proceed.
  6. Requires-approval, skip-approval off: call approval callable in slot. If slot empty: deny. If callable returns False: return denial ToolResult; emit `tool.denied`.
  7. Requires-approval, skip-approval on: proceed (steps 1â€“3 still ran).

- **Approval callable** in Display Listener (`src/devagent/listeners/display.py`):
  - Signature: `(tool_name: str, args: dict, config: Config) â†’ bool`.
  - Print the tool name and its full arguments.
  - For `write_file`: also print the first 20 lines of `args["content"]` before the prompt.
  - Print `[y/N]: ` and wait for input. Accept `y` or `Y` as approved; anything else (including empty) as denied.
  - If `KeyboardInterrupt` is raised during `input()`: treat as denial, set `AgentState.interrupted = True` via a shared reference, return False.
  - Register this callable with the `Permission & Approval` approval gate slot in the CLI wiring.

- **CLI wiring update**: in `src/devagent/cli.py`, after Task 1 wiring, also register the approval callable with the permission checker.

**Do NOT build:**
- Context Manager token tracking (Task 3)
- Sub-agents (Task 4)
- Context/session display in terminal (Task 3)

**Done when:**

1. `pytest` passes. Tests must cover, at minimum:
   - `truncate_output`: text under cap â†’ unchanged; text over cap â†’ truncated with suffix.
   - `run_shell_command`: output under byte cap â†’ returned in full; command timeout â†’ error result; non-zero exit â†’ `is_error=False`.
   - Path boundary: symlink outside working dir â†’ rejected; `../` traversal â†’ rejected.
   - Never-allowed: `sudo rm -rf .` â†’ error result, no approval prompt shown. A `shell_blocklist` prefix â†’ error result, no prompt.
   - Approval gate: callable returns True â†’ tool executes; callable returns False â†’ denial ToolResult; no callable registered â†’ denial ToolResult.
   - Skip-approval mode: requires-approval tool executes without calling approval callable; sudo command still blocked.
   - Each tool (read_file, write_file, list_directory, search_files, run_shell_command) tested in isolation.
2. Run: `devagent "create a file hello.txt with the content 'hello world'"`. Approval prompt appears, shows file path and first 20 lines of content. Typing `y` creates the file. Exit 0.
3. Run: `devagent "run sudo ls"`. Returns error without approval prompt. Exit 0.

**Hand-off notes for Task 3:**
- All five tools are registered. `run_shell_command` and `write_file` require approval.
- The approval callable is registered in the CLI wiring; Task 3 does not need to touch it.
- `src/devagent/context.py` still has no-op bodies; Task 3 fills them in and wires the real Context Manager into the loop.

---

## Task 3 - Context Manager: token tracking, summarization, and context display

**Outcome:** After every turn, the terminal shows the real context percentage and the session's cumulative input and output token counts. When context approaches the limit, the agent summarises old history. If the limit is still exceeded after summarisation, the agent stops cleanly with exit code 1. Sub-agent tokens are counted from Task 4 onward.

**Depends on:** Tasks 1, 2

**Covers:** FR-CTX-01..08, FR-EVENT-02 (`loop.api_response` session token fields, `context.*` events), FR-LOG-05, FR-CLI-02 (context and token display). Architecture Âsection 3 (UsageTotals), Âsection 4.4 (full), Âsection 5 (context edge cases).

**Build:**

- **Full Context Manager** (replace no-op bodies in `src/devagent/context.py`):
  - `record(input_tokens, output_tokens, cache_read_input_tokens)`: add all three to `UsageTotals.input_tokens`; add `output_tokens` to `UsageTotals.output_tokens`. Compute `context_pct = (input_tokens + cache_read_input_tokens + output_tokens) / usable_window * 100` where `usable_window = config.context_window - config.max_output_tokens_reserved`. Store last response's token counts for the pre-call estimate.
  - `add_subagent_tokens(input_tokens, output_tokens)`: add directly to `UsageTotals` (no context_pct update - these tokens already happened).
  - `check(history, new_tool_result_chars, emitter, provider) â†’ str`:
    - Compute `context_pct` from stored last-response tokens.
    - If `context_pct >= context_stop_pct`: emit `context.limit_reached`; return `"stop"`.
    - If `context_pct >= context_warn_pct`: emit `context.warn`; run summarisation (see below). Return `"proceed"` regardless (the loop always proceeds unless the return value is `"stop"`).
    - Pre-call estimate: `(last_input + last_output + new_tool_result_chars // 4) / usable_window * 100`. If estimate exceeds `context_warn_pct`, run summarisation before returning. If post-summarisation `context_pct >= context_stop_pct`: return `"stop"`.
  - **Summarisation** (private method):
    - Walk history backwards counting complete turns. One turn = one assistant message (with all its tool-use blocks) + all tool-result messages immediately following it. Never split a tool-use block from its result.
    - Collect the last `config.summarization_keep_turns` complete turns as the "tail". Everything before is the "prefix".
    - Emit `context.summarizing`.
    - Call `provider.complete(prefix_messages, tool_schemas=[], system_prompt=SUMMARIZATION_PROMPT)` where `SUMMARIZATION_PROMPT` is a constant in `src/devagent/prompts.py` (not `SYSTEM_PROMPT`; a separate summarization-only constant). The prompt must instruct the model to preserve: current task, important file paths, decisions made, unresolved errors (FR-CTX-06).
    - **Success**: replace the prefix slice in the history list with one user message whose content is the summary text. Emit `context.summarized` with `messages_removed` and `summary_length_tokens` (approximate: `len(summary_text) // 4`).
    - **Failure** (provider raises any error): log warning via emitter (use `tool.error` or a plain print to stderr - do not crash). Keep history unchanged. If `context_pct < context_stop_pct`, proceed.
    - **Post-summarisation still above warn but below stop**: proceed without re-summarising this cycle (do not loop).

- **Wire real Context Manager into the loop** (`src/devagent/loop.py`):
  - Replace the stub context manager calls with calls to the real one.
  - After `provider.complete(...)` returns: call `context_manager.record(...)`.
  - Emit `loop.api_response` with real `context_pct`, `session_input_tokens`, `session_output_tokens` (from `UsageTotals`).
  - Before each API call: call `context_manager.check(...)` with the char count of the most recent tool results. If it returns `"stop"`: stop the loop, exit 1 (do not make the API call).

- **Display Listener update** (`src/devagent/listeners/display.py`):
  - On `loop.api_response`: replace the placeholder with real values: `Context: {context_pct:.1f}% | Session: {session_in:,} in / {session_out:,} out tokens`.
  - On `context.warn`: print a warning line with the current percentage and the warn threshold.
  - On `context.summarizing`: print "Summarising conversation history...".
  - On `context.summarized`: print how many messages were replaced and the approximate summary length.
  - On `context.limit_reached`: print the reason clearly - the display listener will also receive the final summary request from `loop.finished` or equivalent; make sure the final summary is printed here too.

**Do NOT build:**
- Sub-agent token aggregation (that is `add_subagent_tokens` wired from Task 4; the method exists but is not called yet).
- Sub-agent concurrency or create_sub_agent (Task 4).

**Done when:**

1. `pytest` passes. Tests must cover, at minimum:
   - `context_pct` calculation: given `input_tokens=80000`, `output_tokens=2000`, `cache_read_input_tokens=5000`, `usable_window=100000` â†’ `87.0%`.
   - Pre-call estimate triggers summarisation before the API call when the estimate exceeds the warn threshold.
   - Summarisation walk: given a history with 6 turns, `summarization_keep_turns=4` â†’ 4 turns retained; no tool-use block is split from its result.
   - Post-summarisation still above warn but below stop â†’ loop proceeds, `context.summarizing` is not emitted again.
   - Summarisation failure â†’ history unchanged, loop continues if below stop.
   - `context_pct >= context_stop_pct` â†’ `check()` returns `"stop"`, loop exits with code 1.
2. Run: `devagent "summarise every file in this directory"` (a directory with enough files to grow the history). The terminal shows real context percentage after each turn. The log shows `loop.api_response` entries with non-zero session token counts.

**Hand-off notes for Task 4:**
- `context_manager.add_subagent_tokens(input_tokens, output_tokens)` is defined and callable. Task 4 calls it after each sub-agent finishes.
- `UsageTotals` is owned by the Context Manager. Do not access it directly from outside; use `add_subagent_tokens`.

---

## Task 4 - Sub-agents: parallel read-only research workers

**Outcome:** The model can call `create_sub_agent` to start one or more independent research workers. Up to `max_subagent_concurrency` run in parallel; the rest queue. Each worker has its own history, can only read files, and cannot spawn further sub-agents. When all workers in a response finish, the parent continues. Ctrl+C cancels in-flight workers and exits cleanly.

**Depends on:** Tasks 1, 2, 3

**Covers:** FR-SUB-01..09, FR-TOOL-10, FR-EVENT-02 (`subagent.*` events), FR-LOOP-09 (sub-agent cancellation), FR-PERM-01 (`create_sub_agent` auto-approved). Architecture Âsection 4.3 (full), Âsection 5 (concurrency and error handling - sub-agent section).

**Build:**

- **Sub-agent Runner** (`src/devagent/subagent.py`):
  - `run_subagents(tasks: list[str], config: Config, provider, emitter) â†’ list[SubAgentResult]`
  - Creates a `threading.Semaphore(config.max_subagent_concurrency)` and a `threading.Event` for cancellation (set when `AgentState.interrupted` is True).
  - Submits all tasks to a `concurrent.futures.ThreadPoolExecutor`. Each thread:
    1. Acquires the semaphore.
    2. Checks the cancellation event; if set, releases semaphore and returns a cancellation `SubAgentResult`.
    3. Builds a `Config` copy with `is_subagent=True`. Builds a **private** Event Emitter (no external listeners registered - sub-agent events are isolated).
    4. Builds a read-only tool registry: `read_file`, `list_directory`, `search_files` only. No `write_file`, no `run_shell_command`, no `create_sub_agent`.
    5. Runs a full Agent Loop instance with the sub-agent config, private emitter, provider, and read-only registry. Permission checker stub: auto-approve + path boundary check only (no approval gate needed since all tools are auto-approved).
    6. On completion: releases semaphore, returns `SubAgentResult(final_answer=last_text_response, input_tokens=..., output_tokens=..., error=None)`.
    7. On failure (turn limit, persistent API errors, context limit): returns `SubAgentResult(final_answer="", input_tokens=..., output_tokens=..., error="<reason>")`.
    8. Between each turn, checks the cancellation event. If set mid-run: stops after the current tool call, returns a cancellation SubAgentResult.
  - After all futures complete: return the list of `SubAgentResult` in the same order as the input tasks.

- **`create_sub_agent` tool** (`src/devagent/tools/create_sub_agent.py`):
  - Accepts: `task: str`, `config: Config`, `provider`, `emitter`.
  - Called once per `create_sub_agent` tool-use block in the model response.
  - During sequential tool dispatch: hand the task off to the Sub-agent Runner's queue (do not block yet). After all tools in the response have been dispatched, the loop calls `runner.wait_all()` to collect results. (Implement the fan-out mechanism: the runner collects all `create_sub_agent` calls from one response turn and runs them together.)
  - Returns `ToolResult(content=result.final_answer)` on success; `ToolResult(content=json.dumps({"error": result.error, "turns_completed": N}), is_error=True)` on failure.

- **Fan-out in the Agent Loop** (`src/devagent/loop.py`):
  - After processing all tool-use blocks in a response: gather all `create_sub_agent` calls; submit them to the Sub-agent Runner as a batch; wait for all to return; then produce ToolResults.
  - Regular tools (non-sub-agent) execute immediately inline as before. Sub-agent calls are deferred until the batch wait.
  - After sub-agents finish: call `context_manager.add_subagent_tokens(total_in, total_out)` summed across all sub-agents in that batch.

- **subagent.* events**: emitted by the Sub-agent Runner on the **parent's** emitter (not the sub-agent's private one) from the parent's main thread, after all results are collected:
  - `subagent.started` for each task (emit before submitting threads).
  - `subagent.finished` or `subagent.failed` for each result after the batch completes.

- **Recursion guard**: already implemented in `src/devagent/permissions.py` step 3 (checks `config.is_subagent`). Confirm it works: a sub-agent that tries `create_sub_agent` gets an error ToolResult.

- **SIGINT cancellation**: in the SIGINT handler in `src/devagent/loop.py`, also signal the Sub-agent Runner's cancellation event. The runner propagates it to all threads as described above.

- **Register `create_sub_agent`** in the tool registry (category=auto, path_arg_names=[]).

**Do NOT build:**
- Sub-agent display output (Task 5 adds `subagent.started/finished/failed` display).
- Any tool not in the read-only set for sub-agents.

**Done when:**

1. `pytest` passes. Tests must cover, at minimum:
   - Single sub-agent: mock provider returns one `create_sub_agent` call; sub-agent reads a file; parent receives the final answer.
   - Concurrent sub-agents: mock provider returns two `create_sub_agent` calls; both run concurrently up to the semaphore limit; parent receives two results.
   - Semaphore limit: `max_subagent_concurrency=2`, three tasks â†’ at most 2 running simultaneously.
   - Sub-agent turn limit: sub-agent hits its own `max_turns` â†’ parent receives structured error ToolResult.
   - Recursion guard: sub-agent tries to call `create_sub_agent` â†’ error ToolResult, no new agent started.
   - SIGINT cancellation: cancellation event set before sub-agent loop starts â†’ cancellation SubAgentResult returned.
   - Token aggregation: sub-agent tokens appear in parent's UsageTotals after the batch.
2. Run: `devagent "summarise the content of requirements.md and architecture.md in parallel"`. The model should call `create_sub_agent` twice. Both workers run. Parent receives two results. Exit 0.

**Hand-off notes for Task 4.5:**
- `subagent.started/finished/failed` events carry `agent_id` and are emitted on the parent's emitter. Task 5 adds display for them.
- Sub-agent cancellation on SIGINT (`cancel_event` in `run_loop` and `SubAgentRunner`) is wired. Task 4.5 & Task 4.6 build multi-prompt Session support and two-stage Ctrl+C on top of this.

---

## Task 4.5 — Interactive Session Runner, Per-Prompt Loop & History Repair

**Outcome:** Running `devagent` opens an interactive session (or runs `devagent "<task>"` as prompt 1 and stays open). History, `ContextManager`, and token totals persist across prompts. Reaching `max_turns` or `context_stop_pct` stops only the active prompt cleanly and keeps valid API history; `/compact`, `/clear`, `/context`, `/exit`, and Ctrl+D work. Sessions can be driven offline in tests with injected input lines and a mock provider.

**Depends on:** Tasks 1–4

**Covers:** FR-LOOP-01..04 (multi-prompt), FR-LOOP-08 (`loop.assistant_text`), FR-CTX-08 (stay in session), FR-CLI-01, FR-SESS-01, FR-SESS-04, FR-SESS-05, FR-SESS-08 (non-SIGINT parts), NFR-TEST-04. Architecture §2 (Session), §3 (`SessionState`), §4.5, §4.6.

**Build:**

- **Shared & context state updates** (`src/devagent/models.py`, `src/devagent/context.py`):
  - Add `SessionState` dataclass in `src/devagent/models.py` (`history`, `config`, `prompts_completed`, `idle_ctrl_c_at`, `in_prompt`). Add `cancelling: bool = False` to `AgentState`.
  - Add `ContextManager.clear_current_context()` in `src/devagent/context.py`: resets `_last_input`, `_last_output`, `_last_cache_read` to `0` so `context_pct()` returns `0.0%` after `/clear` while leaving `UsageTotals` untouched (`FR-SESS-04`).

- **Per-prompt Agent Loop refactor** (`src/devagent/loop.py`):
  - Accept optional shared `history: list[Message] | None = None` so `Session` passes its persistent history across prompts (creating a fresh list only if `None`, preserving standalone/sub-agent callers).
  - Append `Message(role="user", content=task)` for the current prompt; reset `AgentState(turn=0, interrupted=False)` per prompt.
  - Emit `loop.assistant_text` when an API response contains non-empty text alongside `tool_use` blocks.
  - On `state.turn >= config.max_turns` when the response contains `tool_use` blocks: do NOT execute those tools; append one `user` message containing synthetic error `ToolResult`s (`"stopped: turn limit reached"`) for every unexecuted `tool_use_id` (`FR-LOOP-04`, `FR-SESS-05`).
  - On interrupt before/during tool dispatch: append synthetic `"interrupted"` error `ToolResult`s for any `tool_use` blocks in the current response that did not run (including queued sub-agents if cancelled before completion) so history stays 1:1 valid for the next prompt (`FR-SESS-05`).
  - Keep `FatalProviderError` (including HTTP 401) raising out to `Session`/CLI.

- **Interactive Session Runner** (`src/devagent/session.py`):
  - `Session` class accepting `config`, `provider`, `emitter`, `registry`, `permission_checker`, `context_manager`, optional `initial_task: str | None = None`, injectable `input_fn: Callable[[], str] | None = None` (or `input_lines: Iterable[str]`), and injectable `clock: Callable[[], float] = time.monotonic` (`NFR-TEST-04`).
  - Emit `session.started` on start and `session.finished` on clean exit (`0`).
  - Run `initial_task` first if provided; then loop reading lines from `input_fn`:
    - Skip empty whitespace lines.
    - Handle `/exit` and `EOFError` (Ctrl+D) → emit `session.finished`, return `0`.
    - Handle `/context` → print current `context_pct()` and `session_input_tokens` / `session_output_tokens`.
    - Handle `/compact` → run summarization immediately (`FR-SESS-04`); if too few turns (`cut_idx == 0`), print one plain sentence and leave history unchanged.
    - Handle `/clear` → clear `history[:]`, call `context_manager.clear_current_context()`, keep `UsageTotals`, `prompts_completed`, and settings intact.
    - Regular prompts → run `run_loop(...)` with `SessionState.history` and active `SessionState.config`; increment `prompts_completed`; on `max_turns` print one plain stop sentence and stay open; on `context_stop_pct` print one plain sentence suggesting `/compact` or `/clear` and stay open; on `FatalProviderError` (401) print error and return exit `1`.

- **CLI update** (`src/devagent/cli.py`):
  - Change positional `task` argument to `nargs="?"` (`default=None`) so `devagent` runs interactively without arguments and `devagent "<task>"` runs `<task>` as prompt 1 then continues interactively (`FR-CLI-01`).
  - Wire `Session` instead of calling `run_loop()` directly once.

**Do NOT build:**
- `/model`, `/max-turns`, `/yes`, `/settings`, `/help` (Task 4.6).
- Two-stage Ctrl+C / double-press idle & active cancellation state machine (Task 4.6).
- `rich` live status display or removing turn numbers from `DisplayListener` (Task 5).

**Done when:**

1. `pytest` passes (no earlier tests broken or weakened). Tests cover at minimum:
   - `devagent` / `Session` with scripted input lines (`MockProvider`) runs 2+ prompts sharing history (`FR-SESS-01`, `NFR-TEST-04`).
   - `max_turns` stop with unexecuted `tool_use` blocks appends `"stopped: turn limit reached"` error `ToolResult`s, stays in session, and a second prompt executes cleanly (`FR-LOOP-04`, `FR-SESS-05`).
   - Context stop (`context_stop_pct`) keeps session open with `/compact` or `/clear` suggestion (`FR-CTX-08`, `FR-SESS-08`).
   - `/compact` summarizes; `/compact` with too few turns prints one sentence and makes zero API calls (`FR-SESS-04`).
   - `/clear` empties history and resets `context_pct` to `0.0%` while preserving cumulative `UsageTotals` and `prompts_completed` (`FR-SESS-04`).
   - `/exit` and Ctrl+D (`EOFError`) exit cleanly with code `0`; 401 exits with code `1` (`FR-SESS-08`, `FR-CLI-06`).
2. Run `devagent "Read pyproject.toml"` interactively: answers prompt 1, returns to input prompt; ask a follow-up referencing prompt 1, then type `/exit` and confirm exit `0`.

**Hand-off notes for Task 4.6:**
- `Session` owns the input loop, `clock`, `SessionState`, and `/` command dispatch. Add `/model`, `/max-turns`, `/yes`, `/settings`, `/help`, two-stage Ctrl+C, and the end-of-session quit summary directly inside `Session` (and validators in `config.py`).

---

## Task 4.6 — In-Session Settings Slash Commands & Two-Stage Ctrl+C

**Outcome:** Users can inspect and change `--model`, `--max-turns`, and `--yes` from inside a running session (validated like startup config, session-only, effective next prompt). Ctrl+C cancels active prompts/approvals safely while keeping valid history, double Ctrl+C during active cancellation force-exits `130`, and double Ctrl+C within 3 seconds at an idle prompt quits cleanly with exit `0` and a short session summary.

**Depends on:** Task 4.5

**Covers:** FR-CLI-03 (Ctrl+C at approval), FR-CLI-04 (in-session equivalents), FR-CLI-06, FR-CFG-04/05 (runtime validation & priority), FR-SESS-02, FR-SESS-03, FR-SESS-06, FR-SESS-07, FR-SESS-09. Architecture §4.5, §4.6, §5 (SIGINT).

**Build:**

- **Reusable config validators** (`src/devagent/config.py`):
  - Expose clean validation helpers (`validate_model`, `validate_max_turns`) used both at startup and by `Session` so invalid slash values name the field and fail without mutating active settings (`FR-CFG-04`).

- **Settings & help slash commands** (`src/devagent/session.py`):
  - `/help`: list all supported slash commands briefly.
  - `/model` (print active model) and `/model <name>` (validate non-empty string, update `SessionState.config` via `dataclasses.replace`, effective next prompt).
  - `/max-turns` (print active `max_turns`) and `/max-turns <n>` (validate positive integer >= 1, update `SessionState.config`, effective next prompt).
  - `/yes` (show current state, change nothing), `/yes on` (set `skip_approval=True` and print clear warning that interactive approvals are disabled while never-allowed and working-dir rules still apply), `/yes off` (set `skip_approval=False`).
  - `/settings`: print all effective session settings (excluding `api_key`).
  - Unknown `/...` commands: print short error hinting `/help`, make zero API calls (`FR-SESS-02`).

- **Two-stage Ctrl+C & approval interrupt** (`src/devagent/session.py`, `src/devagent/loop.py`, `src/devagent/listeners/display.py`):
  - **Idle prompt:** 1st Ctrl+C records `idle_ctrl_c_at = clock()` and prints `"Press Ctrl+C again to exit"`. 2nd Ctrl+C within `3.0` s (`clock() - idle_ctrl_c_at <= 3.0`) prints the end-of-session summary and exits `0`. Typing any character/command, starting a prompt, waiting `> 3.0` s, or having cancelled an active prompt resets `idle_ctrl_c_at = None` (`FR-SESS-06`).
  - **Running prompt:** 1st Ctrl+C sets `AgentState.cancelling = True` and `interrupted = True`, signals `SubAgentRunner.cancel()`, repairs any unexecuted `tool_use` blocks with `"interrupted"` error results, emits `loop.interrupted`, clears `cancelling`, and returns to input prompt (without setting `idle_ctrl_c_at`). 2nd Ctrl+C while `cancelling` is `True` force-exits immediately with code `130` (`FR-SESS-07`).
  - **Approval prompt:** Ctrl+C inside `approval_prompt` denies the call, triggers prompt cancellation via the active interrupt flag/callback, returns `"interrupted"` error result, and returns to the session prompt (`FR-CLI-03`).

- **End-of-session quit summary** (`src/devagent/session.py` / `display.py`):
  - On normal quit (`/exit`, Ctrl+D, idle double Ctrl+C), print one short summary: `prompts_completed`, `session_input_tokens`, `session_output_tokens`, and final `context_pct` (`FR-SESS-09`).

**Do NOT build:**
- `rich` live status display, removing turn numbers, or `agent_id` sub-agent lines in `DisplayListener` (Task 5).

**Done when:**

1. `pytest` passes. Tests cover at minimum:
   - `/model`, `/max-turns`, `/yes` (`bare`, `on`, `off`), `/settings`, `/help`, and unknown `/foo` command (`FR-SESS-02`, `FR-SESS-03`).
   - Invalid `/max-turns banana` or `/max-turns 0` prints error and keeps previous value (`FR-CFG-04`).
   - `/yes on` enables skip-approval from next prompt with warning, while `sudo` and `../` remain blocked (`FR-SESS-03`, `FR-PERM-02`).
   - Idle double Ctrl+C within `3.0` s exits `0`, after `> 3.0` s resets, and typing/prompt-cancel resets it (tested deterministically with injectable `clock` — `FR-SESS-06`, `NFR-TEST-04`).
   - Active prompt Ctrl+C cancels mid-batch with `"interrupted"` error `ToolResult`s and valid follow-up prompt (`FR-SESS-05`, `FR-SESS-07`).
   - Second Ctrl+C while cancellation is in progress exits `130` (`FR-SESS-07`, `FR-CLI-06`).
   - Ctrl+C at approval prompt denies tool and cancels active prompt (`FR-CLI-03`).
   - End-of-session summary on `/exit` includes prompts handled, total tokens, and final context % (`FR-SESS-09`).
2. Run `devagent` manually: test `/settings`, `/yes on` (verify warning), `/max-turns 1`, trigger a turn limit, then `/exit` and verify exit `0` + summary.

**Hand-off notes for Task 5:**
- Session, slash commands, history repair, and Ctrl+C control paths are complete. Task 5 focuses purely on terminal presentation (`rich` live status, non-TTY fallback, hiding turn numbers, interim text, `agent_id` labels, quiet footer, and NFR-USE-01 / exit-code audit).

---

## Task 5 — Live Status Display (`rich` + Plain Fallback), Interim Text & Shutdown Verification

**Outcome:** Turn numbers never appear in terminal output. Users see a single live status line (`rich` on TTY, plain lines when not a TTY) reflecting current work, one short permanent line per finished action (labeled with `agent_id` for parallel sub-agents), model interim text between tool calls, one-line errors, the final answer, and one quiet footer line. All exit paths (`0`, `1`, `130`) are verified end-to-end.

**Depends on:** Tasks 1–4.6

**Covers:** FR-CLI-02 (complete), FR-CLI-03 (status pause), FR-CLI-06, FR-LOG-05, FR-EVENT-02 (live status, `loop.assistant_text`, `subagent.*`, `session.*` display), NFR-USE-01 (error message quality, all paths), C10. Architecture §2 (Display Listener), §4.5.

**Build:**

- **Packaging update** (`pyproject.toml`):
  - Add `rich` as a runtime dependency (`C10`).

- **Display Listener rewrite** (`src/devagent/listeners/display.py`):
  - **No turn numbers:** Do NOT print `── Turn N ──` headers anywhere in terminal output (full turn numbers stay in `devagent.log` only).
  - **Live one-line status:** Use `rich.live.Live` / `Status` when `sys.stdout.isatty()` is True, falling back automatically to plain lines when not a TTY (`C10`, `FR-CLI-02`). Update status across: `Thinking...`, `Reading <path>...`, `Writing <path>...`, `Listing <path>...`, `Searching <pattern>...`, `Running <cmd>...`, `Running N sub-agents...`, `Compacting history...`.
  - **Approval pause:** Cleanly stop/pause any active `rich` live status before rendering `approval_prompt` (`[y/N]`) and resume afterward (`FR-CLI-03`).
  - **Permanent one-line finished actions:** Print one short permanent line per completed tool, context compaction, or sub-agent event; prefix parallel sub-agent started/finished/failed lines with `[<agent_id>]` (`FR-CLI-02`).
  - **Interim text & final answer:** Print `loop.assistant_text` cleanly between tool calls; print `loop.finished` final answer followed by one quiet footer line showing `context_pct` and cumulative session input/output tokens (`FR-CLI-02`, `FR-LOG-05`).
  - **One-line errors & `print_fatal`:** Render tool errors, denied actions, and fatal errors concisely with cause + consequence (`NFR-USE-01`).

- **Error message quality pass & exit code verification:**
  - Audit every user-visible error message (Config Loader, Provider, Session slash errors, Display Listener) against `NFR-USE-01` (cause, next action, resource/setting name).
  - Confirm exit codes `0` (`/exit`, Ctrl+D, idle double Ctrl+C), `1` (startup/config error, 401), and `130` (double Ctrl+C during active cancellation).

**Do NOT build:**
- New tools, new slash commands, or session-persistence features.

**Done when:**

1. `pytest` passes. Tests cover:
   - No turn-number headers appear in captured terminal output during a multi-turn prompt (`FR-CLI-02`).
   - Non-TTY fallback produces clean plain-line output without raw ANSI control garbage (`C10`).
   - Live status transitions (`Thinking...`, tool actions, `Running N sub-agents...`, `Compacting history...`) and approval pause work cleanly (`FR-CLI-02`, `FR-CLI-03`).
   - `loop.assistant_text` renders interim text before final answer, and quiet footer renders context % + cumulative session tokens (`FR-CLI-02`, `FR-LOG-05`).
   - Parallel `subagent.*` lines include `agent_id` (`FR-CLI-02`).
   - Exit codes `0`, `1`, and `130` verified in subprocess/session tests (`FR-CLI-06`).
   - A Display Listener exception does not crash the loop (`FR-EVENT-05`).
2. Run `devagent "Use sub-agents to read requirements.md and architecture.md in parallel"` with a real API key: verify live status, `agent_id`-labeled permanent lines, zero turn numbers, final answer + quiet footer, and clean `/exit` summary (`0`).

**Hand-off notes for Task 6:**
- All interactive session features and `rich`/fallback displays are complete. Task 6 hardens retries, startup latency, and full end-to-end interactive integration.

---

## Task 6 — Hardening: edge cases, retries, and end-to-end interactive integration

**Outcome:** The agent handles every failure mode in the requirements cleanly: transient API retries work, 401 exits `1`, 400 fails fast, tool/sub-agent errors stay isolated, multi-prompt sessions recover cleanly from turn limits, context limits, and Ctrl+C interrupts, and end-to-end integration tests pass offline.

**Depends on:** Tasks 1–5

**Covers:** NFR-REL-01..04, NFR-PERF-01, all of §5 (edge cases) not already covered in earlier tasks. Architecture §5 (concurrency and error handling — all rows).

**Build:**

- **API retry verification** (`src/devagent/provider.py` and tests):
  - Confirm retry logic handles: (a) two 5xx failures followed by success; (b) three consecutive 5xx failures → fatal error; (c) 429 with `Retry-After: 10` → waits >= 10 s (mock clock); (d) 401 → no retry, fatal error immediately (`exit 1`); (e) 400 → no retry, fatal error (`"prompt too long"` triggers `context.limit_reached` staying in session).

- **Edge cases from requirements §5** — implement or confirm coverage for each (`§5.1`–`§5.6`), including:
  - `/compact` when too few turns returns plain message without API calls; `/clear` resets `context_pct` to `0.0%` keeping session totals; `max_turns` and Ctrl+C repair unexecuted `tool_use` blocks so follow-up prompts succeed; unknown tool, tool exceptions, empty sub-agent answer, 3x sub-agent API failure.

- **NFR-PERF-01 check:** measure startup latency to ready prompt / first mock API call (`< 3.0` s via `time.perf_counter`).

- **Full interactive integration test** (`tests/test_integration.py`):
  - Drive `Session` offline via scripted input lines + `MockProvider` (no real TTY): prompt 1 reads & writes a file (with approval), `/yes on` enables skip-approval, prompt 2 hits `max_turns` on a tool call and recovers cleanly on prompt 3, `/context` & `/exit` produce non-zero cumulative totals, valid JSON log lines (`devagent.log`), and exit code `0`.

- **Coverage table audit:** verify every requirement ID in the Coverage Table below is implemented and tested.

**Do NOT build:** no new features. If hardening reveals a missing requirement, record it under "Needs decision" in `progress.md` and stop.

**Done when:**

1. `pytest` passes, including `tests/test_integration.py` and all retry/edge-case tests.
2. Clean real run `devagent "read requirements.md"` starts under 3 seconds, shows clean status + quiet footer with no turn numbers, supports a follow-up `/context` and `/exit`, and exits `0`.
3. All checks from Tasks 1–5 remain green.

---

## Coverage Table

Every requirement group and ID range maps to the task where it is implemented and verified.

| Requirement | First implemented in | Display / verification added in |
|---|---|---|
| FR-CFG-01..06 | Task 1 (startup), Task 4.6 (in-session overrides) | Task 5 (error audit), Task 6 |
| FR-LOOP-01..04 (single-run → per-prompt + repair) | Task 1, Task 4.5 (per-prompt & repair) | Task 5 (no turn nums), Task 6 |
| FR-LOOP-05..07 | Task 1 | Task 6 |
| FR-LOOP-08 (`loop.assistant_text`) | Task 1, Task 4.5 | Task 5 |
| FR-LOOP-09 (*Superseded by FR-SESS-05..07*) | Task 1 (history), Task 4 (subagent cancel), Task 4.5/4.6 (session) | Task 5 |
| FR-TOOL-01..02 | Task 1 | — |
| FR-TOOL-03..09 | Task 2 | — |
| FR-TOOL-10 (`create_sub_agent`) | Task 4 | Task 5 |
| FR-EVENT-01, FR-EVENT-05 | Task 1, Task 4 (`RLock`) | Task 6 |
| FR-EVENT-02 (core events) | Task 1 | — |
| FR-EVENT-02 (`context.*`, `pct_before`/`pct_after`, `loop.api_response` tokens) | Task 3 | Task 3, Task 5 (quiet footer) |
| FR-EVENT-02 (`subagent.*` + `agent_id`) | Task 4 | Task 5 |
| FR-EVENT-02 (`loop.assistant_text`, `session.*`) | Task 4.5 | Task 5 |
| FR-EVENT-03..04 (approval gate) | Task 2 | Task 5 (pause live status) |
| FR-PERM-01..05 | Task 2 | Task 4.6 (`/yes` warning) |
| FR-CTX-01..07 | Task 3 | Task 3, Task 5 |
| FR-CTX-08 (stay in session + `/compact`/`/clear` hint) | Task 3 (initial), Task 4.5 (stay open) | Task 5, Task 6 |
| FR-SUB-01..09 | Task 4 | Task 5 (`agent_id` display) |
| FR-CLI-01 (`devagent` / `devagent "<task>"`) | Task 1 (initial), Task 4.5 | Task 6 |
| FR-CLI-02 (live status, no turn nums, footer) | Task 1 (minimal), Task 3 (tokens) | Task 5 (full `rich` + fallback) |
| FR-CLI-03 (approval prompt + Ctrl+C) | Task 2 | Task 4.6 (Ctrl+C), Task 5 (pause) |
| FR-CLI-04 (startup flags + slash equivs) | Task 1 | Task 4.6 |
| FR-CLI-05 (*Superseded by FR-CLI-02 & FR-SESS-09*) | Task 1 (initial) | Task 4.6, Task 5 |
| FR-CLI-06 (exit codes `0`, `1`, `130`) | Task 1 (initial), Task 4.5/4.6 | Task 5 (verified) |
| FR-SESS-01, FR-SESS-04, FR-SESS-05, FR-SESS-08 | Task 4.5 | Task 5, Task 6 |
| FR-SESS-02, FR-SESS-03, FR-SESS-06, FR-SESS-07, FR-SESS-09 | Task 4.6 | Task 5, Task 6 |
| FR-LOG-01..04 | Task 1 | Task 6 |
| FR-LOG-05 (quiet footer & session summary) | Task 3 (initial) | Task 5 |
| NFR-REL-01..04 | Task 1, Task 3 (fail-fast 400) | Task 6 |
| NFR-SAFE-01..03 | Task 1, Task 2 | Task 4.6 (`/yes on` check) |
| NFR-PERF-01, NFR-PERF-02 | Task 1 | Task 6 |
| NFR-USE-01, NFR-USE-02 | Task 1, Task 2 | Task 5 (full audit) |
| NFR-MAINT-01, NFR-MAINT-02 | Task 1 | — |
| NFR-TEST-01..03 | Task 1, Task 2 | — |
| NFR-TEST-04 (injectable session input + clock) | Task 4.5, Task 4.6 | Task 6 |
| C10 (`rich` with plain-line fallback) | Task 5 | Task 5 |

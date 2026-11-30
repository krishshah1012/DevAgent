# DevAgent â€” Implementation Tasks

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
- `Message`: `role: str`, `content: str | list` â€” matches the Anthropic messages format exactly
- `ToolUseBlock`: `id: str`, `name: str`, `input: dict`
- `ModelResponse`: `content_blocks: list`, `input_tokens: int`, `output_tokens: int`, `cache_read_input_tokens: int`
- `ToolResult`: `tool_use_id: str`, `content: str`, `is_error: bool`
- `Event`: `name: str`, `turn: int | None`, `timestamp: str` (ISO 8601), `payload: dict`
- `UsageTotals`: `input_tokens: int`, `output_tokens: int` â€” mutable, owned by Context Manager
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

## Task 1 â€” Tracer bullet: working end-to-end path with one tool and a mock provider

**Outcome:** `devagent "read requirements.md"` runs against a real or mock API, reads the file, prints what it's doing, and exits with code 0. The project is installable, the test harness is in place, and every shared data structure and contract is defined. All subsequent tasks build on this without reshaping any of these foundations.

**Depends on:** nothing

**Covers:** FR-CFG-01..06, FR-LOOP-01..08, FR-TOOL-01..02, FR-TOOL-09 (path check only), FR-EVENT-01..02 (all events except context.* and subagent.*), FR-EVENT-05, FR-CLI-01, FR-CLI-04, FR-CLI-06, FR-LOG-01..04, NFR-SAFE-02, NFR-MAINT-02, NFR-TEST-01, NFR-PERF-02, C2 (Python version check). Architecture Â§1 (overview), Â§2 (all components as stubs or first implementations), Â§3 (all data structures), Â§4.1 (normal turn â€” basic).

**Build:**

- **Project setup:** `pyproject.toml` with package name `devagent`, Python â‰¥ 3.11 requirement, console script `devagent = devagent.cli:main`, dev dependencies for testing. Installable with `pip install -e .`.

- **All shared data structures:** Define every type listed under "Shared Contracts" above as dataclasses or typed named tuples in `src/devagent/models.py`. These are the contracts all tasks use; get the field names and types right now.

- **System prompt constant:** `src/devagent/prompts.py` â€” `SYSTEM_PROMPT` string with `{working_dir}` placeholder. Include all four rules from the Q&A. This is the only place the prompt lives.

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
  - Turn cycle (architecture Â§4.1): emit `loop.turn_started` â†’ (stub) context pre-call check â†’ emit `loop.api_request` â†’ call provider â†’ update context manager â†’ emit `loop.api_response` (with `context_pct`, `session_input_tokens`, `session_output_tokens`) â†’ dispatch tool calls sequentially â†’ append all ToolResults to history â†’ next turn.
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
  - In this task: implement only the path boundary check (architecture Â§6, step 2): resolve path args via `os.path.realpath()`, reject if outside `config.working_dir`. Return denied ToolResult if violated. Otherwise, auto-approve.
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
  - Wire: create Event Emitter, register Display Listener (observer) and Logger Listener (observer). Create Provider Wrapper (real Anthropic or mock if `--dry-run` is passed â€” only add this flag for development convenience, not part of requirements). Create tool registry with `read_file`. Create permission stub. Create context stub. Run Agent Loop.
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

## Task 2 â€” Full tool set and Permission & Approval system

**Outcome:** All five tools work. Write and shell operations require approval before executing. The path-boundary, sudo, and blocklist checks run before any prompt is shown. Approvals are interactive (y/n in the terminal), with the first 20 lines of new content shown for `write_file`. Skip-approval mode bypasses prompts but not safety checks.

**Depends on:** Task 1

**Covers:** FR-TOOL-03..09, FR-TOOL-01 (complete), FR-PERM-01..05, FR-EVENT-03..04, NFR-SAFE-01, NFR-SAFE-03, NFR-MAINT-01, NFR-USE-02, NFR-TEST-02, NFR-TEST-03. Architecture Â§4.2 (full), Â§6 (steps 2â€“5).

**Build:**

- **Shared output utility** (`src/devagent/tools/utils.py`):
  - `truncate_output(text: str, cap_chars: int) â†’ tuple[str, int]`: returns `(possibly_truncated_text, chars_omitted)`. If truncated, appends `\n[... {n} characters truncated]` to the returned text. Used by every tool that returns variable-length text.

- **Four remaining tools:**
  - `write_file(path, content, config)`: create parent directories if needed; overwrite file. No output truncation needed (the write itself produces no large output). Returns a brief confirmation ToolResult.
  - `list_directory(path, config)`: list immediate children with `name` and `type` ("file" or "directory"). Return as formatted text. Apply `truncate_output` with `config.tool_output_cap_chars`.
  - `search_files(pattern, directory, config)`: accept either a glob or a regex string; search the given directory (default: `config.working_dir`); return matching file paths with matching line and line number. Apply `truncate_output` with `config.tool_output_cap_chars`. No separate match-count limit.
  - `run_shell_command(command, config)`: run via `/bin/sh -c` as a subprocess. Inherit cwd and all environment variables from agent start. Enforce `config.shell_timeout_seconds`: kill subprocess on timeout, return error ToolResult stating the command timed out. Cap combined stdout + stderr at `config.shell_output_cap_bytes` (read in chunks; stop reading at cap; note bytes omitted). Decode to string. Apply `truncate_output` with `config.tool_output_cap_chars` on the decoded string. Return `{stdout: ..., stderr: ..., exit_code: ...}` as formatted text in ToolResult. Non-zero exit code is not an error (return `is_error=False`; model decides).

- **Register all five tools** in the Tool Registry with their correct `approval_category` and `path_arg_names`. `read_file`: category=auto, path_args=["path"]. `write_file`: category=requires, path_args=["path"]. `list_directory`: category=auto, path_args=["path"]. `search_files`: category=auto, path_args=["directory"]. `run_shell_command`: category=requires, path_args=[].

- **Full Permission & Approval pipeline** (replace stub in `src/devagent/permissions.py`). Implement all 7 steps from architecture Â§4.2 in order:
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

## Task 3 â€” Context Manager: token tracking, summarization, and context display

**Outcome:** After every turn, the terminal shows the real context percentage and the session's cumulative input and output token counts. When context approaches the limit, the agent summarises old history. If the limit is still exceeded after summarisation, the agent stops cleanly with exit code 1. Sub-agent tokens are counted from Task 4 onward.

**Depends on:** Tasks 1, 2

**Covers:** FR-CTX-01..08, FR-EVENT-02 (`loop.api_response` session token fields, `context.*` events), FR-LOG-05, FR-CLI-02 (context and token display). Architecture Â§3 (UsageTotals), Â§4.4 (full), Â§5 (context edge cases).

**Build:**

- **Full Context Manager** (replace no-op bodies in `src/devagent/context.py`):
  - `record(input_tokens, output_tokens, cache_read_input_tokens)`: add all three to `UsageTotals.input_tokens`; add `output_tokens` to `UsageTotals.output_tokens`. Compute `context_pct = (input_tokens + cache_read_input_tokens + output_tokens) / usable_window * 100` where `usable_window = config.context_window - config.max_output_tokens_reserved`. Store last response's token counts for the pre-call estimate.
  - `add_subagent_tokens(input_tokens, output_tokens)`: add directly to `UsageTotals` (no context_pct update â€” these tokens already happened).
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
    - **Success**: replace the prefix slice in the history list with one assistant message whose content is the summary text. Emit `context.summarized` with `messages_removed` and `summary_length_tokens` (approximate: `len(summary_text) // 4`).
    - **Failure** (provider raises any error): log warning via emitter (use `tool.error` or a plain print to stderr â€” do not crash). Keep history unchanged. If `context_pct < context_stop_pct`, proceed.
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
  - On `context.limit_reached`: print the reason clearly â€” the display listener will also receive the final summary request from `loop.finished` or equivalent; make sure the final summary is printed here too.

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

## Task 4 â€” Sub-agents: parallel read-only research workers

**Outcome:** The model can call `create_sub_agent` to start one or more independent research workers. Up to `max_subagent_concurrency` run in parallel; the rest queue. Each worker has its own history, can only read files, and cannot spawn further sub-agents. When all workers in a response finish, the parent continues. Ctrl+C cancels in-flight workers and exits cleanly.

**Depends on:** Tasks 1, 2, 3

**Covers:** FR-SUB-01..09, FR-TOOL-10, FR-EVENT-02 (`subagent.*` events), FR-LOOP-09 (sub-agent cancellation), FR-PERM-01 (`create_sub_agent` auto-approved). Architecture Â§4.3 (full), Â§5 (concurrency and error handling â€” sub-agent section).

**Build:**

- **Sub-agent Runner** (`src/devagent/subagent.py`):
  - `run_subagents(tasks: list[str], config: Config, provider, emitter) â†’ list[SubAgentResult]`
  - Creates a `threading.Semaphore(config.max_subagent_concurrency)` and a `threading.Event` for cancellation (set when `AgentState.interrupted` is True).
  - Submits all tasks to a `concurrent.futures.ThreadPoolExecutor`. Each thread:
    1. Acquires the semaphore.
    2. Checks the cancellation event; if set, releases semaphore and returns a cancellation `SubAgentResult`.
    3. Builds a `Config` copy with `is_subagent=True`. Builds a **private** Event Emitter (no external listeners registered â€” sub-agent events are isolated).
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

**Hand-off notes for Task 5:**
- `subagent.started/finished/failed` events are emitted on the parent's emitter but nothing renders them yet. Task 5 adds display for them.
- Sub-agent cancellation on SIGINT is wired. Task 5 verifies the display output for the interrupted path.

---

## Task 5 â€” Complete display and all shutdown paths

**Outcome:** Every event the agent can emit has a rendered output in the terminal. The final summary always prints all five required fields (FR-CLI-05). Every shutdown path (task complete, turn limit, context limit, interrupted, fatal error) exits with the correct code and displays the reason clearly.

**Depends on:** Tasks 1, 2, 3, 4

**Covers:** FR-CLI-02 (complete), FR-CLI-05, FR-CLI-06, FR-LOOP-09 (exit 130 display), FR-EVENT-02 (subagent.* display), NFR-USE-01 (error message quality, all paths). Architecture Â§4.5 (all shutdown rows).

**Build:**

- **Display Listener additions** (`src/devagent/listeners/display.py`):
  - On `subagent.started(task)`: print "Starting sub-agent: {task[:80]}".
  - On `subagent.finished(task, result)`: print "Sub-agent done: {task[:60]} â†’ {len(result)} chars".
  - On `subagent.failed(task, error)`: print "Sub-agent failed: {task[:60]} â€” {error}".
  - On `loop.interrupted`: print "Interrupted. Stopping after current operation." Then print the final summary.
  - On fatal error (the loop raises and the CLI catches it): the CLI calls a `display.print_fatal(reason)` function before exiting. This must name the cause, state that the agent is stopping, and name the resource involved (NFR-USE-01).
  - **Final summary** (called on `loop.finished`, `loop.turn_limit_reached`, `loop.interrupted`, `context.limit_reached`, and fatal error path in CLI):
    - Print a clear separator line.
    - Reason for stopping (one of: "Task complete", "Turn limit reached", "Context limit reached", "Interrupted by user", "Fatal error: {reason}").
    - Total turns completed.
    - Cumulative input tokens (from last `loop.api_response` payload's `session_input_tokens`).
    - Cumulative output tokens (from last `loop.api_response` payload's `session_output_tokens`).
    - Final context percentage (from last `loop.api_response` payload's `context_pct`; 0.0 if no turn completed).
    - The Display Listener must store the last `loop.api_response` payload to have these values available when the final event fires.

- **Error message quality pass:** review every user-visible message in Display Listener and in the CLI error paths (Config Loader errors, Provider fatal error). Each message must name: (1) specific cause, (2) what the agent will do next, (3) file/command/setting involved where applicable (NFR-USE-01). Rewrite any message that does not meet all three criteria.

- **Exit code verification**: confirm in the CLI entry point that all five shutdown triggers produce the correct exit codes: 0 for complete/turn-limit, 1 for context-limit/fatal-error, 130 for SIGINT.

**Do NOT build:**
- Any new tools or backend logic. This task is display and shutdown only.

**Done when:**

1. `pytest` passes. Tests must cover:
   - Final summary: mock a complete run; the last terminal output contains all five fields: reason, turns, in-tokens, out-tokens, context-pct.
   - Each shutdown path produces the correct exit code (use subprocess to run devagent and check returncode).
   - `subagent.started/finished/failed` events produce terminal output.
   - `loop.interrupted` prints the interrupt message then the final summary.
   - A Display Listener listener exception does not crash the loop (FR-EVENT-05).
2. Run `devagent "read requirements.md"` and verify: after exit, the last terminal block shows all five fields of the final summary with real token counts.
3. Run `devagent "run: sleep 10"`, then press Ctrl+C during the approval prompt. The agent denies the action, prints the interrupt message, prints the final summary, and exits with code 130.

**Hand-off notes for Task 6:**
- The system is fully functional. Task 6 verifies edge cases and reliability under failure conditions.

---

## Task 6 â€” Hardening: edge cases, retries, and integration

**Outcome:** The agent handles every failure mode in the requirements without crashing: persistent API failures stop it cleanly, context overflow on the first turn stops it cleanly, all tool error cases produce correct results and continue the loop. An end-to-end integration test confirms the whole system works together.

**Depends on:** Tasks 1â€“5

**Covers:** NFR-REL-01..04, NFR-PERF-01, all of Â§5 (edge cases) not already covered in earlier tasks. Architecture Â§5 (concurrency and error handling â€” all rows).

**Build:**

- **API retry verification** (in `src/devagent/provider.py` and tests):
  - Confirm the existing retry logic handles: (a) two 5xx failures followed by success â†’ one successful turn; (b) three consecutive 5xx failures â†’ fatal error raised to the loop; (c) 429 with `Retry-After: 10` â†’ waits at least 10 s before retry (use a mock clock in tests); (d) 401 â†’ no retry, fatal error immediately.

- **Edge cases from requirements Â§5** â€” implement or confirm coverage for each:
  - `read_file` on non-existent path â†’ `ToolResult(is_error=True, content="file not found: {path}")`, loop continues.
  - `write_file` to a path whose parent directories do not exist â†’ auto-create directories, write succeeds.
  - `run_shell_command` produces stderr but exits with code 0 â†’ both stdout and stderr in result, `is_error=False`.
  - `run_shell_command` exits with non-zero code â†’ `is_error=False`, exit_code in result, model decides.
  - `search_files` output exceeds `tool_output_cap_chars` â†’ truncated with suffix.
  - Model returns unknown tool name â†’ error result `{"error": "unknown tool: <name>"}`, loop continues.
  - Model returns a response with no content and no tool calls â†’ `loop.finished`, exit 0.
  - Sub-agent finishes with empty final message â†’ parent receives `{"result": ""}`.
  - Sub-agent API call fails 3 times â†’ structured failure ToolResult to parent.
  - `context_pct >= context_stop_pct` before first turn runs (history already too large at startup) â†’ `context.limit_reached`, exit 1, never makes an API call.
  - Config: TOML parse error â†’ startup error naming file and location. `context_warn_pct >= context_stop_pct` â†’ startup validation error. `ANTHROPIC_API_KEY` set but invalid â†’ first API call returns 401 â†’ agent stops, authentication error message, exit 1 (no retry).

- **NFR-PERF-01 check**: measure time from CLI invocation to first API call (using a mock provider). Must be under 3 seconds. Add a test that asserts this (measure with `time.perf_counter`).

- **Full integration test** (in `tests/test_integration.py`):
  - Use mock provider scripted to: (1) return a `read_file` call; (2) return a `write_file` call; (3) return no tool calls (done).
  - Run against a temporary directory.
  - Confirm: file is written with the expected content; all events appear in the log file; exit code is 0; final summary contains all 5 fields; cumulative token counts are non-zero.

- **Coverage table audit**: verify every requirement ID in the coverage table at the bottom of this file lands in the stated task and is tested.

**Do NOT build:** no new features. If hardening reveals a missing requirement, record it under "Needs decision" in progress.md and stop.

**Done when:**

1. `pytest` passes, including the integration test and all retry tests.
2. Run `devagent "read requirements.md"` from scratch (clean install, real API key). Measure startup time. Confirm it is under 3 seconds to first API call.
3. Run `devagent --yes "create a file called test_output.txt"`. File is created. No approval prompt shown. Exit 0.
4. All prior manual checks from Tasks 1â€“5 still pass.

---

## Coverage Table

Every requirement group and ID range maps to exactly one task where it is first fully implemented and tested. Tasks that add display for a requirement are listed separately.

| Requirement | First implemented in | Display/verification added in |
|-------------|---------------------|-------------------------------|
| FR-CFG-01..06 | Task 1 | â€” |
| FR-LOOP-01..08 | Task 1 | Task 5 (shutdown display) |
| FR-LOOP-09 (SIGINT basic) | Task 1 | Task 5 (display + exit 130) |
| FR-LOOP-09 (sub-agent cancel) | Task 4 | Task 5 |
| FR-TOOL-01 (registry shape) | Task 1 | â€” |
| FR-TOOL-02 (read_file) | Task 1 | â€” |
| FR-TOOL-03..09 | Task 2 | â€” |
| FR-TOOL-10 (create_sub_agent) | Task 4 | Task 5 |
| FR-EVENT-01, FR-EVENT-05 | Task 1 | â€” |
| FR-EVENT-02 (most events) | Task 1 | â€” |
| FR-EVENT-02 (context.* events) | Task 3 | Task 3 |
| FR-EVENT-02 (subagent.* events) | Task 4 | Task 5 |
| FR-EVENT-02 (session tokens in loop.api_response) | Task 3 | Task 3 |
| FR-EVENT-03..04 (approval gate) | Task 2 | â€” |
| FR-PERM-01..05 | Task 2 | â€” |
| FR-CTX-01..08 | Task 3 | Task 3 |
| FR-SUB-01..09 | Task 4 | Task 5 |
| FR-CLI-01, FR-CLI-04, FR-CLI-06 | Task 1 | Task 5 (all codes verified) |
| FR-CLI-02 (minimal display) | Task 1 | â€” |
| FR-CLI-02 (context + token display) | Task 3 | Task 3 |
| FR-CLI-02 (subagent display) | Task 4 | Task 5 |
| FR-CLI-03 (approval prompt) | Task 2 | â€” |
| FR-CLI-05 (final summary) | Task 5 | Task 5 |
| FR-LOG-01..04 | Task 1 | â€” |
| FR-LOG-05 | Task 3 | Task 3 |
| NFR-REL-01 (loop exception handling) | Task 1 | Task 6 (verify) |
| NFR-REL-02..04 (retries/backoff) | Task 1 | Task 6 (verify edge cases) |
| NFR-SAFE-01 (path boundary) | Task 1 (stub), Task 2 (full) | â€” |
| NFR-SAFE-02 (API key isolation) | Task 1 | â€” |
| NFR-SAFE-03 (never-allowed patterns) | Task 2 | â€” |
| NFR-PERF-01 (startup < 3 s) | Task 1 | Task 6 (measured) |
| NFR-PERF-02 (dispatch < 50 ms) | Task 1 | â€” |
| NFR-USE-01 (error message quality) | Task 1 (partial) | Task 5 (full review) |
| NFR-USE-02 (write_file preview) | Task 2 | â€” |
| NFR-MAINT-01 (one registry entry per tool) | Task 1 | â€” |
| NFR-MAINT-02 (provider interface) | Task 1 | â€” |
| NFR-TEST-01 (mock provider) | Task 1 | â€” |
| NFR-TEST-02 (tools in isolation) | Task 2 | â€” |
| NFR-TEST-03 (mock approval callable) | Task 2 | â€” |


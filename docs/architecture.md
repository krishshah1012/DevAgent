# DevAgent — Architecture

**Version:** 1.0  
**Status:** Draft  
**Source:** `docs/requirements.md` v1.0 + architecture Q&A (2026-11-30)

---

## 1. Overview

DevAgent is a single-process interactive terminal agent. At startup the CLI loads initial config and wires shared components; then **Session** takes over — reading prompts or slash commands from the user, owning shared History and Context Manager across prompts, and invoking **Agent Loop** one prompt at a time until the user quits or hits an unrecoverable startup/401 error. Everything that touches the terminal or log file goes through listeners (`rich` live status on TTY with plain-line fallback); the loop never does I/O directly.

```mermaid
flowchart TD
    CLI["CLI Entry Point"] -->|Config| CFG["Config Loader"]
    CFG --> SESS["Session\n(Input Reader & Slash Commands)"]
    CLI -->|optional task| SESS
    SESS -->|one prompt + shared History| LOOP["Agent Loop"]

    LOOP -->|complete| PW["Provider Wrapper"]
    PW <-->|HTTPS| API[("Anthropic API")]
    CTX -.->|summarize call| PW

    SESS --> EE["Event Emitter"]
    LOOP --> EE
    EE --> DL["Display Listener"]
    EE --> LL["Logger Listener"]

    LOOP --> PA["Permission & Approval"]
    PA -.->|approval prompt| DL
    PA --> TR["Tool Registry"]
    TR --> TOOLS["read_file · list_directory\nsearch_files · write_file\nrun_shell_command"]
    TR --> SAR["Sub-agent Runner"]
    SAR --> SUBLOOP["Sub-agent Loop\n(loop instance)"]
    SUBLOOP -->|complete| PW

    SESS --> CTX["Context Manager"]
    LOOP --> CTX
```

---

## 2. Components and Responsibilities

| Component | Responsible for | Must NOT do | Requirements |
|-----------|----------------|-------------|--------------|
| **CLI Entry Point** | Parse optional initial task & CLI flags; resolve and load initial config; validate Python version; wire Session and listeners; set exit code | Contain loop/session logic; run more than once | FR-CLI-01, FR-CLI-04, FR-CLI-06, FR-CFG-01, FR-CFG-05, C2 |
| **Config Loader** | Read TOML file; merge with CLI flags in priority order; apply defaults; validate values (including reusable validators for slash overrides); expose Config | Make API calls; start loop | FR-CFG-01..06 |
| **Session (Input & Slash Handler)** | Own shared `History`, `ContextManager`, active `Config`, `prompts_completed`, and idle 3 s Ctrl+C state; run input loop (or injectable input source for tests); handle slash commands locally; invoke Agent Loop per prompt | Modify tool permissions beyond active Config; touch disk for save/resume | FR-SESS-01..09, NFR-TEST-04 |
| **Agent Loop** | Run one prompt against shared History; reset per-prompt turn & interrupt state; dispatch tools sequentially + sub-agent batch; repair unexecuted `tool_use` blocks on interrupt/turn-limit; emit all events | Print or log directly; own multi-prompt lifecycle | FR-LOOP-01..08 |
| **Event Emitter** | Register observer listeners; deliver events synchronously in registration order; catch and print listener exceptions to stderr | Give listeners any control over loop flow | FR-EVENT-01, FR-EVENT-02, FR-EVENT-05, NFR-PERF-02 |
| **Permission & Approval** | Run the three-step check (path boundary → never-allowed patterns → approval gate) for every tool call; hold the single approval-callable slot; default to deny when slot is empty | Be bypassed by configuration for path-boundary or never-allowed rules | FR-PERM-01..05, NFR-SAFE-01, NFR-SAFE-03 |
| **Tool Registry** | Map tool name → (function, approval category, path-argument names, JSON schema); expose schemas for API requests; route execution calls | Enforce permissions; manage history | FR-TOOL-01, NFR-MAINT-01 |
| **Tools** (5 impls) | Implement `read_file`, `write_file`, `list_directory`, `search_files`, `run_shell_command`; apply output/byte caps; return a structured ToolResult | Access or modify history; emit events; check permissions themselves | FR-TOOL-02..09 |
| **Sub-agent Runner** | Manage the concurrency semaphore; start sub-agent loop instances in threads; block `create_sub_agent` until all in-response sub-agents finish; prevent recursion via depth flag | Modify parent history; pass parent history to sub-agent | FR-SUB-01..09 |
| **Context Manager** | Compute context_pct after each response; compute pre-call estimate; decide when to summarize; walk History to find the cut point; accumulate session token totals including sub-agent contributions | Dispatch API calls directly; own History | FR-CTX-01..08, FR-LOG-05 |
| **Provider Wrapper** | Format messages and tool schemas into Anthropic API requests (never enabling extended thinking); parse responses into a typed ModelResponse; run exponential-backoff retries; honour 429 `Retry-After`; fail fast on 400 and 401 | Contain business logic; know about history structure | NFR-REL-02..04, NFR-MAINT-02, NFR-TEST-01 |
| **Display Listener** | Render live one-line status (`rich` on TTY, plain lines otherwise), permanent 1-line finished actions (no turn numbers), `agent_id`-labeled sub-agent lines, interim text, approval prompts (pausing live status), final answer, quiet footer, and session quit summary | Control the loop; show turn numbers; write to the log file | FR-CLI-02, FR-CLI-03, FR-LOG-05, FR-SESS-09, NFR-USE-01, NFR-USE-02, C10 |
| **Logger Listener** | Write one JSON line per event to the log file; catch I/O errors and print a one-time warning to stderr | Crash the loop; truncate tool results beyond the configured cap | FR-LOG-01..04 |

---

## 3. Data Model

**Config** — All settings from FR-CFG-02 plus the resolved working directory (absolute real path of the directory at agent start). Produced by Config Loader as a frozen dataclass. Shared by reference within one prompt; replaced on `SessionState.config` when validated in-session slash commands change `model`, `max_turns`, or `skip_approval` (effective from the next prompt, session-only). The API key lives here but is never written to any event, log entry, or terminal output.

**History** — An ordered list of Message records owned by **Session** (for the parent session) or by one **Sub-agent** loop instance. Each message is one of: user message (text), assistant message (text and/or a list of tool-use blocks), or tool-result message (tool_use_id, content string, is_error flag). Only the owning loop or `/clear` / `/compact` mutates it. The Context Manager receives a reference and may replace a prefix slice in-place during summarization. Every `tool_use` block MUST always have a matching `tool_result` before a prompt returns control to the Session.

**ModelResponse** — Returned by the Provider Wrapper per API call. Contains: a list of content blocks (text and/or tool-use blocks), and a usage record (input_tokens, output_tokens, cache_read_input_tokens). Consumed by the Agent Loop and Context Manager within the same turn; not stored beyond it.

**ToolResult** — Produced by a tool function, by Permission & Approval on denial or blockage, or by the Sub-agent Runner on sub-agent failure. Contains: tool_use_id (str), content (str), is_error (bool). The Agent Loop converts this to a tool-result message and appends it to History.

**Event** — A named notification with: event_name (str), turn (int | None), timestamp (ISO 8601 str), payload (dict matching the table in FR-EVENT-02). Created by the loop before emission; passed unchanged to every registered listener.

**UsageTotals** — Held by the parent's Context Manager: session_input_tokens (int), session_output_tokens (int). Updated after every parent API call. When a sub-agent finishes, the Sub-agent Runner returns the sub-agent's cumulative token counts alongside its final answer; the Context Manager adds them to these totals.

**SessionState** — Held by `Session` for the whole process: `history` (`list[Message]`), `config` (`Config`), `prompts_completed` (`int`), `idle_ctrl_c_at` (`float | None` from injected clock), `in_prompt` (`bool`). Never persisted to disk.

**AgentState** — Held per prompt by the Agent Loop: `turn` (`int`, reset to 0 per prompt), `interrupted` (`bool`, reset to False per prompt), `cancelling` (`bool`, True while tearing down after 1st active Ctrl+C), `stop_reason` (`str | None`, returned to `Session`).

---

## 4. Critical Flows

### 4.1 Normal turn

```mermaid
sequenceDiagram
    participant L as Agent Loop
    participant C as Context Manager
    participant P as Provider Wrapper
    participant E as Event Emitter
    participant PA as Permission & Approval
    participant T as Tool Registry

    L->>E: loop.turn_started(n)
    L->>C: pre_call_check(history)
    Note over C: may trigger summarization (section 4.4)
    L->>E: loop.api_request(msg_count, est_tokens)
    L->>P: complete(messages, tool_schemas)
    P-->>L: ModelResponse
    L->>C: record(input_tok, output_tok, cache_tok)
    L->>E: loop.api_response(context_pct)
    opt interim text alongside tool calls
        L->>E: loop.assistant_text(text)
    end

    loop each tool_call in response — sequential
        L->>PA: check(tool_name, args)
        PA-->>L: approved | denied | blocked
        alt approved
            L->>E: tool.started(name, args)
            L->>T: execute(name, args)
            T-->>L: ToolResult
            L->>E: tool.finished / tool.error
        else denied or blocked
            L->>E: tool.denied(name, args, reason)
        end
    end

    Note over L: If interrupted or max_turns stops before dispatch, fill unexecuted tool_use_ids with error ToolResults
    L->>L: append all ToolResults to History
```

### 4.2 Tool call: permission check and approval

Permission & Approval runs these steps in order for every tool call. No step may be skipped or reordered.

1. **Path boundary check** (for path-accepting tools): resolve all path arguments with `realpath()`; if any resolves outside the working directory → return error ToolResult, emit `tool.denied`. Done.
2. **Never-allowed pattern check** (`run_shell_command` only): test the command string against the `sudo` prefix and `shell_blocklist`; if matched → return error ToolResult, emit `tool.denied`. Done.
3. **Recursion guard** (`create_sub_agent` only): if the depth flag is set (call is from within a sub-agent) → return error ToolResult, emit `tool.denied`. Done.
4. **Category lookup**: look up the tool name in the Tool Registry to get its approval category.
5. **Auto-approved**: proceed directly to execution.
6. **Requires-approval** (and skip-approval mode is off): call the approval-callable slot.
   - Slot is filled (Display Listener): show prompt; wait for `y`/`n`.
     - `y` → emit `tool.approved`; proceed to execution.
     - `n` → return denial ToolResult; emit `tool.denied`. Done.
   - Slot is empty: return denial ToolResult; emit `tool.denied`. Done (FR-EVENT-04).
7. **Requires-approval, skip-approval mode on**: proceed directly to execution. Never-allowed steps 1–3 still ran.

### 4.3 Sub-agent run

When one or more `create_sub_agent` tool calls appear in a single model response:

1. Permission & Approval classifies `create_sub_agent` as auto-approved; no prompt, no path check.
2. Sequential approval loop completes for all tool calls in the response (regular tools execute and return immediately; `create_sub_agent` calls are handed to the Sub-agent Runner without waiting).
3. The Sub-agent Runner starts up to `max_subagent_concurrency` sub-agent threads immediately; excess requests queue in the runner.
4. Each sub-agent thread runs a full loop instance: empty History, read-only tool set (`read_file`, `list_directory`, `search_files`), same Config, depth flag set to block `create_sub_agent` calls.
5. When a sub-agent ends (normally or by failure), the thread returns: final answer text, cumulative input tokens, cumulative output tokens, and a failure reason if applicable.
6. After all sub-agent threads for this response have finished, the runner produces one ToolResult per call. The parent loop appends them all to History.
7. The parent's Context Manager adds each sub-agent's token counts to UsageTotals.

### 4.4 Context check and summarization

Runs at two points each turn: (a) right after recording API response tokens, and (b) in the pre-call estimate before the next API request.

1. Compute `context_pct = (input_tokens + cache_read_input_tokens + output_tokens) ÷ usable_window × 100`.
2. If `context_pct ≥ context_stop_pct`: emit `context.limit_reached`; stop loop; exit 1.
3. If `context_pct ≥ context_warn_pct`: emit `context.warn`; begin summarization:
   - Walk History from the end, counting complete turns. A complete turn = one assistant message plus all its tool-result messages. Retain the last `summarization_keep_turns` turns. The cut must not split a tool-use block from its result.
   - Emit `context.summarizing`.
   - Call Provider Wrapper with the prefix messages to summarize, the summarization system prompt (FR-CTX-06), and no tools.
   - **Success**: replace the prefix with one summary message; emit `context.summarized`.
   - **Failure**: log warning; keep History unchanged. If still below `context_stop_pct`, proceed.
   - **Post-summarization `context_pct ≥ context_warn_pct` but `< context_stop_pct`**: proceed without re-summarizing this cycle.
4. Pre-call estimate: `last_input_tokens + last_output_tokens + (new_tool_result_chars ÷ 4)`. If this exceeds `context_warn_pct`, re-run step 3 before making the next API call.

### 4.5 Outcomes and shutdown

#### Per-prompt outcomes (Session stays open)

| Trigger | Sequence | Next state |
|---------|----------|------------|
| Model returns no tool calls | Emit `loop.finished` (final answer + quiet footer); increment `prompts_completed` | Return to Session input prompt |
| Turn count reaches `max_turns` | Do not execute pending tools; attach `"stopped: turn limit reached"` error `ToolResult`s; emit `loop.turn_limit_reached`; show plain 1-sentence stop message | Return to Session input prompt |
| Context limit reached (`>= context_stop_pct` or HTTP 400 `"prompt too long"`) | Emit `context.limit_reached`; show plain message suggesting `/compact` or `/clear`; keep history valid | Return to Session input prompt |
| Single Ctrl+C during active prompt (or at approval prompt) | Wait for current sync tool / cancel sub-agents (deny first if at approval prompt); attach `"interrupted"` error `ToolResult`s for unexecuted calls; emit `loop.interrupted`; reset prompt interrupt state | Return to Session input prompt |
| Persistent non-401 API error (e.g. mistyped `/model`, 400, 3x 5xx/429/network) | Stop active prompt; show `NFR-USE-01` cause, next step, and setting (e.g. `model`); keep history valid | Return to Session input prompt |

#### End-of-session exits (process terminates)

| Trigger | Sequence | Exit code |
|---------|----------|-----------|
| `/exit`, Ctrl+D at empty prompt, or 2nd Ctrl+C within 3 s at idle prompt | Emit `session.finished`; print short session summary (prompts handled, total tokens, final context %) | `0` |
| Startup / TOML / config validation error | Print startup error naming field/path to stderr before Session starts | `1` |
| HTTP 401 authentication failure (invalid `ANTHROPIC_API_KEY`) or unhandled non-API fatal error | Print fatal cause to stderr; end Session cleanly | `1` |
| 2nd Ctrl+C while cancellation teardown of a running prompt is still in progress | Force-quit immediately (`os._exit` / `SystemExit(130)`) | `130` |

### 4.6 Interactive session and slash-command flow

1. At startup, CLI loads initial `Config` (or exits `1`), creates `Session`, `EventEmitter`, `DisplayListener`, `LoggerListener`, `ToolRegistry`, `PermissionChecker`, `ContextManager`, and `Provider`, and emits `session.started`.
2. If an initial task argument was supplied (`devagent "<task>"`), Session submits it as prompt 1 directly before reading interactive input.
3. On each iteration of the input loop (reading from `sys.stdin` or an injected line source in tests):
   - Empty whitespace lines re-prompt (typing resets any idle Ctrl+C hint).
   - Lines starting with `/` go to the local slash-command handler (zero LLM calls, zero `prompts_completed` increment):
     - `/help`, `/settings`, `/context`, `/compact`, `/clear`, `/exit`
     - `/model [<name>]`, `/max-turns [<n>]`, `/yes [on|off]` — validated via Config Loader rules (`FR-CFG-04`) and applied to `SessionState.config` from the next prompt.
     - Unknown `/` commands print a one-line error hinting `/help`.
   - Any other line resets the idle Ctrl+C timer, passes shared `history`, `context_manager`, and active `SessionState.config` to `run_loop()`, and returns to step 3 when the prompt ends.

---

## 5. Concurrency and Error Handling

**Parent loop thread:** Single-threaded within one prompt. Regular tool calls are dispatched sequentially; `create_sub_agent` calls in one response batch concurrently in the Sub-agent Runner. `EventEmitter` uses a `threading.RLock` around registration and listener delivery so concurrent sub-agent events never interleave terminal prints or JSON log lines.

**Sub-agent threads:** Each sub-agent runs in a dedicated thread managed by the Sub-agent Runner. A semaphore (capacity = `max_subagent_concurrency`) limits how many run simultaneously; the rest wait in a queue. The parent loop is blocked on the runner until all sub-agent threads for the current model response have returned.

**SIGINT (two-tier state machine):**
- **At idle input prompt:** First Ctrl+C records `idle_ctrl_c_at = clock()` and prints `"Press Ctrl+C again to exit"`. A second Ctrl+C while `(clock() - idle_ctrl_c_at) <= 3.0` exits cleanly with code `0`. Any typing, starting a prompt, waiting `> 3.0` s, or cancelling a running prompt clears `idle_ctrl_c_at`.
- **During a running prompt (including sub-agents or `[y/N]` approval prompt):** First Ctrl+C marks `AgentState.cancelling = True` and `interrupted = True`, signals the Sub-agent Runner's cancellation event, and (if waiting at an approval prompt) treats the pending tool as denied. The loop finishes any synchronous tool, gives every unexecuted `tool_use` an `"interrupted"` error `ToolResult`, emits `loop.interrupted`, clears `cancelling`, and returns to the idle input prompt (`idle_ctrl_c_at` remains `None`). A **second** Ctrl+C received while `AgentState.cancelling` is still `True` terminates immediately with exit code `130`.

**API retries (Provider Wrapper):**

| Response | Action |
|----------|--------|
| 5xx or network timeout | Exponential backoff (1 s, 2 s, 4 s); max 3 attempts total |
| HTTP 429 | Wait `Retry-After` seconds if header present; else apply backoff; counts as one attempt |
| HTTP 401 | Raise fatal error immediately; no retry |
| HTTP 400 (including `"prompt too long"`) | Raise fatal error immediately; no retry. For `"prompt too long"`, Agent Loop emits `context.limit_reached` and exits 1 |
| 3rd consecutive failure | Raise fatal error; Agent Loop catches it and shuts down cleanly |

**Listener exceptions (Event Emitter):** Each listener call is wrapped in a try/except. On exception, the traceback is printed to stderr and delivery continues to the next listener. The loop never sees the exception.

**Tool exceptions (Agent Loop):** Each tool execution is wrapped in a try/except. If the tool raises, the exception message becomes the ToolResult content with `is_error=True`. The loop continues to the next tool call or turn.

**Malformed model response (Agent Loop):** If the Provider Wrapper returns a response the loop cannot parse (missing required fields, unexpected types), the loop treats it as a fatal error and shuts down cleanly with exit code 1.

---

## 6. Security Boundaries

Checks run in this fixed order. No check may be skipped or reordered by configuration.

1. **API key isolation** (Config Loader, startup): API key is read exclusively from `ANTHROPIC_API_KEY`. It is stored in Config but is never written to any file, event payload, log entry, or terminal output (NFR-SAFE-02).
2. **Path boundary** (Permission & Approval, before approval gate): every path argument is resolved with `os.path.realpath()` before comparison against the working directory. Symlinks are followed to their target; if the target is outside the working directory, the call is blocked and returns an error ToolResult. No approval prompt is shown (FR-PERM-05, NFR-SAFE-01).
3. **Never-allowed shell patterns** (Permission & Approval, before approval gate): `sudo` prefix and `shell_blocklist` prefix patterns are evaluated before the approval prompt is shown. `shell_blocklist` entries can only add restrictions; they cannot relax the built-in `sudo` or path-boundary rules. This is a guardrail, not a sandbox: harmful commands outside the blocklist can still run if the user approves them (C4, FR-PERM-01, NFR-SAFE-03).
4. **Sub-agent recursion guard** (Permission & Approval, before approval gate): if the call is `create_sub_agent` and the depth flag is set, return an error ToolResult immediately. No approval prompt is shown (FR-SUB-04).
5. **Approval gate** (Permission & Approval, after steps 2–4): only reached for tools in the `approval_required` list. Skip-approval mode bypasses this gate; steps 2–4 still run.

---

## 7. Requirements Coverage

| Group | Covered by |
|-------|-----------|
| FR-LOOP | Agent Loop |
| FR-TOOL | Tool Registry, Tools (5 impls), Permission & Approval, Sub-agent Runner (`create_sub_agent`) |
| FR-EVENT | Event Emitter, Permission & Approval (approval-callable slot) |
| FR-SUB | Sub-agent Runner, Agent Loop (fan-out wait), Context Manager (token aggregation) |
| FR-CTX | Context Manager, Provider Wrapper (summarization call) |
| FR-PERM | Permission & Approval, Config Loader (policy loading), Tool Registry (category per entry) |
| FR-CLI | CLI Entry Point, Display Listener |
| FR-CFG | Config Loader, Session (in-session setting validation) |
| FR-SESS | Session, Agent Loop (per-prompt boundaries & history repair), Display Listener (session summary) |
| FR-LOG | Logger Listener, Event Emitter (all events pass through it) |
| NFR-REL | Provider Wrapper (retries/backoff), Agent Loop (exception catch per tool), Event Emitter (listener exception catch) |
| NFR-SAFE | Permission & Approval (path boundary + never-allowed), Config Loader (API key isolation) |
| NFR-PERF | Event Emitter (synchronous, no queuing overhead), Config Loader (all validation at startup) |
| NFR-USE | Display Listener |
| NFR-MAINT | Tool Registry (one entry per tool), Provider Wrapper (isolated behind interface) |
| NFR-TEST | All components accept injected dependencies: Provider Wrapper is injectable; approval-callable slot accepts a mock; Session accepts scripted input lines and an injectable clock |

---

## 8. Decisions

| Decision | Chosen | Instead of | Why | Cost |
|----------|--------|-----------|-----|------|
| Tool dispatch within one response | Sequential for all tools; `create_sub_agent` calls are fanned out concurrently and waited before the next turn | Fully sequential including sub-agents | Sequential prevents approval-prompt races; fan-out for sub-agents is required by FR-SUB-03 | Sub-agent fan-out adds thread management; regular tools remain simple |
| SIGINT while sub-agents run | Cancel in-flight sub-agent threads; don't wait for natural completion | Wait for each sub-agent to finish naturally | Sub-agents can run for many turns; Ctrl+C must feel responsive (FR-LOOP-09) | In-flight sub-agent work is discarded |
| Retry and backoff | Inside Provider Wrapper | In the Agent Loop | Keeps loop clean; isolates provider details; makes mock provider trivial (NFR-MAINT-02) | None significant |
| Approval gate wiring | Separate callable slot on Permission & Approval; not part of Event Emitter | Blocking event type on the emitter | FR-EVENT-05 says observers cannot veto; keeping gate separate enforces this structurally | Display Listener must register with both the emitter (observer) and the gate (approval callable) |
| Tool Registry shape | One entry per tool: function + approval category + path-argument names + JSON schema | Separate lists for functions, categories, and schemas | Satisfies NFR-MAINT-01; single source of truth per tool | Requires a small registry data structure |
| Summarization cut point | Walk History backwards from the end, counting `summarization_keep_turns` complete turns | Forward scan or message-count heuristic | Guarantees newest turns are always preserved; natural alignment with turn boundaries (FR-CTX-07) | O(n) history scan on each summarization trigger |
| Check order | Never-allowed → approval gate → execute | Checks embedded in each tool function | Required by FR-PERM-05 (never-allowed must not reach approval prompt); single auditable path | Permission logic lives outside the tool; path-argument names must be declared in the registry |
| Event delivery | Synchronous, in-process, sequential listener calls | Async queue or thread pool | Approval listener is inherently synchronous (FR-EVENT-03); simpler; meets NFR-PERF-02 | Slow listeners add latency to the loop; documented risk |
| Post-summarization above warn but below stop | Proceed without re-summarizing | Re-trigger summarization in a loop | Prevents infinite summarization loop; summarization already ran once this cycle | Context may remain above warn threshold for one more turn |
| Interactive multi-prompt loop | Dedicated `Session` wrapping per-prompt `run_loop()` on shared `History` & `ContextManager` | Making `run_loop()` own stdin directly | Preserves `run_loop()` purity (no direct I/O) and keeps per-prompt isolation & sub-agent reuse clean | One thin orchestration layer (`session.py`) |
| Synthetic `tool_result` repair on early stop / interrupt | Fill unexecuted `tool_use` blocks with error `tool_result` (`"interrupted"` / `"stopped: turn limit reached"`) | Stripping the assistant `tool_use` message from History | Keeps already-completed tools in the same response and satisfies Anthropic's 1:1 `tool_use`/`tool_result` rule for the next prompt | Minor loop cleanup logic |
| Live terminal status | `rich` on TTY with automatic plain-line fallback when non-TTY | Raw ANSI escape codes everywhere | Avoids brittle cursor/escape bugs across terminals and keeps redirected/test output clean | Adds `rich` dependency |
| Anthropic extended thinking | Disabled (not requested from API; `ThinkingBlock`s not rendered) | Enabling extended thinking | Keeps token usage predictable and out-of-scope per owner decision | No thinking-budget tuning |
| Idle Ctrl+C double-press timer | Fixed 3.0 s window using injectable clock | Hardcoded `time.monotonic` or configurable setting | Deterministic offline tests with zero extra config surface | None |

---

## 9. Open Decisions

No open decisions remain.


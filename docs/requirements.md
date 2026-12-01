# DevAgent — Requirements

**Version:** 1.0  
**Status:** Draft  
**Source:** `docs/PLAN.md` + owner Q&A session (2026-11-30)

---

## Table of Contents

1. [Purpose and Scope](#1-purpose-and-scope)
2. [Definitions](#2-definitions)
3. [Functional Requirements](#3-functional-requirements)
   - 3.1 [Agent Loop](#31-agent-loop-fr-loop)
   - 3.2 [Tools](#32-tools-fr-tool)
   - 3.3 [Events and Listeners](#33-events-and-listeners-fr-event)
   - 3.4 [Sub-agents](#34-sub-agents-fr-sub)
   - 3.5 [Context and Memory](#35-context-and-memory-fr-ctx)
   - 3.6 [Permissions and Approvals](#36-permissions-and-approvals-fr-perm)
   - 3.7 [CLI and Interaction](#37-cli-and-interaction-fr-cli)
   - 3.8 [Configuration](#38-configuration-fr-cfg)
   - 3.9 [Logging and Observability](#39-logging-and-observability-fr-log)
   - 3.10 [Interactive Session and Slash Commands](#310-interactive-session-and-slash-commands-fr-sess)
4. [Non-Functional Requirements](#4-non-functional-requirements)
   - 4.1 [Reliability](#41-reliability-nfr-rel)
   - 4.2 [Safety](#42-safety-nfr-safe)
   - 4.3 [Performance](#43-performance-nfr-perf)
   - 4.4 [Usability](#44-usability-nfr-use)
   - 4.5 [Maintainability](#45-maintainability-nfr-maint)
   - 4.6 [Testability](#46-testability-nfr-test)
5. [Edge Cases and Failure Behavior](#5-edge-cases-and-failure-behavior)
6. [Constraints and Assumptions](#6-constraints-and-assumptions)
7. [Out of Scope](#7-out-of-scope)
8. [Open Questions](#8-open-questions)

---

## 1. Purpose and Scope

### 1.1 Purpose

DevAgent is a terminal-based coding agent. Running `devagent` opens an interactive session (or runs an initial task first when given on the command line) where the user can send multiple prompts in sequence. For each prompt, the agent autonomously reads files, edits code, and runs shell commands until that prompt completes, while keeping conversation history and context across prompts until the user exits. It is designed to be minimal, buildable from scratch, and safe to run in a local development environment.

### 1.2 In Scope

- An interactive terminal session sharing history, context tracking, and token totals across prompts
- An agent loop that sends the session message history to a configured LLM and executes tool calls returned by the model
- In-session slash commands for session control, context management, and runtime setting overrides
- A live single-line terminal status display (`rich` on TTY with plain-line fallback) plus permanent one-line action summaries
- A fixed set of filesystem and shell tools
- An event-emitter system that decouples the loop from display, logging, and user approval
- A sub-agent mechanism for parallel, read-only research work
- Context-window percentage tracking, automated summarization, and overflow protection
- A permission and approval system with a configurable policy
- A CLI entry point with configuration via file and flags
- Cumulative token-usage tracking (not dollar cost)

### 1.3 What This System Is Not

DevAgent is not a GUI or IDE plugin. It has no separate non-interactive one-shot mode, does not use the Anthropic API's extended-thinking feature, and does not maintain state between separate process invocations (no save/resume). It does not provide a web interface, streaming token UI, or remote execution, and does not browse the internet or call external APIs other than the configured LLM provider.

---

## 2. Definitions

| Term | Definition |
|------|------------|
| **Session** | A running `devagent` process that keeps shared message history, `ContextManager`, cumulative token totals, prompt counter, and active configuration across multiple user prompts until exit. |
| **Prompt** | One user task submission inside a session, running up to `max_turns` model calls with its own reset turn counter and interrupt flag. |
| **Slash command** | An input line starting with `/` typed at the session prompt, handled locally without calling the model. |
| **Agent loop** | The per-prompt control loop that sends the session's message history to the model, executes tool calls, and repeats until the model stops calling tools, `max_turns` is reached, context is full, or the prompt is interrupted. |
| **Turn** | One cycle inside a prompt of: send history to model → receive response → execute any tool calls → append results to history. |
| **History** | The ordered list of messages (user, assistant, tool result) owned by the session and sent in full to the model on every API call (until compacted or cleared). |
| **Tool** | A named function the model can invoke by returning a structured tool-use block in its response. |
| **Event** | A named notification the agent loop emits to announce something that is about to happen or has happened. |
| **Listener** | A function registered to handle one or more event types. Listeners run outside the loop. |
| **Approval listener** | The one listener that can block a tool from executing by returning a denial. |
| **Sub-agent** | A second instance of the agent loop, started via the `create_sub_agent` tool call, with its own empty history, restricted to read-only tools. |
| **Context window** | The maximum number of tokens a model can receive in a single API call, as declared as set by the context_window configuration value. |
| **Usable window** | `context_window − max_output_tokens_reserved`. This is the denominator used in context percentage calculations. |
| **Context percentage** | `(input_tokens + output_tokens of the most recent response) ÷ usable_window × 100`. Computed after each turn. |
| **Summarization call** | A one-off, out-of-loop API call to the same model that compresses the older portion of history into a single summary message. |
| **Working directory** | The directory the agent was started in. This is the root of the allowed filesystem boundary. |
| **Skip-approval mode** | A mode in which all actions in the requires-approval category are auto-approved without user prompting. Never-allowed rules still apply. |
| **Turn limit** | The configured maximum number of model calls (`max_turns`) allowed within a single prompt before stopping that prompt and returning to input. |
| **Never-allowed action** | An action that is blocked unconditionally, regardless of configuration or skip-approval mode. |
| **Cumulative token totals** | The running sum of all input tokens and all output tokens across every API call in the current session, including calls made by sub-agents (preserved across `/clear`). |

---

## 3. Functional Requirements

### 3.1 Agent Loop (FR-LOOP)

**FR-LOOP-01** The agent loop MUST accept a prompt string and shared session history/context, append the prompt as a user message, and begin executing immediately without further user prompting.  
*Acceptance:* Given a prompt string, the loop emits `loop.started`, resets per-prompt turn count and interrupt flag, and makes its first API call within 3 seconds of start (excluding network latency).

**FR-LOOP-02** The agent loop MUST maintain the session's shared message history and send it in full to the model on every turn across prompts until compacted or cleared.  
*Acceptance:* Inspecting the API request on turn 1 of a second prompt shows the history from the first prompt followed by the new prompt's user message, in order.

**FR-LOOP-03** The agent loop MUST stop the current prompt and return control to the session input prompt when the model returns a response that contains no tool calls.  
*Acceptance:* Given a model response with no tool-use blocks, the loop emits `loop.finished` and returns cleanly to the session without exiting the process.

**FR-LOOP-04** The agent loop MUST stop the current prompt when the number of model calls completed in that prompt reaches the configured `max_turns` (`turn >= max_turns`). If that turn returned tool requests, the loop MUST NOT execute those tools and MUST append synthetic error `tool_result` entries (`"stopped: turn limit reached"`) for every unexecuted `tool_use` block so history remains valid for the next prompt.  
*Acceptance:* When a prompt reaches `max_turns` on a response containing tool requests, those tools do not execute, `loop.turn_limit_reached` is emitted, the user sees one plain sentence explaining work stopped at the turn limit, the session stays open, and a subsequent user prompt is accepted cleanly without orphaned `tool_use` errors.

**FR-LOOP-05** When a tool call fails (the tool function raises an error or returns an error value), the agent loop MUST add the error as a tool result to the history and continue the loop. The loop MUST NOT crash or exit on a tool failure.  
*Acceptance:* Given a mock tool that always raises an exception, the loop continues to the next turn and the exception text appears as the tool result in the history.

**FR-LOOP-06** When the model returns multiple tool calls in a single response, the agent loop MUST execute all of them (subject to individual approval) before making the next API call, and MUST append all results to the history before that call.  
*Acceptance:* Given a model response with two tool-use blocks, both tools are executed, both results appear in the history, and only then does the next API call occur.

**FR-LOOP-07** The agent loop MUST NOT perform any terminal output, file I/O for display purposes, or user prompting directly. All such behavior MUST occur exclusively in registered listeners.  
*Acceptance:* A code audit of the agent loop finds no calls to print, log, or input functions; all external effects are routed through event emission.

**FR-LOOP-08** The agent loop MUST emit events at the following points, at minimum: before each API call, after each API call (including any model interim text alongside tool calls), before each tool is executed, after each tool completes or errors, when the prompt finishes normally, when the turn limit is reached, when a context threshold is crossed, when summarization begins, when summarization completes, and when the prompt is interrupted.  
*Acceptance:* A test listener registered for all event types receives every expected event during a prompt run.

**FR-LOOP-09** *Superseded by `FR-SESS-05`, `FR-SESS-06`, and `FR-SESS-07`.* Single Ctrl+C no longer exits the process with code 130; it cancels the current prompt (including running sub-agents), repairs unexecuted tool requests in history, and returns to the session input prompt (exit 130 applies only on a second Ctrl+C while cancellation is still in progress).

---

### 3.2 Tools (FR-TOOL)

**FR-TOOL-01** The agent MUST provide exactly the following six tools to the model: `read_file`, `write_file`, `list_directory`, `search_files`, `run_shell_command`, `create_sub_agent`. No other tools may be present in the tool definitions sent to the model.  
*Acceptance:* The tool-definitions array in every main-agent API request contains exactly these six names.

**FR-TOOL-02** `read_file` MUST accept a single file path argument and return the full text content of the file as a string.  
*Acceptance:* Given a path to a text file inside the working directory, the tool returns its contents exactly. It does not require approval.

**FR-TOOL-03** `write_file` MUST accept a file path and a content string. If the file does not exist, it MUST be created (including any intermediate directories). If the file exists, it MUST be fully overwritten with the new content. This tool MUST require approval before any write occurs.  
*Acceptance:* (a) Calling `write_file` on a new path creates the file with the given content. (b) Calling it on an existing path replaces the contents. (c) The `tool.approval_requested` event is emitted before any filesystem change.

**FR-TOOL-04** `list_directory` MUST accept a directory path and return a structured list of immediate children (files and subdirectories), each labeled with its type. This tool MUST NOT require approval.  
*Acceptance:* Given a valid directory path, the tool returns a list of entries with `name` and `type` fields. No approval event is emitted.

**FR-TOOL-05** `search_files` MUST accept a pattern (glob or regex) and an optional directory scope, and return a list of matching file paths with the matching line content and line number for each match. This tool MUST NOT require approval. Its output is subject to the general `tool_output_cap_chars` limit (FR-CTX-04) like every other tool; there is no separate match-count limit.  
*Acceptance:* Given a regex and a directory scope, the tool returns all matching files with line numbers. No approval event is emitted. If the total output exceeds `tool_output_cap_chars`, it is truncated per FR-CTX-04.

**FR-TOOL-06** `run_shell_command` MUST accept a command string, execute it in a subprocess that inherits the working directory and all environment variables from the agent's start, and return a structured result containing `stdout`, `stderr`, and `exit_code`. This tool MUST require approval before executing.  
*Acceptance:* Running `echo hello` returns `{stdout: "hello\n", stderr: "", exit_code: 0}`.

**FR-TOOL-07** `run_shell_command` MUST enforce the configured `shell_timeout_seconds` (default: 60). If the command does not complete within that time, the subprocess MUST be killed and the tool MUST return an error result that explicitly states the command timed out.  
*Acceptance:* A command that sleeps for 120 seconds is killed after `shell_timeout_seconds` and returns a timeout error.

**FR-TOOL-08** `run_shell_command` MUST cap its combined stdout + stderr output at the configured `shell_output_cap_bytes` (default: 51,200 bytes / 50 KB). Output beyond the cap MUST be truncated, and a suffix MUST be appended stating how many bytes were omitted.  
*Acceptance:* A command producing 100 KB of output returns exactly `shell_output_cap_bytes` bytes of output followed by a truncation notice.

**FR-TOOL-09** Any tool that accepts a file or directory path MUST resolve the path to its absolute real path before use and MUST reject any path that resolves outside the working directory. The rejection MUST return an error result without emitting an approval event.  
*Acceptance:* `read_file("../../etc/passwd")` returns a boundary-violation error. No approval prompt is shown. No file is read.

**FR-TOOL-10** `create_sub_agent` MUST accept a task description string, start a sub-agent instance, and return the sub-agent's final answer as a string when the sub-agent completes. This tool is detailed further in section 3.4.  
*Acceptance:* Given a task string, the tool blocks until the sub-agent finishes and returns its final message as the tool result.

---

### 3.3 Events and Listeners (FR-EVENT)

**FR-EVENT-01** The agent MUST implement an event emitter that allows zero or more listeners to be registered for any named event type. All listeners registered for an event MUST be called when that event is emitted.  
*Acceptance:* Registering two listeners for the same event type results in both being called in registration order when that event fires.

**FR-EVENT-02** The event emitter MUST support at minimum the following named events, each with the documented payload:

| Event Name | Payload |
|------------|---------|
| `loop.started` | task description |
| `loop.turn_started` | turn number (int) |
| `loop.api_request` | message count (int), estimated token count (int) |
| `loop.api_response` | input_tokens (int), output_tokens (int), context_pct (float), session_input_tokens (int), session_output_tokens (int) |
| `loop.assistant_text` | text (str) — model text emitted alongside tool calls between final answers |
| `tool.approval_requested` | tool name (str), arguments (dict) |
| `tool.approved` | tool name (str), arguments (dict) |
| `tool.denied` | tool name (str), arguments (dict), reason (str) |
| `tool.started` | tool name (str), arguments (dict) |
| `tool.finished` | tool name (str), result summary (str) |
| `tool.error` | tool name (str), error message (str) |
| `context.warn` | current context_pct (float), threshold (float) |
| `context.summarizing` | — |
| `context.summarized` | messages_removed (int), summary_length_tokens (int), pct_before (float), pct_after (float) |
| `context.limit_reached` | current context_pct (float) |
| `loop.turn_limit_reached` | turn count (int) |
| `loop.interrupted` | turn count (int) |
| `loop.finished` | turn count (int), final_message (str) |
| `subagent.started` | agent_id (str), task description (str) |
| `subagent.finished` | agent_id (str), task description (str), result (str) |
| `subagent.failed` | agent_id (str), task description (str), error (str) |
| `session.started` | initial_task (str \| null) |
| `session.finished` | prompts_completed (int), session_input_tokens (int), session_output_tokens (int), context_pct (float) |

*Acceptance:* A test listener registered for each event type receives a call with the documented fields during a complete run.

**FR-EVENT-03** The approval listener MUST be called synchronously before any tool that requires approval is executed. The tool MUST NOT execute if the approval listener returns a denial.  
*Acceptance:* When the approval listener returns "denied," the tool function is never called, and `tool.denied` is emitted with the reason.

**FR-EVENT-04** There MUST be exactly one approval listener active at a time. If no approval listener is registered when a requires-approval tool is about to run, the agent MUST treat the action as denied: emit `tool.denied`, add an error result to history, and continue the loop.  
*Acceptance:* Running without an approval listener and triggering a `write_file` call results in `tool.denied` being emitted and no file being written.

**FR-EVENT-05** Observer listeners (all listeners except the approval listener) MUST NOT be able to stop or alter the agent loop's control flow. If a listener throws an exception, the exception MUST be caught, logged to stderr, and the loop MUST continue.  
*Acceptance:* Registering a listener that always throws an exception does not crash the agent loop.

---

### 3.4 Sub-agents (FR-SUB)

**FR-SUB-01** A sub-agent MUST be a full instance of the agent loop, started inside a `create_sub_agent` tool call, with its own empty message history. The parent's history MUST NOT appear in the sub-agent's history.  
*Acceptance:* Inspecting the sub-agent's first API call shows only its own task description in the message history.

**FR-SUB-02** Sub-agents MUST be restricted to exactly the following read-only tools: `read_file`, `list_directory`, `search_files`. Sub-agents MUST NOT have access to `write_file`, `run_shell_command`, or `create_sub_agent`.  
*Acceptance:* The tool-definitions array in a sub-agent's API calls contains only the three listed tools. Attempting to invoke any other tool name from within a sub-agent returns an error result.

**FR-SUB-03** The parent agent MUST be able to run up to `max_subagent_concurrency` (default: 5) sub-agents in parallel. A request to start a sub-agent when all slots are occupied MUST be queued and started as soon as a slot becomes free.  
*Acceptance:* Starting 7 sub-agents when the limit is 5 results in exactly 5 running concurrently and 2 queued; all 7 eventually complete.

**FR-SUB-04** Sub-agents MUST NOT spawn their own sub-agents. The recursion depth is limited to one level (parent → child only).  
*Acceptance:* Attempting to call `create_sub_agent` from within a sub-agent returns an error result without starting a new agent instance.

**FR-SUB-05** When a sub-agent completes, only its final assistant message MUST be returned to the parent as the tool result of `create_sub_agent`. No intermediate turns, tool calls, or tool results from the sub-agent are included in the parent's history.  
*Acceptance:* The parent's history after a sub-agent call contains exactly one tool result for `create_sub_agent`, containing only the sub-agent's final answer text.

**FR-SUB-06** When a sub-agent fails for any reason (hits its turn limit, encounters persistent API errors, or hits a context limit), the parent MUST receive a structured error result describing the failure reason and the number of turns completed. The parent's loop MUST continue; the model decides how to proceed.  
*Acceptance:* Forcing a sub-agent to exceed its turn limit results in `{"error": "sub-agent exceeded turn limit", "turns_completed": N}` as the tool result in the parent.

**FR-SUB-07** Sub-agents MUST respect the same working-directory boundary as the parent agent.  
*Acceptance:* A sub-agent attempting to read a file outside the working directory receives a boundary-violation error.

**FR-SUB-08** Sub-agents MUST use the same configured model, context window, and threshold settings as the parent. They MUST NOT be independently configurable per invocation.  
*Acceptance:* The model name and context thresholds in sub-agent API calls match those in the parent's configuration.

**FR-SUB-09** The session's cumulative token totals MUST include all input and output tokens from all sub-agent API calls, in addition to the parent's calls.  
*Acceptance:* After a run that includes two sub-agents, the displayed cumulative totals equal the sum of the parent agent's tokens and both sub-agents' tokens.

---

### 3.5 Context and Memory (FR-CTX)

**FR-CTX-01** After each model response, the agent MUST compute the context percentage as: `(input_tokens + output_tokens) ÷ usable_window × 100`, where `usable_window = context_window − max_output_tokens_reserved`, and both token values come from the usage fields of that response.  
*Acceptance:* Given `input_tokens=80,000`, `output_tokens=2,000`, and `usable_window=100,000`, the computed percentage is 82.0%.

**FR-CTX-02** If the API response reports cached tokens separately (e.g. `cache_read_input_tokens`), those MUST be added to the `input_tokens` value used in the context percentage calculation.  
*Acceptance:* Given `input_tokens=70,000` and `cache_read_input_tokens=5,000`, the input value used in the percentage calculation is 75,000.

**FR-CTX-03** Between API calls, the agent MUST compute an estimated context size for pre-call safety checks using: `last_input_tokens + last_output_tokens + (new_tool_result_chars ÷ 4)`. If this estimate exceeds `context_warn_pct`, the agent MUST trigger summarization before making the next API call.  
*Acceptance:* Given a tool result large enough to push the estimate above the warn threshold, summarization is triggered before the next API call.

**FR-CTX-04** Any single tool output that exceeds the configured `tool_output_cap_chars` (default: 20,000 characters) in length MUST be truncated to that limit before being added to the history. A suffix MUST be appended stating how many characters were omitted. This cap applies to every tool, including `search_files`.  
*Acceptance:* A tool returning 60,000 characters of output is stored in history as 20,000 characters plus a suffix like `[... 40,000 characters truncated]`.

**FR-CTX-05** When the context percentage meets or exceeds `context_warn_pct` (default: 75%), the agent MUST run a summarization before proceeding to the next turn. The agent MUST also emit `context.warn` to inform the user via the display listener.  
*Acceptance:* When context_pct reaches 75%, `context.warn` is emitted and a summarization call is made before the next API call.

**FR-CTX-06** Summarization MUST be a single out-of-loop API call to the same configured model, with no tools available. The system prompt for the summarization call MUST instruct the model to preserve: the current task description, important file paths that have been mentioned, decisions that have been made, and unresolved errors.  
*Acceptance:* The summarization API call has an empty tool list and a system prompt containing the four preservation topics listed above.

**FR-CTX-07** After a successful summarization, the agent MUST replace the older portion of the history with a single summary message and retain the most recent `summarization_keep_turns` turns (default: 4) unchanged, where one turn is defined as one model response together with all tool calls and tool results belonging to that response. The cut MUST NOT occur between a tool-use block and its corresponding tool result; both always stay on the same side of the cut. After summarization, the history SHOULD fit below `context_warn_pct`; if it does not, the loop proceeds without re-summarizing as long as `context_pct` is below `context_stop_pct` (and emits a visible warning event).  
*Acceptance:* (a) After summarization, the history contains one summary message followed by exactly `summarization_keep_turns` complete turns. (b) No tool-use block appears in the retained turns without its matching tool result, and no tool result appears without its matching tool-use block. (c) The loop proceeds to the next turn, and `context_pct` is below `context_stop_pct`.

**FR-CTX-08** If `context_pct` reaches or exceeds `context_stop_pct` (default: 95%) even after a summarization attempt (or on a `"prompt too long"` HTTP 400 response), the agent MUST emit `context.limit_reached`, stop the current prompt cleanly with a plain message suggesting `/compact` or `/clear`, keep history intact (with valid `tool_result`s if any), and keep the session open.  
*Acceptance:* Forcing context at or above 95% stops only the active prompt, displays a plain suggestion to use `/compact` or `/clear`, keeps the session ready for the next input, and does not exit the process.

---

### 3.6 Permissions and Approvals (FR-PERM)

**FR-PERM-01** The agent MUST classify every tool call into exactly one of three categories before executing it: **auto-approved**, **requires-approval**, or **never-allowed**. The default classifications are:
- **Auto-approved:** `read_file`, `list_directory`, `search_files`, `create_sub_agent`
- **Requires-approval:** `write_file`, `run_shell_command`
- **Never-allowed:** any tool whose resolved path is outside the working directory; any `run_shell_command` whose command string begins with `sudo`; any `run_shell_command` whose command string starts with a prefix listed in `shell_blocklist`. Entries in `shell_blocklist` can only add restrictions; they cannot relax the built-in `sudo` or path-boundary rules. This is a guardrail, not a sandbox: harmful commands outside the blocklist can still run if the user approves them (C4).

*Acceptance:* Each tool is dispatched to the correct path without ambiguity. A blocklisted command returns an error without an approval prompt.

**FR-PERM-02** The requires-approval list and the auto-approved list MUST be overridable via the config file. The never-allowed rules (working-directory boundary, `sudo` prefix, `shell_blocklist`) MUST NOT be overridable by any configuration or flag.  
*Acceptance:* Setting `approval_required: []` in the config file causes `write_file` to run without a prompt. No config entry can allow a path outside the working directory.

**FR-PERM-03** When skip-approval mode is active (via `skip_approval: true` in the config file or the `--yes` CLI flag), the agent MUST auto-approve all tools in the requires-approval category without user prompting. Never-allowed rules still apply.  
*Acceptance:* Running with `--yes` causes `write_file` to execute without a prompt. A `sudo` command still returns a never-allowed error.

**FR-PERM-04** When a user denies an approval request, the agent MUST add `{"error": "user denied this action", "tool": "<name>", "args": {...}}` as the tool result to history and continue the loop. The model decides how to proceed.  
*Acceptance:* Denying a `write_file` approval results in the denial message appearing in history and the loop continuing to the next turn.

**FR-PERM-05** A never-allowed action MUST return an error result to the model immediately without emitting `tool.approval_requested`. The error result MUST state the specific reason (e.g., "path is outside the working directory", "sudo commands are not permitted").  
*Acceptance:* Calling `run_shell_command("sudo rm -rf .")` returns an error result with a clear reason. No approval prompt is shown.

---

### 3.7 CLI and Interaction (FR-CLI)

**FR-CLI-01** The agent MUST be invocable from the command line either with no task argument (`devagent`) to start an interactive session directly at an input prompt, or with an initial task (`devagent "<task>"`) to run `<task>` as the first prompt and then remain in the interactive session. There is no separate non-interactive mode.  
*Acceptance:* Running `devagent` opens the session input prompt without making an API call; running `devagent "list all Python files"` runs that task as prompt 1 and then returns to the session input prompt.

**FR-CLI-02** The terminal display listener MUST NOT show turn numbers to the user and MUST render:
- A live single-line status indicator showing the current activity (`Thinking...`, reading a file, writing a file, listing a directory, searching files, running a command, `Running N sub-agents...`, or compacting history), using `rich` when stdout is a TTY and falling back to plain lines otherwise.
- One short permanent line for each completed action; parallel sub-agent lines MUST be labeled with their `agent_id`.
- Any short interim text emitted by the model between tool calls.
- Errors as one line each, and approval prompts cleanly with the live status paused while waiting for input.
- The final answer, followed by one quiet footer line displaying the current context percentage and cumulative session input/output tokens.  
*Acceptance:* Observing live output during a multi-tool prompt shows zero turn-number headers, updates live status for each phase, pauses status for approval, prints one-line finished actions (labeled with `agent_id` for sub-agents), prints interim text, prints the final answer, and ends with one footer line containing context % and session tokens.

**FR-CLI-03** The approval prompt MUST pause any active live status display, show the tool name and its full arguments (plus the first 20 lines of new file content for `write_file`), and wait for `y` (approve) or `n` (deny). Pressing Ctrl+C at the approval prompt MUST both deny the tool call and cancel the active prompt.  
*Acceptance:* Triggering `write_file` pauses the live status, shows path, lines 1–20, and `[y/N]`; sending Ctrl+C denies the write without touching disk, records an interrupted tool result, and returns to the session input prompt.

**FR-CLI-04** The agent MUST accept the following CLI flags at startup to set initial session values:
- `--model <name>` — override the configured model for this session
- `--max-turns <n>` — override the per-prompt turn limit for this session
- `--yes` — activate skip-approval mode for this session
- `--config <path>` — use the config file at the given path instead of the default locations
Every flag except `--config` has an in-session slash-command equivalent (`FR-SESS-03`).  
*Acceptance:* Each flag overrides its corresponding config-file or default value for the session unless subsequently changed by an in-session slash command.

**FR-CLI-05** *Superseded by `FR-CLI-02` (quiet per-prompt footer) and `FR-SESS-09` (end-of-session summary).* Per-run turn counts and per-invocation exit summaries were replaced by a minimal footer per prompt and a 3-field session summary (`prompts`, total tokens, final `context_pct`) on quit.

**FR-CLI-06** The agent MUST exit with the following codes:
- `0` — normal session quit (`/exit`, Ctrl+D at empty prompt, or two Ctrl+C presses within 3 s at idle prompt)
- `1` — startup/config validation error or unrecoverable error such as HTTP 401 invalid API key
- `130` — second Ctrl+C force-quit while cancellation of a running prompt is still in progress  
*Acceptance:* Checking `$?` after normal quit yields `0`, after startup error or 401 yields `1`, and after a double Ctrl+C during active cancellation yields `130`.

---

### 3.8 Configuration (FR-CFG)

**FR-CFG-01** The agent MUST look for a config file in this order: (1) the path given by `--config`, (2) `devagent.toml` in the working directory, (3) `~/.config/devagent/config.toml`. If none of these exists, all built-in defaults apply and the agent starts without error.  
*Acceptance:* Running with no config file and no flags starts successfully. Passing a nonexistent `--config` path produces a startup error.

**FR-CFG-02** The following settings MUST be configurable in the config file, with the documented defaults:

| Setting | Default | CLI override |
|---------|---------|--------------|
| `model` | `claude-sonnet-4-5` | `--model` |
| `max_turns` | `50` | `--max-turns` |
| `context_window` | `200000` | — |
| `max_output_tokens_reserved` | `8192` | — |
| `context_warn_pct` | `75` | — |
| `context_stop_pct` | `95` | — |
| `tool_output_cap_chars` | `20000` | — |
| `shell_output_cap_bytes` | `51200` | — |
| `shell_timeout_seconds` | `60` | — |
| `summarization_keep_turns` | `4` | — |
| `max_subagent_concurrency` | `5` | — |
| `skip_approval` | `false` | `--yes` |
| `approval_required` | `["write_file", "run_shell_command"]` | — |
| `log_file` | `"devagent.log"` | — |
| `shell_blocklist` | `[]` | — |

*Acceptance:* Modifying any setting in the config file changes the agent's behavior for that setting in the next run. Setting `shell_blocklist: ["git push"]` causes any `run_shell_command` whose string starts with `git push` to be blocked unconditionally.

**FR-CFG-03** The API key MUST be read exclusively from the environment variable `ANTHROPIC_API_KEY`. It MUST NOT be read from or written to the config file. If the variable is not set at startup, the agent MUST print a clear error naming the missing variable and exit with code 1 before making any API call.  
*Acceptance:* Running without `ANTHROPIC_API_KEY` set prints an error that names `ANTHROPIC_API_KEY` and exits with code 1.

**FR-CFG-04** An invalid config value (wrong type, out-of-range number) MUST produce a clear startup error that names the invalid field and its location in the config file. The agent MUST NOT start with invalid configuration.  
*Acceptance:* Setting `max_turns: "banana"` produces a startup error naming `max_turns`. Setting `context_warn_pct: 97` with `context_stop_pct: 95` (warn ≥ stop) produces a startup validation error.

**FR-CFG-05** Configuration priority MUST be: in-session slash override (session lifetime, effective from next prompt) > CLI flag > config file > built-in default. In-session overrides MUST pass the same validation rules as startup configuration (`FR-CFG-04`) and MUST NOT modify any file on disk.  
*Acceptance:* Setting `max_turns: 30` in config, `--max-turns 10` on CLI, and `/max-turns 5` in-session causes prompt 1 to use `10` (until changed) and the next prompt to use `5`, while `/max-turns 0` prints a validation error and leaves `max_turns` unchanged.

**FR-CFG-06** `context_window` and `max_output_tokens_reserved` are plain numeric configuration values with built-in defaults. The agent does NOT maintain an internal model-name-to-context-size table. When the user switches to a model with a different context window or output limit, they MUST update these values in the config file. The agent starts successfully with any model name, provided all other settings are valid.  
*Acceptance:* Running with no `context_window` or `max_output_tokens_reserved` in the config uses the defaults (200,000 and 8,192 respectively). The agent does not reject an unrecognized model name on its own.

---

### 3.9 Logging and Observability (FR-LOG)

**FR-LOG-01** The agent MUST write a structured log of every emitted event to a log file. The default log file location is `devagent.log` in the working directory.  
*Acceptance:* After a run, `devagent.log` exists and contains one JSON-structured line per event emitted during the run.

**FR-LOG-02** Each log entry MUST contain at minimum: an ISO 8601 timestamp, the event type name, the turn number (where applicable; null otherwise), and the full event payload.  
*Acceptance:* Every line of the log file parses as valid JSON with `timestamp`, `event`, `turn`, and `payload` fields.

**FR-LOG-03** Log entries for tool events MUST include the full tool arguments and the full tool result (truncated only at the configured cap, not further). These are not summarized in the log even if the display listener shows a summary.  
*Acceptance:* The log entry for a `tool.finished` event on `run_shell_command` contains the full command string and the full (possibly cap-truncated) stdout and stderr.

**FR-LOG-04** The logger MUST be an observer-only listener. Log failures (disk full, permission denied) MUST be caught, printed as a warning to stderr, and MUST NOT crash the agent loop.  
*Acceptance:* Running the agent with a read-only log path results in a one-time warning on stderr and the agent continuing normally.

**FR-LOG-05** The terminal display MUST show context percentage and cumulative session input and output tokens in a quiet footer line after each prompt's final answer and in the end-of-session quit summary, labeled clearly and separately. Per-turn token details and turn numbers belong in `devagent.log` only (`FR-LOG-02`).  
*Acceptance:* After a prompt completes, the quiet terminal footer shows context %, cumulative input tokens, and cumulative output tokens without turn numbers, while `devagent.log` records `turn` and per-call token payloads.

---

### 3.10 Interactive Session and Slash Commands (FR-SESS)

**FR-SESS-01** The session MUST own shared message history, `ContextManager` (including `UsageTotals`), prompt counter, and active session configuration across all prompts in the process. Before each prompt starts, per-prompt state (turn counter and prompt interrupt flag) MUST reset to zero/false. Nothing is persisted to disk across invocations.  
*Acceptance:* Running two prompts in one session causes prompt 2 to see prompt 1's history and accumulate into the same `UsageTotals`, while prompt 2 starts at turn 1 and gets a fresh `max_turns` budget.

**FR-SESS-02** Input lines beginning with `/` MUST be handled locally as slash commands without calling the LLM or incrementing the prompt counter. Supported commands are `/help`, `/model`, `/max-turns`, `/yes`, `/settings`, `/context`, `/compact`, `/clear`, and `/exit`. Any unknown `/` command MUST display a short one-line error mentioning `/help`.  
*Acceptance:* Entering `/unknown` prints an error pointing to `/help` and makes zero API calls; entering `/help` lists all supported slash commands.

**FR-SESS-03** In-session setting commands MUST manage session-scoped overrides effective from the next prompt:
- `/model` displays the active model; `/model <name>` updates the active model for the session (non-empty string validated per `FR-CFG-04`).
- `/max-turns` displays the active `max_turns`; `/max-turns <n>` updates it after validating `n >= 1` integer (`FR-CFG-04`).
- `/yes` displays the current skip-approval state and changes nothing; `/yes on` enables `skip_approval = true` and prints a visible warning that interactive approvals are disabled while never-allowed rules and the working-directory boundary still apply; `/yes off` restores `skip_approval = false`.
- `/settings` displays all effective session settings (excluding `ANTHROPIC_API_KEY`).  
*Acceptance:* Bare `/yes` leaves `skip_approval` unchanged; `/yes on` prints the warning and skips subsequent `write_file` prompts while still blocking `sudo`; `/max-turns banana` prints a validation error and keeps the previous limit; `/settings` shows current effective values without revealing the API key.

**FR-SESS-04** In-session context and lifecycle commands MUST behave as follows:
- `/context` prints the current `context_pct` and cumulative session input and output tokens.
- `/compact` immediately runs history summarization (`FR-CTX-06`, `FR-CTX-07`) and reports before/after context percentage; if there are too few turns to summarize (`cut_idx == 0`), it MUST tell the user in one plain sentence and leave history unchanged.
- `/clear` empties the message history and resets `context_pct` to `0.0%`, while keeping cumulative session token totals, the prompt counter, and all session settings intact.
- `/exit` ends the session cleanly with exit code `0`.  
*Acceptance:* `/clear` empties history and sets `/context` fill to `0.0%` without zeroing cumulative tokens or prompts handled; `/compact` on a 1-turn history outputs one plain sentence and makes zero API calls.

**FR-SESS-05** After any early stop or interruption (`max_turns` limit or Ctrl+C cancellation), the session's shared history MUST remain valid for subsequent Anthropic API calls: every `tool_use` block in the last assistant message MUST have a matching `tool_result` block (using `"interrupted"` on Ctrl+C or `"stopped: turn limit reached"` on turn limit for any unexecuted call) before returning to the input prompt.  
*Acceptance:* Interrupting a multi-tool response after tool 1 (leaving tool 2 unexecuted) or hitting `max_turns` on a tool-calling response still leaves history with a 1:1 `tool_result` for every `tool_use_id`, and a follow-up prompt succeeds cleanly.

**FR-SESS-06** At an idle session input prompt, typing `/exit` or pressing Ctrl+D (`EOFError`) on an empty prompt MUST exit cleanly with code `0`. Pressing Ctrl+C once at an idle prompt MUST print `"Press Ctrl+C again to exit"`; pressing Ctrl+C a second time within a fixed 3-second window (measured via an injectable clock) MUST exit cleanly with code `0`. The first-press hint MUST reset after 3 seconds, when the user types any non-empty character/command, or when a prompt starts; a Ctrl+C that cancelled a running prompt MUST NOT count as the first idle press.  
*Acceptance:* Using an injectable clock: two Ctrl+C signals 1 s apart at idle exit `0`; two Ctrl+C signals 4 s apart show the hint again without exiting; typing input or cancelling an active prompt resets the timer so a subsequent single idle Ctrl+C only prints the hint.

**FR-SESS-07** Pressing Ctrl+C while a prompt is running MUST cancel the active prompt (waiting for any synchronous in-flight tool, signalling running sub-agents to cancel, repairing unexecuted `tool_use` blocks with `"interrupted"`, emitting `loop.interrupted`), preserve the session history, and return to the input prompt without exiting. Pressing Ctrl+C a second time while that cancellation is still in progress MUST force-quit immediately with exit code `130`.  
*Acceptance:* A single SIGINT during prompt execution returns control to the session prompt with history preserved; a second SIGINT while cancellation teardown is still active terminates immediately with exit code `130`.

**FR-SESS-08** Hitting per-prompt `max_turns`, `context_stop_pct`, or a persistent non-401 API error (such as an unknown `/model` name or exhausted retries) MUST stop only the current prompt with a plain explanation (suggesting `/compact` or `/clear` when context is full, or `NFR-USE-01` cause, next step, and setting involved on API error), keep history valid, and return to the session input prompt. An HTTP 401 authentication failure MUST exit immediately with code `1` because an invalid `ANTHROPIC_API_KEY` cannot be fixed inside the session.  
*Acceptance:* `max_turns`, `context_stop_pct`, and non-401 API errors (e.g. bad `/model`) keep the session open for a subsequent prompt or `/compact`; a 401 API error exits the process with code `1`.

**FR-SESS-09** On any normal session quit (`/exit`, Ctrl+D, or idle double Ctrl+C), the agent MUST print a concise end-of-session summary showing: total prompts handled, cumulative session input and output tokens, and the final context percentage.  
*Acceptance:* Quitting a 2-prompt session with `/exit` prints prompts handled (`2`), cumulative tokens, and final context percentage before exiting with code `0`.

---

## 4. Non-Functional Requirements

### 4.1 Reliability (NFR-REL)

**NFR-REL-01** The agent loop MUST NOT crash due to: a tool returning an unexpected value type, the model returning malformed or empty JSON, or a listener throwing an exception. All such failures MUST be caught, logged, and converted to error results or silently ignored as appropriate.  
*Acceptance:* Injecting a listener that throws and injecting a mock tool that raises an exception both result in the loop continuing rather than the process exiting with an unhandled exception.

**NFR-REL-02** Transient API failures (network timeout, 5xx error) MUST be retried with exponential backoff, up to 3 consecutive attempts for the same call. After 3 consecutive failures, the agent MUST stop with a clear error message describing the failure.  
*Acceptance:* Simulating 2 consecutive API failures followed by a success results in a successful turn. Simulating 3 consecutive failures results in the agent stopping with an error message.

**NFR-REL-03** A rate-limit response (HTTP 429) MUST be treated as a transient failure. If the response includes a `Retry-After` header, the agent MUST wait at least that many seconds before retrying. If no header is present, standard exponential backoff applies.  
*Acceptance:* Given a 429 response with `Retry-After: 10`, at least 10 seconds elapse before the next API call.

**NFR-REL-04** An authentication failure response (HTTP 401) MUST NOT be retried. The agent MUST stop immediately with an error that states the API key was rejected and exits with code 1.  
*Acceptance:* A 401 response results in a single attempt, an authentication error message, and exit with code 1.

---

### 4.2 Safety (NFR-SAFE)

**NFR-SAFE-01** The working-directory boundary MUST be enforced by resolving paths to their absolute real paths before comparison. Symlinks that point outside the working directory MUST be rejected.  
*Acceptance:* A symlink inside the working directory pointing to `/etc/passwd` is rejected by `read_file` without reading the target file.

**NFR-SAFE-02** The API key MUST NOT appear in any log entry, event payload, error message, or terminal output.  
*Acceptance:* After a run, grepping the log file and all recorded event payloads for the API key value returns no matches.

**NFR-SAFE-03** Never-allowed shell command patterns MUST be evaluated before the approval prompt is shown. A blocked command MUST never reach the user for approval.  
*Acceptance:* `run_shell_command("sudo reboot")` returns a never-allowed error. No approval prompt is displayed.

---

### 4.3 Performance (NFR-PERF)

**NFR-PERF-01** The agent MUST start (from CLI invocation to ready input prompt, or first API call when given an initial task) in under 3 seconds on a standard developer laptop running the supported OS, excluding network latency.  
*Acceptance:* Time from process start to ready input prompt (or first API call) is under 3 seconds in 10 consecutive runs on a machine with ≥4 CPU cores and ≥8 GB RAM.

**NFR-PERF-02** Event dispatch overhead (the time to call all registered listeners for one event, excluding listener execution time) MUST add less than 50 milliseconds per event.  
*Acceptance:* A run with 100 no-op listeners shows less than 5 seconds of additional total overhead across all events in the run.

---

### 4.4 Usability (NFR-USE)

**NFR-USE-01** Every error message shown to the user in the terminal MUST state: (1) the specific cause, (2) what the agent will do next (retry, stop, or skip), and (3) the name of the file, command, or setting involved where applicable. Vague messages such as "an error occurred" are not acceptable.  
*Acceptance:* All user-visible error strings, reviewed statically, contain a cause and a consequence. None read "an error occurred" or similar.

**NFR-USE-02** The approval prompt for `write_file` MUST include enough context for a human to make an informed decision: the target file path and the first 20 lines of the new content.  
*Acceptance:* Given a `write_file` call with a 200-line file, the approval prompt displays the path and lines 1–20 before the `[y/N]` prompt.

---

### 4.5 Maintainability (NFR-MAINT)

**NFR-MAINT-01** Adding a new tool MUST require changes in at most 3 locations: the tool's implementation, its approval classification, and the tool-definitions sent to the model. No other components should require modification.  
*Acceptance:* A code review of a newly added tool confirms changes exist in at most those 3 places.

**NFR-MAINT-02** The LLM provider integration MUST be isolated such that substituting a different provider requires no changes to the agent loop, event system, or tool implementations.  
*Acceptance:* A mock provider can replace the Anthropic client for the entire test suite without modifying any loop, event, or tool code.

---

### 4.6 Testability (NFR-TEST)

**NFR-TEST-01** The agent loop MUST be testable with a mock LLM provider that returns scripted response sequences, without network access or a real API key.  
*Acceptance:* The agent loop test suite passes entirely offline using injected mock API responses.

**NFR-TEST-02** Each tool MUST be independently testable in isolation, without starting the agent loop or making API calls.  
*Acceptance:* Each tool's tests pass without depending on the loop or any network connection.

**NFR-TEST-03** The approval system MUST be testable by injecting a mock approval listener that returns predetermined yes/no decisions.  
*Acceptance:* Tests can verify agent behavior under any sequence of approval/denial decisions without user interaction.

**NFR-TEST-04** The interactive session runner MUST be testable offline by passing scripted input lines (or a callable input source), an injectable clock (for the 3-second idle Ctrl+C window), and a mock provider, without launching a real terminal or PTY.  
*Acceptance:* Multi-prompt, slash-command, idle/active Ctrl+C, and turn-limit recovery tests run deterministically in pytest using injected inputs and a mock provider.

---

## 5. Edge Cases and Failure Behavior

### 5.1 Agent Loop

| Scenario | Required Behavior |
|----------|------------------|
| Model returns a response with no content and no tool calls | Treated as a finished prompt; loop emits `loop.finished` and returns to session input |
| Model returns a tool call for an unknown tool name | Error result returned: `{"error": "unknown tool: <name>"}`, loop continues |
| API call receives no response within 120 seconds | Counted as a failure; retried per NFR-REL-02 |
| Prompt hits `max_turns` on a response containing `tool_use` blocks | Unexecuted tools do not run; synthetic `"stopped: turn limit reached"` error `tool_result`s keep history valid; stays in session |
| `max_turns` is set to 0 in config | Startup validation error per FR-CFG-04; agent does not start |
| Ctrl+C received between tool calls (not mid-tool) | Current prompt stops; unexecuted `tool_use` blocks get `"interrupted"` error `tool_result`s; `loop.interrupted` emitted; returns to input prompt |
| Second Ctrl+C received while active prompt cancellation is still in progress | Force-quits immediately with exit code 130 |

### 5.2 Tools

| Scenario | Required Behavior |
|----------|------------------|
| `read_file` on a non-existent path | Error result: file not found; loop continues |
| `write_file` to a path requiring nested directory creation | Directories are created automatically; write proceeds (subject to approval) |
| `run_shell_command` produces stderr but exits with code 0 | Both stdout and stderr returned; model interprets the result |
| `run_shell_command` exits with a non-zero code | Returned as a structured result including the exit code; model decides how to handle it |
| `search_files` output exceeds `tool_output_cap_chars` | Output truncated per FR-CTX-04 with a suffix noting the character count omitted; no separate match-count limit exists |
| `write_file` approval prompt is shown but the user does not respond within a reasonable time | The prompt waits indefinitely; no timeout on user input |

### 5.3 Sub-agents

| Scenario | Required Behavior |
|----------|------------------|
| Sub-agent hits its own turn limit | Parent receives `{"error": "sub-agent exceeded turn limit", "turns_completed": N}` |
| Sub-agent API call fails 3 consecutive times | Sub-agent stops; parent receives a structured failure result |
| All concurrency slots are full and a new sub-agent is requested | New sub-agent is queued and starts when a slot opens; no error returned to the model |
| Sub-agent finishes with an empty final message | Parent receives `{"result": ""}` as the tool result |
| Sub-agent attempts to call `create_sub_agent` | Returns an error result: "sub-agents may not spawn sub-agents"; no new instance is created |

### 5.4 Context and Memory

| Scenario | Required Behavior |
|----------|------------------|
| Summarization API call itself fails | Error is logged and displayed as a one-line warning; original history is kept unchanged; the loop continues if context is still below `context_stop_pct` |
| Context reaches `context_stop_pct` (or HTTP 400 `"prompt too long"`) | `context.limit_reached` is emitted; current prompt stops with a plain message suggesting `/compact` or `/clear`; session stays open |
| Estimated pre-call context pushes above warn threshold mid-turn | Summarization is triggered before the next API call; `context.warn` is emitted |
| `/compact` called when there are too few turns to summarize (`cut_idx == 0`) | Prints one plain sentence explaining there are too few turns to summarize and makes no API call or history change |

### 5.5 Configuration

| Scenario | Required Behavior |
|----------|------------------|
| Config file exists but is not valid TOML | Startup error naming the file and the parse failure location |
| `context_warn_pct` ≥ `context_stop_pct` | Startup validation error naming both fields |
| `--config` path does not exist | Startup error: config file not found at the given path |
| `ANTHROPIC_API_KEY` set but invalid | First API call returns 401; agent stops and exits immediately with code 1 and an authentication error (no retry) |
| `shell_timeout_seconds` set to 0 | Startup validation error: timeout must be a positive integer |
| In-session `/max-turns 0` or invalid setting | One-line validation error naming the field; previous setting kept; session stays open |

### 5.6 Interactive Session and Slash Commands

| Scenario | Required Behavior |
|----------|------------------|
| Unknown slash command e.g. `/foo` | Prints short error and hints `/help`; no API call made |
| Bare `/yes` typed at prompt | Prints current skip-approval state; changes nothing |
| `/yes on` typed at prompt | Sets `skip_approval=true` from next prompt and warns that interactive approvals are disabled while never-allowed and working-directory rules still apply |
| Ctrl+C once at idle prompt | Prints `"Press Ctrl+C again to exit"`; resets if user waits > 3 s, types input, or starts a prompt |
| Ctrl+C twice within 3 s at idle prompt | Prints short session summary and exits with code 0 |
| Ctrl+C that cancelled a running prompt, followed by 1 idle Ctrl+C | Active cancellation does not count as first idle press; idle Ctrl+C prints `"Press Ctrl+C again to exit"` |
| Ctrl+C during `[y/N]` approval prompt | Denies the tool call without executing, adds `"interrupted"` error result, cancels prompt, and returns to input prompt |
| Ctrl+D at empty input prompt | Prints short session summary and exits with code 0 |

---

## 6. Constraints and Assumptions

- **C1:** The agent runs on Linux and macOS. Windows is not a supported platform at launch.
- **C2:** Python 3.11 or later is required. The minimum Python version MUST be validated at startup; running on an older version MUST produce a clear error and exit before any other work.
- **C3:** The agent requires network access to the Anthropic API. Offline or local model execution is not supported.
- **C4:** Shell commands are executed in a subprocess using the system shell (`/bin/sh`). The shell is not sandboxed or containerized.
- **C5:** Sub-agents share the same API key, model, and configuration as the parent. Per-sub-agent configuration is not supported.
- **C6:** "Characters ÷ 4" is used as a token count approximation for pre-call estimates. This approximation may undercount for non-Latin scripts.
- **C7:** context_window and max_output_tokens_reserved are configuration values. There is no built-in model table (FR-CFG-06).
- **C8:** The agent assumes the working directory is on a local filesystem. Network-mounted filesystems are not tested and not guaranteed to work, particularly for path resolution and boundary enforcement.
- **C9:** The agent does not detect or redact secrets in tool outputs. If `run_shell_command` produces output containing environment variables or credentials, that output is sent to the model as-is. This is a documented limitation.
- **C10:** Terminal live status uses the `rich` library when stdout is a TTY and MUST fall back automatically to plain lines when stdout is not a TTY.

---

## 7. Out of Scope

The following are explicitly not part of this project:

- **Session persistence and resume:** saving conversation history to disk or resuming a session after the process exits
- **Separate non-interactive mode:** `devagent "<task>"` runs `<task>` as the first prompt and stays in the interactive session
- **Anthropic extended-thinking API feature:** DevAgent never enables `thinking` on API requests or renders `ThinkingBlock`s (live `"Thinking..."` status reflects waiting on the API plus model interim text)
- **Dollar cost estimation or display:** token counts are tracked; monetary cost is not calculated
- **Multi-provider LLM support:** only Anthropic is supported at launch; a provider-agnostic interface is required (NFR-MAINT-02) but no second provider is implemented
- **Browser automation, HTTP fetch, or any network tool** beyond the LLM API call
- **Secrets detection or redaction** in tool outputs or the conversation history
- **File locking or write-conflict resolution** between parallel sub-agents (sub-agents are read-only)
- **Sub-agent write access or independent configuration**
- **IDE or GUI integration**
- **Remote or containerized execution**
- **Windows support**
- **Streaming output from the model** (responses are consumed in full before display)
- **Multi-user or shared sessions**

---

## 8. Open Questions

All open questions from the initial draft have been resolved. No open questions remain.


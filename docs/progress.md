# DevAgent — Progress Tracker

## Status

| # | Task | Status | Date Finished |
|---|------|--------|---------------|
| 1 | Tracer Bullet: project setup, core loop, one tool, stubs | Not started | — |
| 2 | Remaining tools + full Permission & Approval | Not started | — |
| 3 | Context Manager (token tracking + summarization) | Not started | — |
| 4 | Sub-agents (runner, fan-out, cancellation) | Not started | — |
| 5 | Complete display (all events + final summary + shutdown paths) | Not started | — |
| 6 | Hardening (retries, edge cases, integration tests) | Not started | — |

## Current Position

- **Active task:** None — project not yet started.
- **Next task:** Task 1 — Tracer Bullet.

## Decision Log

*(Empty — no decisions recorded yet. Append newest entries at the bottom; never edit or delete existing entries.)*

Format for each entry:
```
N. Date | Task N | Decision: … | Reason: … | Alternative considered: …
```

## Deviations

*(Empty — no deviations from requirements.md or architecture.md recorded yet.)*

## Needs Decision

*(Empty — no open questions blocking implementation.)*

## Notes for the Next Agent

- **No code exists yet.** Task 1 builds the entire project skeleton from scratch: directory layout, `pyproject.toml`, all data-structure modules, Config Loader, Event Emitter, Provider Wrapper (with retry), Agent Loop core, `read_file` tool, stubs for Permission & Approval and Context Manager, minimal Display, Logger, and CLI entry point.
- Install the package in editable mode with `pip install -e .` before running anything.
- Run the test suite with `pytest` from the project root.
- Read `docs/requirements.md` and `docs/architecture.md` before writing any code. `requirements.md` is the source of truth for WHAT to build; `architecture.md` is the source of truth for HOW it is organized. If they appear to conflict, note it in this file under **Deviations** and follow `requirements.md`.
- The system prompt lives in a single constant `SYSTEM_PROMPT` in `devagent/prompts.py`. Do not scatter prompt text elsewhere.
- After completing any task that implements the agent loop, event emitter, context manager, or sub-agent runner, add a 4–6 line plain-English explanation here under **Notes for the Next Agent** describing how that component works and any non-obvious choices made during implementation.


# Plan

## What we're building

A coding agent that runs in the terminal, like Claude Code. You give it a task, and it reads files, edits code and runs commands until the task is done. We keep it minimal and build it from scratch.

## The agent loop

The agent is a model inside a loop. The user's request goes into a message history, and the history is sent to the model along with the tools it can use. If the model asks for a tool, we run it, add the result to the history, and ask the model again. This repeats until the model replies without asking for a tool, or until a maximum number of turns is reached.

The model has no memory between calls, so the message history is its memory. We send the whole history every time.

If a tool fails, the error goes back to the model as a result instead of crashing the loop, so the model can try something else.

## Events

The loop doesn't print, log or ask for permission itself. It only announces what it is doing by emitting events, like "about to use a tool", "tool finished" or "done". Everything else lives outside the loop as listeners that react to those events: the terminal display, the logger, the approval prompt. This keeps the loop clean, and it is the same idea behind how Claude Code hooks work.

Most listeners only watch. The approval prompt is the one that can say yes or no before a tool runs.

(This is the event emitter pattern, not the asyncio event loop.)

## Sub-agents

The main agent can create sub-agents. A sub-agent is another instance of the same agent, started as a tool call. Several can run in parallel, each on its own task, and each reports back to the parent when done.

Each sub-agent starts with its own empty history, and only its final answer goes back to the parent. A sub-agent can read many files without filling up the parent's context.

## Context and memory

Everything the model sees in a call (system prompt, tools, full history, all tool results) has to fit in the context window. The history grows every turn, and tool outputs are what grow it fastest.

The user always sees how much of the context window is used, as a percentage. Each model response reports how many tokens it received, and we divide that by the available window.

If the context fills up, we deal with it in layers:

- Large tool outputs are cut down so one call can't flood the context.
- Old tool results are cleared once they're no longer needed.
- Around 75%, the older part of the conversation is summarized and replaced with the summary, and the recent turns are kept as they are.
- The user is warned as it gets close to full.
- If it still reaches the limit, the agent stops cleanly with a clear message instead of crashing.

Sub-agents help here too, since they keep heavy reading out of the parent's context.

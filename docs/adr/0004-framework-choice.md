# ADR-004: LangGraph for the agent workflow

**Status:** Accepted

## Context

The brief asks for a framework of our choice, why we chose it, and our level of experience
with it.

The agent isn't an open-ended "think, call a tool, repeat" loop. It's a fixed workflow with
a few decisions in it:

- a free rule-based guard that can end the question before any LLM call
- one planning call that can also end it (clarify, out of scope)
- running the planned queries
- a review that either answers, stops (refused, nothing worked) or sends one step back for
  repair, at most twice and only while the call budget allows
- one answer call

What matters most is that the number of LLM calls is bounded and predictable (2 to 5 per
question), that safety checks sit at fixed points the model can't route around, and that
every step is easy to test and to trace.

## Options considered

| Option | Why not (or why) |
|---|---|
| **Plain Python** | Would work for this size. But the review ⇄ repair loop, early exits and per-step tracing end up as a hand-rolled state machine, which is what LangGraph already is. |
| **LangChain agents (ReAct style)** | The model decides how many tool calls to make. That's the opposite of a bounded budget, and the prompts live inside the framework. |
| **CrewAI / multi-agent frameworks** | Several agents talking to each other multiplies LLM calls. Nothing here needs more than one agent. |
| **Google ADK** | A good fit with Gemini and Vertex, and worth another look for production. At the time it was less mature for typed, explicit state machines than LangGraph. |
| **PydanticAI** | Very nice typed tool calling. Less natural for an explicit graph with loops and conditional exits. |
| **LangGraph** | An explicit graph of nodes and edges over typed state. Loops and early exits are edges we draw ourselves, nothing is hidden, and it adds no prompts of its own. |

## Decision

Use **LangGraph** for the workflow, and keep it at arm's length:

- The graph lives in `application/agent/graph.py`. Each node is a plain method that takes
  the state and returns what it changed, so nodes are unit tested without running a graph.
- LangGraph only does flow. The LLM, BigQuery, the safety rules and the tools are our own
  code behind ports. We don't use LangChain's model wrappers, prompt templates or tools.
- The budget, retries and fallback live in our LLM wrapper, not in the framework, so they
  apply the same way whatever runs the workflow.
- Every node is wrapped in a span, so traces show the graph step by step.

## Consequences

- The call budget is guaranteed by the shape of the graph plus the budget wrapper, not by
  asking the model nicely.
- Replacing LangGraph would mean rewriting `_build()` in one file (around 30 lines). The
  nodes, prompts and tools wouldn't change.
- For production, LangGraph brings things we'd want anyway: checkpointing (resume a
  conversation on another Cloud Run instance) and interrupts (pause for a human, which is
  how a "send this report by email?" confirmation would work).
- One more dependency, and LangGraph moves quickly. It's pinned to a minimum version and
  the surface we use is small (`StateGraph`, `add_node`, `add_edge`,
  `add_conditional_edges`, `compile`, `invoke`).

## Experience level

> **To fill in by the author:** your honest experience with LangGraph (and LangChain, if
> relevant): how long you've used it, on what kind of projects, and anything you had to
> learn for this one. Reviewers asked for this specifically, so a sentence or two in your
> own words is better than a polished paragraph.

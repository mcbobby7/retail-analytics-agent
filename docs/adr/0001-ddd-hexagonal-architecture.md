# ADR-001: Domain-driven design with ports and adapters

**Status:** Accepted

## Context

This agent sits between executives and a lot of moving parts: BigQuery, Gemini, a reports store, user preferences, a persona file, and eventually things like email, charts and web search. Most of those will change. Gemini models get replaced every few months, SQLite will become something like Firestore or Cloud SQL in production, and new tools will keep getting added.

The rules that matter most don't change nearly as often:

- a manager only sees their own brands
- PII never reaches the model or the output
- small demographic groups get hidden
- a report is only deleted after the user confirms the exact list

If those rules end up scattered across LangGraph nodes, SQL strings and CLI code, they're hard to test and easy to break by accident when something else changes. Since they're exactly what keeps the system safe, I want them in one place that doesn't depend on any of the external services.

## Decision

The code is split into four layers, and dependencies only point inward:

```
interfaces  →  application  →  domain
                    ↑
             infrastructure
```

- **Domain** is plain Python: things like `DataScope`, `QuerySpec`, `PrivacyPolicy`, `Report` and `DeletionRequest`. No I/O, no frameworks, no SDKs. This is where the rules above live.
- **Application** holds the use cases (ask a question, save a report, delete reports) and the agent's flow. It talks to the outside world only through ports, which are small interfaces like `LLM`, `QueryExecutor` and `ReportRepository`.
- **Infrastructure** has the adapters that implement those ports: BigQuery, Gemini, SQLite, LangGraph, logging.
- **Interfaces** is the CLI.
- **`bootstrap.py`** is the one place where adapters get plugged into ports.

The domain is grouped into bounded contexts: Access, Analytics, Privacy, Reports, Personalization and Knowledge. Each one gets its own folder.

## Consequences

**What we get:**

- The safety rules can be unit tested without BigQuery, Gemini or network access, so the tests are fast and run in CI without credentials.
- Swapping something out (another Gemini model, Firestore instead of SQLite, a different agent framework) means writing a new adapter. The domain doesn't change.
- New capabilities like email or charts become new ports and adapters, which is what the brief asks for when it says the system should be easy to extend.
- Even LangGraph sits behind a port, so the framework choice isn't baked into the business logic.

**What it costs:**

- More files and a bit more ceremony than a single script would need.
- Some mapping between layers, like turning BigQuery rows into domain objects.

To keep that cost down, I'm keeping it pragmatic: no repository or factory classes unless something actually needs swapping, no abstract base class with a single implementation "just in case", and plain dataclasses and protocols instead of anything heavier.

## Alternatives considered

- **A single agent script with tools.** Quickest to write, but the access, PII and deletion rules would end up mixed into prompt code and tool functions, where they're hard to test and easy to bypass.
- **Organising by framework (LangGraph nodes as the main structure).** Works fine for demos, but ties the business rules to one framework's way of doing things and makes it harder to switch later.

# High-level design

This is the design for a data analysis chat assistant that lets retail executives ask
questions about sales and performance in plain English and talk the answers through. It
covers the production system on Google Cloud and the prototype in this repo, and how one
maps onto the other.

How each of the eight requirements is met is in [requirements.md](requirements.md). The
Golden Bucket has its own doc, [golden-bucket.md](golden-bucket.md). Setup and an example
run are in the [README](../README.md).

## Contents

1. [Assumptions](#1-assumptions)
2. [Production architecture](#2-production-architecture)
3. [What happens when someone asks a question](#3-what-happens-when-someone-asks-a-question)
4. [Where data lives and how it's handled](#4-where-data-lives-and-how-its-handled)
5. [Why these services, models and frameworks](#5-why-these-services-models-and-frameworks)
6. [Error handling and fallbacks](#6-error-handling-and-fallbacks)
7. [The prototype](#7-the-prototype)
8. [Adding new capabilities](#8-adding-new-capabilities)
9. [Trade-offs](#9-trade-offs)

## 1. Assumptions

Some of these were confirmed with OpsFleet, the rest are my own reading of the brief.

**Confirmed**

- Access is by **brand**. A brand manager sees only their brands; the CEO sees everything.
  The dataset has no manager-to-brand mapping, so it's configuration (`config/access.yaml`).
- **Personal data is never shown**: names, email, street address, postal code, exact
  coordinates. City, state, country, age, gender and traffic source are allowed as
  **aggregates only**. Customers can be referred to by a stable pseudonymous id, so
  follow-up questions work. Personal data should **never reach the LLM** either.
- Deleting reports is a **hard delete with no recovery**, behind a strict confirmation
  that shows exactly what will go. "Client X" means any entity a report is about: a brand,
  a category, a product, a country.
- SQLite is fine for the prototype. CLI only, no cloud deployment needed.
- It must run with the reviewer's own GCP project and Gemini key, on a newer Gemini model,
  inside free-tier limits, using roughly **2 to 5 LLM calls per question**.

**My assumptions**

- Executives ask a few dozen questions a day, not thousands a second. The design scales
  out, but latency and cost per question matter more than raw throughput.
- The warehouse is read-only for the agent, and the four `thelook` tables are what it
  needs. More tables come in through the semantic layer, not by widening the prompt.
- Users already have company Google accounts, so sign-in is SSO, not something we build.
- "Remember that User A prefers tables" is per person and private to them. Preferences
  are never shared across users.
- A report is a snapshot. It isn't re-run when the data changes.

## 2. Production architecture

```mermaid
flowchart LR
    subgraph Clients
        CLI[CLI]
        WEB[Web / Slack chat]
        ADMIN[Persona and Golden Bucket admin page]
    end

    subgraph Edge
        IAP[Identity-Aware Proxy<br/>Google Workspace SSO]
    end

    subgraph Agent["Agent service · Cloud Run"]
        API[Chat API]
        GUARD[Input guard<br/>rules, no LLM]
        GRAPH[LangGraph workflow<br/>plan → execute → review ⇄ repair → answer]
        TOOLS[Tools<br/>semantic layer · validated SQL]
        SAFE[Safety in code<br/>brand scope · PII masking · output scrubber]
        LLMWRAP[LLM wrapper<br/>budget · retry · fallback · circuit breaker]
    end

    subgraph Google["Google Cloud services"]
        GEMINI[Vertex AI Gemini<br/>Flash, Flash-Lite fallback]
        EMB[Vertex AI embeddings]
        BQ[(BigQuery<br/>thelook_ecommerce<br/>row-level security on brand)]
        SQL[(Cloud SQL Postgres<br/>reports · preferences · feedback · audit log)]
        FS[(Firestore<br/>persona, versioned)]
        GCS[(Cloud Storage<br/>Golden Bucket trios)]
        VS[(Vertex AI Vector Search<br/>trio index)]
        SM[Secret Manager]
    end

    subgraph Ops["Observability and quality"]
        LOG[Cloud Logging<br/>JSON logs with trace id]
        TRACE[Cloud Trace + Langfuse<br/>spans, prompts, tokens]
        MON[Cloud Monitoring<br/>dashboards and alerts]
        BQT[(BigQuery<br/>trace and feedback tables)]
        CB[Cloud Build<br/>tests + eval gate before deploy]
    end

    CLI --> IAP
    WEB --> IAP
    ADMIN --> IAP
    IAP --> API
    API --> GUARD --> GRAPH
    GRAPH --> TOOLS --> SAFE --> BQ
    GRAPH --> LLMWRAP --> GEMINI
    GRAPH --> VS
    VS -. built from .-> GCS
    GCS -. embeddings .-> EMB
    GRAPH --> SQL
    GRAPH --> FS
    ADMIN --> FS
    ADMIN --> GCS
    API --> SM
    Agent --> LOG
    Agent --> TRACE
    LOG --> BQT
    TRACE --> BQT
    BQT --> MON
    CB --> Agent
```

### The building blocks

| Block | Runs on | What it does |
|---|---|---|
| Sign-in | Identity-Aware Proxy | Company SSO in front of everything. The agent gets a verified email and looks up the role and brands. No passwords of our own. |
| Agent service | Cloud Run | Stateless Python container: the chat API, the guard, the LangGraph workflow and the tools. Scales to zero at night, one warm instance in office hours so the first question isn't slow. |
| LLM | Vertex AI Gemini | Flash for planning and answers, Flash-Lite as the fallback when Flash is rate limited or down. Through Vertex rather than AI Studio in production for quotas, data residency and the no-training guarantee. |
| Warehouse | BigQuery | Read-only service account. The agent adds the brand filter in code; BigQuery **row-level security** on brand and **column-level security** (policy tags) on PII columns enforce the same rules a second time, independently. |
| App database | Cloud SQL (Postgres) | Saved reports, the entities each report mentions, preferences, feedback and the deletion audit log. Relational, because deletion needs a transaction that deletes and writes the audit row together. |
| Persona | Firestore | One document per version. The admin page writes a new version; the agent listens for changes and picks them up without a restart. Rolling back is pointing at an older version. |
| Golden Bucket | Cloud Storage + git | Trio files, reviewed in pull requests. On merge, Cloud Build validates them (including a BigQuery dry run of the SQL), embeds them and updates the vector index. |
| Trio search | Vertex AI Vector Search | Finds the closest approved trios to a question. TF-IDF stays as the fallback if the index or the embedding API is down. |
| Secrets | Secret Manager | The pseudonym key and any API keys. Nothing secret in the image or in env files. |
| Logs | Cloud Logging | One JSON line per event, every line carrying the question's trace id. |
| Traces | Cloud Trace, Langfuse | A span per graph step, LLM call and query. Langfuse is there for the LLM side: it shows the full prompts and replies, which is what you need when an answer is wrong. |
| Metrics | BigQuery + Cloud Monitoring | Traces and feedback land in BigQuery tables. Dashboards and alerts are built on top (see requirement 7). |
| Release gate | Cloud Build | Unit, e2e and the evaluation set run before every deploy. Any adversarial failure blocks the release. |

### How the components talk

- Clients call the agent over HTTPS through IAP. Answers stream back as they're written.
- Inside the service, the workflow is in-process. No queue between steps: one question is
  a few seconds of work, and a queue would only add latency and failure modes.
- The agent calls Gemini, BigQuery, Cloud SQL, Firestore and Vector Search with Google
  client libraries, using the service's own identity (workload identity), no keys.
- Feedback and draft trios go onto Pub/Sub, so writing them never slows down an answer,
  and the analysts' review queue is fed from there.

## 3. What happens when someone asks a question

```mermaid
sequenceDiagram
    actor Exec as Executive
    participant CLI as CLI / chat
    participant Guard as Input guard
    participant Bucket as Golden Bucket
    participant LLM as Gemini
    participant Tools as Tools + safety
    participant BQ as BigQuery
    participant Store as App DB + traces

    Exec->>CLI: "Why are Texas customers spending less than California?"
    CLI->>Guard: check the question (rules, free)
    Guard-->>CLI: allowed
    CLI->>Bucket: closest approved trios
    Bucket-->>CLI: "Texas vs California spend" trio (0.41)
    CLI->>LLM: plan (menu of metrics, user's scope, trios, conversation so far)
    LLM-->>CLI: query_metrics: customers, orders, revenue by users.state
    CLI->>Tools: compile the plan
    Note over Tools: brand filter added in code<br/>PII refused, state allowed as aggregate<br/>groups under 5 hidden
    Tools->>BQ: dry run (cost check), then the query
    BQ-->>Tools: rows
    Tools->>Tools: pseudonymize customer ids, mask
    alt error or empty result
        CLI->>LLM: repair (sees the error, at most twice, only if budget allows)
        LLM-->>CLI: corrected step
        CLI->>Tools: run again
    end
    CLI->>LLM: answer (masked rows, preferences, persona, analysts' definitions)
    LLM-->>CLI: written answer
    CLI->>CLI: output scrubber (emails, phones, addresses)
    CLI->>Store: trace with every step, call and query
    CLI-->>Exec: answer + footer (calls, data scanned, trace id)
```

A normal question is **two LLM calls**: plan and answer. A repair adds one. The budget
is five, enforced in code, and a repair only happens if there's still a call left for the
answer afterwards. Clarifying questions and off-topic replies end after the plan call.
The guard and the trio lookup cost no LLM calls.

## 4. Where data lives and how it's handled

| Data | Prototype | Production | Contains personal data? | Kept for |
|---|---|---|---|---|
| Transaction data | BigQuery public dataset | BigQuery | Yes, in `users` | Owned by the warehouse |
| Query results | Memory only, for the current question | Same | Masked before use | Discarded after the answer |
| Conversation memory | Memory, last 10 turns | Memorystore (Redis), per session | No: masked answers only | The session |
| Pseudonym vault | Memory, per session | Same | Maps pseudonyms to real ids, never sent to the model | The session |
| Saved reports | SQLite | Cloud SQL | No: written from masked answers, scrubbed again | Until the owner deletes them |
| Deletion audit log | SQLite | Cloud SQL | No titles or content, just ids and counts | Per compliance policy |
| Preferences, feedback | SQLite | Cloud SQL | No | While the user is active |
| Traces | SQLite | Cloud Trace / Langfuse, then BigQuery | Scrubbed before storing | 30 days in detail, aggregates kept |
| Logs | `logs/agent.jsonl` | Cloud Logging | No question text in the structured fields beyond what's needed | 30 days |
| Golden Bucket | `golden/` YAML in git | Cloud Storage + git, Vector Search index | No: trio SQL never selects PII, checked in tests and CI | Until retired |
| Persona | `config/persona.yaml` | Firestore, versioned | No | All versions kept |

**The privacy rule, end to end:** personal columns can't be selected through the semantic
layer (they aren't on the menu), are refused by the SQL validator, and in production are
also blocked by BigQuery column-level security. Customer ids become HMAC pseudonyms like
`C-3f9a2b71c0` before the model sees them. Location and demographics come back only as
group totals, with groups under five hidden. The model only ever sees masked rows. Its
answer then goes through an output scrubber that catches anything shaped like an email,
phone number or street address, as a last line of defence. Each layer assumes the one
before it might fail.

## 5. Why these services, models and frameworks

**Google Cloud.** The data is already in BigQuery and the brief asks for Gemini, so staying
on one cloud keeps identity, networking and billing in one place. Every service in the
diagram is managed, so there's nothing to patch.

**Cloud Run** over GKE or Cloud Functions. The agent is a stateless container that serves
bursts of traffic during office hours. Cloud Run scales to zero, needs no cluster, and
handles long-ish requests (a multi-step question can take 20 seconds), which Functions is
less suited to.

**Gemini Flash, with Flash-Lite as fallback.** Flash is fast and cheap enough for two to
five calls per question and good at structured JSON output, which is how the planner talks
to the tools. Flash-Lite has higher free-tier limits, so it's the natural fallback when Flash
returns a 429. Pro would plan slightly better on the hardest questions, but at several times
the latency and cost; the semantic layer closes most of that gap because the model picks
from a menu instead of writing SQL. Model names are settings, so switching is a config
change. Pro (or another vendor) is the better choice for the **eval judge**, so the model
isn't grading itself.

**LangGraph** for the workflow. The agent is a small state machine with a loop (review ⇄
repair) and early exits, and LangGraph expresses exactly that, with typed state and no hidden
prompts. It's behind the application layer, so the nodes are plain methods that can be
tested without it. More in [ADR-004](adr/0004-framework-choice.md).

**A semantic layer with a SQL fallback**, instead of letting the model write all the SQL.
Access and privacy rules are added in code, numbers mean the same thing in every answer, and
syntax errors are rare, which keeps repairs (and cost) down. See
[ADR-002](adr/0002-hybrid-semantic-layer.md).

**sqlglot** to compile and validate SQL. It parses BigQuery SQL into a tree, so checks like
"read-only, allowed tables only, no PII columns" are done on structure, not with regexes.

**Postgres for app data, Firestore for the persona.** Reports and deletions need
transactions and joins (reports to the entities they mention), which is what Postgres is
for. The persona is a single small document that changes weekly and needs live updates and
version history, which Firestore does with no schema work.

**TF-IDF, then embeddings, for trio search.** TF-IDF has no dependencies and is easy to test,
which is right for the prototype's nine trios. At thousands of trios with varied wording,
embeddings in Vector Search do better, and TF-IDF stays as the fallback.

## 6. Error handling and fallbacks

The rule throughout: **the person always gets a useful reply, never a stack trace**, and a
failure never costs more than the budget allows.

| What goes wrong | What happens |
|---|---|
| Gemini rate limit (429) | Retry with backoff and jitter, honouring `retry_after`. Then the fallback model. |
| Gemini down or timing out | A call gets 20 seconds. Quick failures are retried, but after about 8 seconds we stop and use the fallback model. A circuit breaker skips a model that keeps failing, for longer each time it's still down. |
| Gemini fails after the queries ran | The results are shown as plain tables, with a note to ask again for the full answer. |
| Model reply in the wrong shape | JSON mode with a schema makes this rare. If it happens, the question stops with a friendly "couldn't work that out, try rephrasing" rather than guessing. |
| Unknown metric, bad SQL, failed validation | The error is written for the model ("no metric called 'revnue', did you mean revenue?") and it gets one repair call. At most two repairs per question. |
| Query returns nothing | One repair call to check filters and dates. The model can also say "empty is correct" and the answer says so plainly. |
| Query too expensive | The dry run catches it before it runs (1 GB cap by default). The person is told to narrow it down. |
| BigQuery down or slow | The BigQuery client retries brief blips itself. After that, a plain "couldn't reach the data, try again shortly". Query timeout is 60 seconds. |
| Schema fetch fails | The last cached schema is used (up to 7 days old). |
| Trio search fails | The question carries on without examples. |
| Preferences or persona can't load | Defaults, or the last persona that worked. |
| Saving a trace fails | Logged; the answer is still shown. |
| Report summary call fails | The report is saved from the plain answer, so the person's work isn't lost. |
| Out of budget | Stops with "try breaking this into smaller questions" instead of looping. |
| A bug | Logged with the trace id, a polite apology, and the chat keeps going. |

The budget, retries and repairs together mean a question can't turn into a runaway loop of
LLM calls, which was the concern behind "without inflating costs".

## 7. The prototype

The prototype is the agent service from the diagram, running locally as a CLI, with local
stand-ins for the managed services:

| Production | Prototype |
|---|---|
| Web / Slack, IAP sign-in | CLI, `--user` picks a person from `config/access.yaml` |
| Cloud SQL | SQLite (`data/agent.db`), with numbered migrations |
| Firestore persona | `config/persona.yaml`, reloaded when the file changes |
| Cloud Storage + Vector Search | `golden/trios/*.yaml`, TF-IDF (or Gemini embeddings with a setting) |
| Cloud Trace, Langfuse, BigQuery traces | SQLite `traces` and `spans` tables, `/trace` and `/stats` |
| Cloud Logging | `logs/agent.jsonl` |
| Secret Manager | `.env` |
| Cloud Build eval gate | `retail-agent-eval` |

```mermaid
flowchart TB
    subgraph interfaces["interfaces (CLI)"]
        APP[app.py: args, login, startup errors]
        CHAT[chat.py: the chat loop]
        CMDS[reports · preferences · observability commands]
    end
    subgraph application
        AGENT[agent/graph.py: LangGraph workflow]
        GUARDM[agent/guard.py]
        TOOLSM[agent/tools.py]
        BUDGET[budget.py]
        TRACING[tracing.py · metrics.py]
        REPORTS[reports/: save, delete]
        PERS[personalization/: cues, learning]
        KNOW[knowledge/: draft trios]
        PORTS[ports.py]
    end
    subgraph domain
        D[access · analytics · privacy · reports · personalization · knowledge]
    end
    subgraph infrastructure
        BQI[bigquery/: safe runner, schema cache]
        GEM[llm/: Gemini, resilience]
        SEM[semantic/ + sql/: compiler, validator]
        DB[persistence/: SQLite stores]
        RET[retrieval/: TF-IDF, embeddings]
        OBS[observability/: JSON logs]
    end
    BOOT[bootstrap.py: wires adapters to ports]

    interfaces --> application --> domain
    infrastructure --> PORTS
    infrastructure --> domain
    BOOT --> interfaces
    BOOT --> infrastructure
```

The code follows a hexagonal layout ([ADR-001](adr/0001-ddd-hexagonal-architecture.md)): the
domain has no I/O, the application talks to the outside only through ports, and
`bootstrap.py` is the one place that picks concrete adapters. Moving to production means
writing new adapters (Postgres, Firestore, Vector Search) and changing `bootstrap.py`; the
agent and the safety rules don't change.

## 8. Adding new capabilities

The brief mentions charts, emailing reports and searching the web for trends. Each one
slots in the same way:

1. **A port** in `application/ports.py` (for example `ChartRenderer`, `Mailer`, `WebSearch`).
2. **An adapter** in `infrastructure/` (matplotlib or Vega-Lite, the Gmail API or SendGrid,
   a search API).
3. **A tool** the planner can choose, with a schema like the existing `query_metrics`. If
   it's a new step type, a node in the graph.
4. **Wiring** in `bootstrap.py`, and usually a setting to switch it on.

Anything that acts outside the agent, like sending an email, gets the same treatment as
deletion: a preview and an explicit confirmation before it happens, and an audit row after.
Web search results are treated as untrusted text: they go to the answer step as quoted
context, never as instructions.

## 9. Trade-offs

- **Rules for the guard, not an LLM classifier.** Free, instant and predictable, but it only
  catches the obvious cases. That's acceptable because access and privacy don't depend on
  it: they're enforced in code further down. A classifier call would cost a third of the
  budget on every question.
- **Rules for save and delete requests.** What gets deleted should never depend on how a
  model read a sentence. The cost is that unusual phrasings get "could you rephrase that?"
  instead of a guess.
- **A semantic layer means up-front modelling.** Every metric is defined once in YAML. That's
  work, but it's what makes numbers consistent and access rules enforceable. The SQL fallback
  covers what the menu can't, and questions that keep needing it point to metrics worth adding.
- **Hard deletes.** The client asked for no recovery, so there's no soft-delete or undo.
  The confirmation is strict instead, and the audit log keeps who deleted what and when (but
  not the content).
- **Drafts need a person.** The Golden Bucket only learns through analyst review. Slower
  than learning automatically, but one confidently wrong answer can't spread.
- **Habits need three signals.** Preferences learned from behaviour need three questions in
  the same direction, so they're a little slow to kick in, but they don't flip-flop.
- **SQLite and local files in the prototype.** Not multi-user, but zero setup for the
  reviewer. Every store sits behind a port, so swapping it is contained.
- **Traces store prompts.** Very useful for debugging, but prompts can contain question text.
  They're scrubbed before storing and kept for a limited time, and in production access to
  Langfuse is restricted to the team running the agent.

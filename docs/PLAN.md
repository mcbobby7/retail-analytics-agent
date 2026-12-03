# Build Plan: Retail Analytics Chat Agent

OpsFleet take-home. Data analysis chat agent over `bigquery-public-data.thelook_ecommerce`,
built with clean DDD / hexagonal architecture and delivered as small, reviewable commits.

---

## 1. Key decisions

| Area | Decision |
|---|---|
| Language | Python 3.11+ |
| Architecture | DDD + hexagonal (ports & adapters), pragmatic: no layers or classes we don't need |
| Agent framework | LangGraph (behind an application port, so it can be swapped) |
| LLM | A newer, light Gemini Flash model via `google-genai`, chosen for free-tier rate limits. Model names are configurable |
| LLM call budget | 2–5 calls per question, enforced in code. Guarding and routing are folded into the planning call, not separate calls |
| Query strategy | Hybrid: YAML semantic layer first (`query_metrics`), validated free-form SQL fallback (`run_sql`) |
| SQL safety | `sqlglot` for compiling and validating SQL |
| Privacy | PII never reaches the LLM: results are masked, user IDs pseudonymized and small groups suppressed **before** the model sees them |
| Data | Provided `BigQueryRunner`, kept unchanged, wrapped in `SafeQueryRunner` |
| Credentials | Supplied externally (`GEMINI_API_KEY`, `GOOGLE_CLOUD_PROJECT`, Application Default Credentials). Nothing is tied to our own project |
| Storage | SQLite (reports, preferences, traces); production approach described in the HLD |
| CLI | `argparse` + `rich` (typer wasn't needed for a handful of flags) |
| Knowledge graph | Not used. Join graph lives in the semantic YAML (see ADR-003) |

## 2. Architecture

### Layers (dependencies point inward only)

```
interfaces  →  application  →  domain
     ↘            ↓ (ports)
      infrastructure (adapters implement ports)
```

- **domain**: pure Python. Entities, value objects, policies. No I/O, no frameworks.
- **application**: use cases and the agent orchestration. Talks to the outside world only through ports (interfaces).
- **infrastructure**: adapters for BigQuery, Gemini, SQLite, embeddings, logging.
- **interfaces**: the CLI.
- **bootstrap.py**: the composition root. The only place where adapters are wired to ports.

### Bounded contexts

| Context | Responsibility | Key concepts |
|---|---|---|
| **Access** | Who the user is and which brands they may see | `User`, `Role` (CEO / manager), `DataScope` (brand list, or all brands) |
| **Analytics** (core) | Turning questions into safe queries | `SemanticModel`, `Metric`, `Dimension`, `QuerySpec`, `SqlPolicy` |
| **Privacy** | Keeping PII away from the LLM and the output | `PrivacyPolicy` (PII denylist, aggregate-only dimensions, minimum group size), `Pseudonymizer`, `ResultMasker` |
| **Reports** | Saved reports and destructive operations | `Report` (aggregate, with the entities it mentions), `DeletionRequest` (state machine) |
| **Personalization** | User preferences and CEO persona | `UserPreferences`, `Persona` |
| **Knowledge** | Golden trios (Question → SQL → Report) | `Trio`, `TrioRetriever` port |
| **Observability** (shared) | Traces, metrics, structured logs | `Trace`, `Span`, `trace_id` |

### Folder structure

```
retail-analytics-agent/
├── pyproject.toml
├── requirements.txt
├── .env.example
├── README.md
├── config/
│   ├── semantic/thelook.yaml      # metrics, dimensions, joins (no data)
│   ├── access.yaml                # users, roles and allowed brands (CEO = all)
│   ├── privacy.yaml               # PII columns, aggregate-only columns, min group size
│   └── persona.yaml               # editable tone/instructions, hot-reloaded
├── golden/trios/*.yaml            # seed Golden Bucket
├── docs/
│   ├── PLAN.md
│   ├── DESIGN.md                  # HLD, Mermaid diagrams, technical explanation
│   ├── requirements.md            # how each requirement is solved
│   ├── golden-bucket.md           # trio format, update process, retrieval
│   └── adr/                       # architecture decision records
├── src/retail_agent/
│   ├── shared/                    # errors, Result type, ids, clock
│   ├── domain/
│   │   ├── access/
│   │   ├── analytics/
│   │   ├── privacy/
│   │   ├── reports/
│   │   ├── personalization/
│   │   └── knowledge/
│   ├── application/
│   │   ├── ports.py               # LLM, QueryExecutor, Repositories, Retriever, Tracer
│   │   ├── use_cases/             # ask_question, save_report, request/confirm deletion
│   │   └── agent/                 # tools + orchestrator contract
│   ├── infrastructure/
│   │   ├── bigquery/              # bq_client.py (provided), safe_runner.py, schema.py
│   │   ├── llm/                   # gemini.py, resilience.py (retry, fallback, breaker, budget)
│   │   ├── semantic/              # yaml_loader.py, join_resolver.py, compiler.py
│   │   ├── sql/                   # validator.py (fallback path)
│   │   ├── privacy/               # result masking, pseudonymization, output scrubber
│   │   ├── orchestration/         # LangGraph graph
│   │   ├── persistence/           # sqlite + migrations
│   │   ├── retrieval/             # embeddings + TF-IDF fallback
│   │   └── observability/         # logging, tracing, metrics
│   ├── interfaces/cli/            # app.py, commands.py, renderers.py
│   └── bootstrap.py
└── tests/
    ├── unit/                      # domain + application, no network
    ├── integration/               # BigQuery / Gemini, skipped without credentials
    ├── e2e/                       # scripted CLI conversations
    └── evals/                     # question set + LLM-judge runner
```

## 3. Way of working

- **Branching:** all work happens on `main`, one commit at a time. Each commit is tested before the next one starts.
- **Commits:** [Conventional Commits](https://www.conventionalcommits.org/) (`feat(scope):`, `fix:`, `test:`, `docs:`, `chore:`, `ci:`, `refactor:`). One logical change per commit.
- **Definition of done per commit:** lint (`ruff`), types (`mypy`), and unit tests pass. New behaviour comes with its tests in the same commit.
- **Secrets:** never committed. `.env` is git-ignored; `.env.example` documents the variables.
- **Policy in config:** access, privacy rules and persona live in YAML, so they change without code changes.

## 4. Milestones and commits

Checkboxes are ticked as work lands.

### M0: Foundation
- [x] `chore: initialize repository with pyproject, gitignore and readme stub`
- [x] `chore: add ruff, mypy, pytest and pre-commit configuration`
- [x] `ci: add GitHub Actions workflow for lint, type check and tests`
- [x] `docs: add build plan and ADR-001 (DDD + hexagonal architecture)`
- [x] `feat(shared): add settings loading with pydantic-settings and .env.example`
- [x] `feat(shared): add error hierarchy and Result type`

### M1: Domain model
- [x] `feat(access): add User, Role and brand-based DataScope (CEO sees all brands)`
- [x] `feat(analytics): add Metric, Dimension and Join domain entities`
- [x] `feat(analytics): add QuerySpec value object with validation rules`
- [x] `feat(privacy): add PrivacyPolicy (PII denylist, aggregate-only dimensions, minimum group size)`
- [x] `feat(reports): add Report aggregate with ownership and mentioned entities`
- [x] `feat(reports): add DeletionRequest state machine (pending → confirmed / cancelled / expired)`
- [x] `feat(personalization): add UserPreferences and Persona`
- [x] `feat(knowledge): add Trio entity`

### M2: Semantic layer
- [x] `feat(semantic): add thelook semantic model definitions`
- [x] `feat(semantic): load YAML into domain SemanticModel`
- [x] `feat(semantic): resolve join paths between entities`
- [x] `feat(semantic): compile QuerySpec to BigQuery SQL with sqlglot`
- [x] `feat(semantic): enforce brand scope, PII exclusion and minimum group size in compiler`
- [x] `test(semantic): add snapshot tests for compiled SQL`
- [x] `docs: add ADR-002 (hybrid semantic layer) and ADR-003 (knowledge graph rejected)`

### M3: Data access and privacy
- [x] `chore(bigquery): add provided BigQueryRunner unchanged`
- [x] `refactor(analytics): move compiled query types into the domain`
- [x] `feat(bigquery): add SafeQueryRunner with dry run, byte cap, timeout and row cap`
- [x] `feat(sql): add fallback SQL validator (select-only, table allowlist, PII, aggregate-only, scope injection)`
- [x] `feat(privacy): mask PII and pseudonymize user IDs in results before they reach the LLM`
- ~~`feat(privacy): suppress result groups below the minimum size`~~ Dropped: small groups are already hidden inside the query (the compiler's `HAVING COUNT(DISTINCT user_id) >= @min_group_size` from M2), and custom SQL can't touch demographics at all. Filtering afterwards wouldn't work anyway, because a result doesn't say how many people are behind each row.
- [x] `feat(bigquery): add cached schema introspection`
- [x] `test(integration): add BigQuery smoke tests skipped without credentials`

### M4: LLM and agent core
- [x] `feat(llm): add LLM port and Gemini adapter with structured output and external credentials`
- [x] `feat(llm): add rate-limit-aware retry, model fallback and circuit breaker`
- [x] `feat(llm): enforce per-question LLM call budget`
- [x] `feat(agent): add describe_schema, query_metrics and run_sql tools`
- [x] `feat(agent): add rule-based input guard for out-of-scope, prompt-injection and PII-extraction requests`
- [x] `feat(agent): add LangGraph orchestrator (guard → plan → execute → answer)`
- [x] `feat(agent): add bounded self-correction for SQL errors and empty results`
- [x] `feat(agent): add output PII scrubber as final safety net`
- [x] `feat(agent): add per-session conversation memory`

### M5: CLI
- [x] `feat(bootstrap): wire adapters to ports in composition root`
- [x] `feat(cli): add simulated login via --user and access.yaml`
- [x] `feat(cli): add interactive chat with rich rendering`
- [x] `feat(cli): show friendly errors instead of crashing`

### M6: Reports and destructive operations
- [x] `feat(persistence): add SQLite schema migrations`
- [x] `feat(persistence): add SQLite report repository`
- [x] `feat(reports): add save report use case with insights and action items`
- [x] `feat(reports): resolve deletion targets (entity named in report, this conversation)`
- [x] `feat(reports): hard-delete confirmed reports with ownership enforcement`
- [x] `feat(cli): add strict deletion confirmation (exact report list, typed confirm, expiry)`

### M7: Observability
- [x] `feat(observability): add structured JSON logging with trace_id`
- [x] `feat(observability): record spans for LLM calls, SQL, tokens, latency and cost`
- [x] `feat(observability): aggregate agent metrics`
- [x] `feat(cli): add /trace and /stats commands`

### M8: Hybrid intelligence and personalization
- [x] `docs: define Golden Bucket trio format, update process and query-time retrieval`
- [x] `feat(knowledge): add seed golden trios`
- [x] `feat(retrieval): add trio retriever (TF-IDF, optional embeddings)`
- [x] `feat(agent): inject top-k similar trios into planning`
- [x] `feat(personalization): persist preferences and learn them from feedback`
- [x] `feat(knowledge): save answers marked good as draft trios for review`
- [x] `feat(personalization): hot-reload persona.yaml without restart`

### M9: Quality
- [x] `test(evals): add evaluation question set including adversarial cases`
- [x] `feat(evals): add eval runner with LLM-as-judge scoring`
- [x] `test(e2e): add scripted CLI conversation tests`

### M10: Documentation and release
- [x] `docs: add high-level design with Mermaid architecture diagram`
- [x] `fix(reports): recognise "delete all the reports we made in this conversation"` (the brief's own example didn't match; found while writing the docs)
- [x] `docs: explain how each requirement is solved`
- [x] `docs: add setup instructions with external credentials and example run`
- [x] `docs: add ADR-004 (framework choice and experience level)`
- [x] `chore: release v0.1.0`

**Total: ~58 commits.** The four requirements graded in code are covered by M3–M7, so those come before anything optional.

## 5. Requirement → where it's handled

| Requirement | Prototype | Design doc only |
|---|---|---|
| 1. Hybrid intelligence | M8 (trio format, seed set, retrieval) | Golden Bucket update loop and query-time retrieval at scale (main focus) |
| 2. Safety & PII | M2 compiler, M3 validator + result masking + small-group suppression, M4 guard + scrubber | Authorized views, row-level security, DLP |
| 3. Destructive ops | M6 (hard delete behind strict confirmation) | — |
| 4. Learning loop | M8 (light) | System-level learning pipeline |
| 5. Resilience | M3 cost caps, M4 retries / fallback / self-correction / call budget | Multi-region, caching |
| 6. Quality assurance | M9 | Pre-deploy gates, UX evaluation |
| 7. Observability | M7 | OpenTelemetry → Cloud Trace / Langfuse, dashboards, alerts |
| 8. Persona management | M8 hot-reload | Admin UI + Firestore, versioning |

## 6. Confirmed client requirements

1. **Access is by brand only.** Managers see only their brands; the CEO sees everything. The manager→brand mapping isn't in the dataset, so it lives in `config/access.yaml`.
2. **PII never shown:** first/last name, email, street address, postal code, exact coordinates.
   - City, state, country, age, gender and traffic source: **aggregates only**.
   - Customers may be referred to by `user_id` or a stable pseudonymous ID, so follow-ups work.
   - **PII must never reach the LLM**: mask before sending data to the model.
   - **Suppress demographic groups smaller than 5** (configurable).
3. **Out of scope** (poetry, recipes, code generation) is handled gracefully. Guard against prompt injection and PII-extraction attempts. "What data is available and what can we do with it?" is expected.
4. **SQLite is fine** for the demo; production approach goes in the HLD. "Client X" = any entity named in a report (brand, category, …). **Deletion is a hard delete, no recovery**, behind a strict confirmation that shows the exact list of reports first.
5. **Golden Bucket:** we define the format and a sample set. Seeded retrieval is welcome but optional; the main focus is how it's updated over time and how relevant data is provided at query time.
6. **Runs with their GCP project and Gemini key.** Newer Gemini model, within free-tier limits, **about 2–5 LLM calls per question**.
7. **About one week** from start. CLI only, no UI, no cloud deployment. Production design in the HLD, clear setup in the README.

# ADR-002: A semantic layer first, with validated SQL as the fallback

**Status:** Accepted

## Context

The obvious way to build this is to give the model the schema and let it write SQL. It works well in demos, but it leaves the important things up to the model:

- **Access.** A manager must only see their own brands. If the model writes the SQL, the brand filter is only there if the model remembers to add it, and a cleverly worded question can talk it out of it.
- **Privacy.** PII must never be selected or reach the model. Again, that relies on the model behaving.
- **Consistency.** "Revenue" should mean the same thing in every answer. Left to itself, the model will sometimes include returns and sometimes not.
- **Cost and reliability.** Free-form SQL fails more often (wrong joins, wrong columns), and every retry is another LLM call. The client asked for roughly 2–5 calls per question.

At the same time, executives ask open-ended things like "why did churn spike?" or "which products are bought together?", which no fixed list of metrics can cover.

## Decision

Use a **hybrid** approach:

1. **Semantic layer first.** Metrics, dimensions and joins are defined in `config/semantic/thelook.yaml`. The model doesn't write SQL; it fills in a `QuerySpec` (metrics, dimensions, filters, time window, sorting, limit). A compiler turns that into SQL, and code always adds the safety rules:
   - the user's brand filter
   - refusing anything that touches PII, even in a filter
   - no demographics alongside a per-customer breakdown
   - hiding groups smaller than 5 when demographics are involved

   Filter values are always passed as query parameters, never pasted into the SQL.
2. **Validated free-form SQL as a fallback.** When a question can't be expressed with the menu (cohorts, sequences, "bought together"), the model can write SQL itself, but it goes through a validator before it runs: one read-only statement, allowed tables only, no PII columns, brand scope enforced, and a dry run to check cost.
3. **The fallback teaches the menu.** Every fallback query is logged. Questions that keep needing it are candidates for new metrics, which is part of the system-level learning loop.

The semantic layer is a small YAML file plus our own compiler (around 300 lines), not a separate product.

## Consequences

**What we get:**

- Access and privacy rules are enforced in code, so the prompt can't switch them off. That's the core of requirement 2.
- A spec that passes validation always compiles to valid SQL, so syntax errors and repair loops are rare. That keeps LLM calls and cost down.
- Validation errors are written for the model ("There's no metric called 'revnue'. Did you mean: revenue?"), so the rare repair takes one cheap call.
- Numbers are consistent across answers and reports.
- Adding a metric is a YAML change, not a code change.
- The SQL is easy to review: snapshot tests pin the exact output for realistic questions.

**What it costs:**

- Someone has to maintain the YAML. In production this belongs to the data team, versioned in Git.
- Two query paths instead of one. The fallback path needs its own validator and tests.
- Questions the menu doesn't cover take the fallback path, which is slightly less safe and less consistent. That's why the fallback is validated and logged.

## Alternatives considered

- **Free-form SQL only.** Simplest, but access and PII protection would depend on the model and on catching problems after the fact. Not acceptable given the requirements.
- **Semantic layer only.** Safest, but it would answer "I can't do that" to many of the open-ended questions in the brief.
- **dbt MetricFlow, Cube or LookML.** These are the right production tools for a larger warehouse, and the HLD describes moving to one. For a prototype that has to run on someone else's laptop, they add services and setup without improving the result. Our YAML is deliberately close in shape (entities, dimensions, metrics, joins), so migrating later is straightforward.

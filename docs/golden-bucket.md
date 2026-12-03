# The Golden Bucket

The Golden Bucket is where analysts' past work lives: questions they were asked, the SQL
they wrote, and the report they handed back. We call one of those a **trio**. The agent
uses trios the way a new analyst uses a colleague's old work: "someone asked something
like this before, here's how they read the question and here's how they answered it."

This doc covers three things the brief asked about: what a trio looks like, how the bucket
gets updated over time, and how the right trios reach the model at query time.

## What a trio looks like

One trio per YAML file, in `golden/trios/`. A file is meant to be written and reviewed by
an analyst, so it reads top to bottom like a small case study:

```yaml
id: trio_q3_category_revenue
question: Which categories drove revenue growth in Q3 compared to Q2?
tags: [revenue, category, quarter-over-quarter, growth]
author: analytics-team
created_at: 2026-10-04
status: approved

# How the analyst read the question. This is the part the agent learns the most from.
interpretation: >-
  "Revenue" means completed sales: we exclude cancelled and returned items.
  Compare full quarters, not quarter-to-date.

sql: |
  SELECT p.category, ...
  FROM order_items oi JOIN products p ON ...
  WHERE oi.status NOT IN ('Cancelled', 'Returned') ...

report: |
  Outerwear & Coats led Q3 growth (+18%), mostly from ...
  **Actions for Q4:** ...
```

| Field | Required | Notes |
|---|---|---|
| `id` | yes | Stable and readable, `trio_` plus a few words. Used in logs and traces. |
| `question` | yes | The question as the executive asked it. |
| `tags` | no | Short topic words. They help retrieval when the wording differs. |
| `author` | yes | Who wrote it. `agent` for drafts that came from the agent. |
| `created_at` | yes | A date. |
| `status` | yes | `approved`, `draft` or `retired`. Only `approved` trios are ever used. |
| `interpretation` | no | Definitions and judgment calls. Strongly encouraged. |
| `sql` | yes | Read-only, `SELECT` or `WITH`. Checked when the file is loaded. |
| `report` | yes | What the analyst wrote back. Markdown is fine. |
| `retired_reason` | if retired | Why it shouldn't be used any more. |
| `reviewed_by` | if an approved agent draft | Who signed it off. |

The rules are enforced by the `Trio` entity in `domain/knowledge/trio.py`, so a bad file
fails loudly when it's loaded instead of quietly teaching the agent something wrong.

**Trio SQL is never executed.** It's shown to the model as an example of the logic only.
Whatever the agent ends up running still goes through the semantic layer or the SQL
validator, with the user's brand scope and the PII rules applied in code. A trio written
by the CEO over every brand can't leak those brands to a brand manager, because the
example SQL never touches BigQuery.

## How the bucket is updated over time

There are two ways in, and one way out.

**Analysts add trios directly.** They write a YAML file and open a pull request. Review
happens in the PR, like any other change, and CI checks every file: required fields, valid
status, read-only SQL, and (in production) a BigQuery dry run so broken SQL never lands.
Merged trios are approved straight away, because a person who knows the data wrote them.

**Good agent answers become drafts.** When someone marks an answer as good (`/good` in the
chat), the question, the SQL the agent ran and its answer are saved as a `draft` trio in
`golden/drafts/`. Drafts are **never** shown to the model. An analyst reviews them now and
then, fixes anything off, fills in `interpretation`, and moves the good ones into
`golden/trios/` with `status: approved` and their name in `reviewed_by`. This is the
system-level learning loop: the agent gets better from real usage, but only through a
human gate, so one lucky (or confidently wrong) answer can't teach it bad habits.

**Outdated trios are retired, not deleted.** When a definition changes ("revenue now
excludes shipping") or the schema moves, the affected trios get `status: retired` and a
`retired_reason`. They stop being used, and the history of why stays in the repo.

Some signals that a trio needs attention, all visible in traces:

- it keeps getting retrieved for questions that end in a repair or a failure
- answers that used it get marked `/bad`
- it references a column that no longer exists (CI catches this with the dry run)

### In production

The YAML-in-git flow stays the source of truth, since review in PRs works well for a team
of analysts. On merge, a small job (Cloud Build or a Cloud Function) validates the files,
computes embeddings and upserts them into a vector index (Vertex AI Vector Search, or
BigQuery's own `VECTOR_SEARCH` to keep everything in one place). Drafts from the agent
land in a Firestore collection with a simple review screen instead of a folder.

## How trios reach the model at query time

For every question that gets to the planning step:

1. **Retrieve.** The question is compared against each approved trio's question and tags,
   and the top 3 matches above a similarity threshold are kept. Below the threshold we
   send nothing: an unrelated example is worse than none.
2. **Inject.** The matches go into the planning prompt as "how analysts answered similar
   questions before": the question, the interpretation, the SQL, and a short piece of the
   report. The model is told to reuse the reading of the question and the definitions,
   but to build its own plan from the menu.
3. **Record.** Which trios were used, and their scores, go on the trace. That's what makes
   the "this trio keeps leading to failures" signal possible.

The prototype ranks with **TF-IDF and cosine similarity**. It has no dependencies, costs
nothing, is fast for a few hundred trios and is easy to reason about in tests. Its weak
spot is wording: "sales" and "revenue" don't match unless a tag bridges them, which is
why tags exist. Embeddings handle that properly, so the retriever sits behind a port and
an embedding-based one (Gemini `text-embedding` models) can be swapped in by
configuration without touching the agent. In production with thousands of trios, the
vector index above does the search and TF-IDF stays as the fallback when the embedding
API is down.

Retrieval doesn't spend an LLM call, so it doesn't count against the per-question budget.
The extra prompt tokens are small, since three trios with clipped reports are a few hundred
tokens.

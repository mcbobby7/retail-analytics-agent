# ADR-003: No knowledge graph (RDF / OWL) for the semantic layer

**Status:** Accepted

## Context

An option for describing the data's meaning is a formal knowledge graph: an ontology in RDF/Turtle, OWL axioms, and a triple store such as Oxigraph that the agent queries with SPARQL. It's worth considering because the agent does need to understand how things relate (which tables join, what a metric is built from) and that need grows as the warehouse grows.

## Decision

Don't use a formal knowledge graph. Keep the relationships in the semantic YAML instead:

- The `joins:` list *is* a graph: tables are nodes and joins are edges. The compiler walks it to find the shortest join path (`domain/analytics/joins.py`), so the model never invents a join.
- `depends_on:` on derived metrics is a small dependency graph, checked for loops at startup.
- Business meaning (what "revenue" includes, what each dimension is) lives in the metric and dimension definitions and their descriptions.

## Why

- **The schema is small.** Four tables with clear foreign keys. An ontology would restate what the joins list already says.
- **The model doesn't need it.** For text-to-SQL, the things that improve accuracy are the relevant tables, correct join paths, clear metric definitions and good examples (the golden trios). OWL reasoning adds very little on top of that.
- **Cost of running it.** A triple store, an ontology to keep in sync with the warehouse, and SPARQL tooling would all need maintaining and would make the prototype harder to run on another machine, with no visible improvement in answers.
- **The useful part is already here.** What a graph would really give us (relationships and join paths) is covered by the joins list and the dependency checks, in a form that's easy to read, review and test.

## When to revisit

A formal ontology starts paying off when the data spans many systems with conflicting definitions, or in regulated settings that need provable consistency (banks using FIBO, for example). If the warehouse grows to hundreds of tables, the first step would be schema retrieval (embedding table and column descriptions from a catalog like Dataplex and pulling in only the relevant ones per question), plus a governed semantic layer such as dbt MetricFlow. A knowledge graph would only come after that, if those still fall short.

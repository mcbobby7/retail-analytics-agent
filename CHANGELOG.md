# Changelog

## 0.1.0

The first complete version of the prototype.

**Asking questions**
- Chat in the terminal as one of four users (`--user`), each seeing only their brands.
- Questions are planned with Gemini, answered from a semantic layer of metrics and
  dimensions, with validated SQL as a fallback for anything the menu can't express.
- Follow-up questions, clarifying questions for vague ones, and polite declines for
  anything off-topic.

**Safety and privacy**
- Rule-based input guard against prompt injection, PII fishing and write requests.
- Brand access, PII rules and small-group hiding enforced in code. Customer ids become
  stable pseudonyms before the model sees them, and an output scrubber checks every reply.

**Reports**
- Save answers as reports with insights and action items.
- Delete by entity, by conversation, everything, or by id, behind an exact typed
  confirmation, with an audit log. Hard delete, as agreed.

**Resilience**
- Retries, a fallback model and a circuit breaker for Gemini; dry runs, cost caps and
  timeouts for BigQuery; bounded self-repair of failed or empty queries; a hard cap of
  5 LLM calls per question.

**Observability**
- JSON logs with a trace id per question, traces of every step, LLM call and query,
  agent metrics, and `/trace` and `/stats` in the chat.

**Learning**
- Golden Bucket of analyst trios, retrieved by TF-IDF (or embeddings) and used as planning
  examples. Answers marked `/good` become draft trios for analysts to review.
- Per-user preferences, set by saying so, by feedback, or learned from habits.
- The house style in `config/persona.yaml`, reloaded without a restart.

**Quality**
- Over 800 unit and end-to-end tests, and a 31-case evaluation set with an LLM judge and a
  release gate (`retail-agent-eval`).

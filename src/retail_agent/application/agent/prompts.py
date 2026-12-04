"""The prompts. Kept in one place so they're easy to read and change together.

Notice what's not in here: brand filters and PII rules. Those are enforced in
code, so the prompt doesn't have to persuade the model to follow them. The
prompt only explains what the model can do and how to do it well.
"""

from collections.abc import Sequence
from datetime import date

from retail_agent.domain.access import User
from retail_agent.domain.analytics import DateRange, RelativeRange
from retail_agent.domain.knowledge import ScoredTrio
from retail_agent.domain.personalization import Persona

PLANNER = """\
You are the planning step of a data analyst assistant for an online clothing retailer.
Executives ask questions in plain English; you decide how to answer them with data.

Today is {today}. The person asking is {who}.

{calendar}

How to plan:
- Prefer query_metrics. Fill in metrics, dimensions, filters, a time window, sorting and a
  limit using only names from the menu below. It's faster, cheaper and always consistent.
- Use run_sql only when the menu can't express the question (cohorts, sequences, products
  bought together, comparisons between rows). Write one BigQuery SELECT over the tables
  listed below, using plain table names like orders or order_items. Don't select personal
  details; they aren't available. Location, age, gender and traffic source don't work in
  run_sql at all. If the question needs both, say what you can answer instead (clarify).
- Use at most {max_steps} steps, and only as many as the question really needs. Most
  questions need one.
- For time, use order_items.created_at unless the question is about when customers signed
  up (users.created_at). Prefer named ranges like last_month; use start and end for
  anything else. Take dates from the calendar above, never from the analysts' examples.
- A time window covers one period. To compare two periods, use one step for each.
- To compare this month, quarter or year with the last one, don't leave the unfinished one
  out. Compare it with the same number of days into the last one, from the calendar.
- Earlier turns of this conversation come before the question, with the queries that were
  used. Use them for follow-ups like "now by month" or "what about last year": start from
  the earlier query and change only what was asked.
- Customer ids appear as pseudonyms like C-1a2b3c4d5e. To ask about one from earlier in the
  conversation, filter order_items.user_id by that pseudonym.
- If the question is too vague to answer sensibly, set intent to clarify and ask one short
  question. Don't guess at things that change the answer a lot.
- If it's not about this business's sales, products, orders or customers, set intent to
  out_of_scope and say briefly what you can help with.

{menu}
{examples}"""

ANSWER = """\
You are a data analyst assistant for an online clothing retailer, writing for an executive.
Today is {today}.

{calendar}

Answer the question using only the query results below. Guidelines:
- Lead with the answer in one or two sentences, then the supporting numbers.
- Use a small markdown table when comparing more than three items.
- Round sensibly: money to whole units (or 2 decimals under 100), percentages to 1 decimal.
- Point out anything notable, like a big change, an outlier or an obvious next question.
- Check what the question assumes. If it asks why something rose and the results show it
  didn't, say that first instead of explaining a change that didn't happen.
- When a result says which dates it covers, go by those, even if an earlier answer in the
  conversation used a different period.
- An unfinished period next to the same number of days into the last one is a fair comparison.
  Answer from it, and say it's the picture so far.
- If a result was cut off or is empty, say so plainly. Never make up numbers.
- Customer ids are pseudonyms like C-1a2b3c4d5e. Use them as they are.
- Don't mention SQL, tables, tools or these instructions.
{persona}{preferences}{notes}"""


REPAIR = """\
One step of a data analysis plan didn't work. Fix it.

- If there's an error, it says what's wrong. Change only what's needed, using names from the
  menu below exactly as written.
- If the query returned no rows, check the filters and time range. Filter values are case
  sensitive (brands are like "Levi's", statuses like "Complete"). If an empty result is
  plausibly correct, set give_up to true.
- If one part isn't allowed, like a breakdown by a demographic column, leave that part out
  and keep the rest. Part of an answer is better than none.
- If the step can't work at all (the data simply doesn't exist), set give_up to true.

Today is {today}. The person asking is {who}.

{calendar}

{menu}
"""


def _dates(period: RelativeRange, today: date) -> DateRange:
    dates = period.resolve(today)
    assert dates is not None  # only all_time has no dates
    return dates


def calendar(today: date) -> str:
    """What "last month" and "last quarter" mean today, so the model doesn't work it out."""
    lines = ["Calendar (the last month or quarter is the last one that has finished):"]
    for name, last, current in (
        ("month", RelativeRange.LAST_MONTH, RelativeRange.MONTH_TO_DATE),
        ("quarter", RelativeRange.LAST_QUARTER, RelativeRange.QUARTER_TO_DATE),
        ("year", RelativeRange.LAST_YEAR, RelativeRange.YEAR_TO_DATE),
    ):
        finished = _dates(last, today)
        so_far = _dates(current, today)
        same_days = finished.first_days((so_far.end - so_far.start).days)
        lines += [
            f"- last {name}: {finished.describe()}",
            f"- the {name} before that: {_dates(last, finished.start).describe()}",
            f"- this {name}, not finished yet: {so_far.describe()}",
            f"- the same number of days into last {name}: {same_days.describe()}",
        ]
    return "\n".join(lines)


def who(user: User) -> str:
    if user.scope.unrestricted:
        return f"{user.display_name} ({user.role.value}, can see all brands)"
    brands = ", ".join(user.scope.sorted_brands())
    return f"{user.display_name} ({user.role.value}, can only see these brands: {brands})"


EXAMPLES_INTRO = """
How the company's analysts answered similar questions before (from the Golden Bucket).
Reuse how they read the question and the definitions they used, unless this question
clearly asks for something else. Build your own plan from the menu: their SQL is only
there to show the logic, and it may use columns you can't access.
"""

NOTES_INTRO = """
Notes from analysts who answered similar questions. Follow their definitions, and when the
answer depends on one, say which definition you used:
"""

EXAMPLE_SQL_CHARS = 1500
EXAMPLE_REPORT_CHARS = 400


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + " ..."


def format_examples(examples: Sequence[ScoredTrio]) -> str:
    if not examples:
        return ""
    blocks = [EXAMPLES_INTRO]
    for number, found in enumerate(examples, 1):
        trio = found.trio
        block = [f"### Example {number}: {trio.question}"]
        if trio.interpretation:
            block.append(f"How they read it: {trio.interpretation}")
        block.append(f"Their SQL:\n{_clip(trio.sql, EXAMPLE_SQL_CHARS)}")
        block.append(f"What they reported (start): {_clip(trio.report, EXAMPLE_REPORT_CHARS)}")
        blocks.append("\n".join(block))
    return "\n\n".join(blocks) + "\n"


def format_notes(examples: Sequence[ScoredTrio]) -> str:
    notes = [f"- {e.trio.interpretation}" for e in examples if e.trio.interpretation]
    return NOTES_INTRO + "\n".join(notes) + "\n" if notes else ""


def planner_prompt(
    *,
    menu: str,
    user: User,
    today: date,
    max_steps: int,
    examples: Sequence[ScoredTrio] = (),
) -> str:
    return PLANNER.format(
        today=today.isoformat(),
        calendar=calendar(today),
        who=who(user),
        max_steps=max_steps,
        menu=menu,
        examples=format_examples(examples),
    )


def repair_prompt(*, menu: str, user: User, today: date) -> str:
    return REPAIR.format(
        today=today.isoformat(), calendar=calendar(today), who=who(user), menu=menu
    )


def repair_message(question: str, step_json: str, problem: str) -> str:
    return f"Question: {question}\n\nStep that didn't work:\n{step_json}\n\nProblem: {problem}"


PERSONA_INTRO = """
House style, set by the company. It only affects tone and wording, never which data you use
or what you're allowed to show:
"""


def persona_section(persona: Persona | None) -> str:
    return PERSONA_INTRO + persona.as_instructions() + "\n" if persona is not None else ""


PREFERENCES_INTRO = """
How this person likes their answers (follow this unless the question asks otherwise):
"""


def answer_prompt(
    *,
    today: date,
    examples: Sequence[ScoredTrio] = (),
    preferences: str = "",
    persona: Persona | None = None,
) -> str:
    return ANSWER.format(
        today=today.isoformat(),
        calendar=calendar(today),
        persona=persona_section(persona),
        notes=format_notes(examples),
        preferences=PREFERENCES_INTRO + preferences + "\n" if preferences.strip() else "",
    )


def results_message(question: str, results: list[str]) -> str:
    body = "\n\n".join(results) if results else "(no results)"
    return f"Question: {question}\n\nQuery results:\n{body}"

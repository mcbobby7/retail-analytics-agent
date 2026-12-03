"""An answer built without the model, for when Gemini fails after the queries have run.

The numbers are the valuable part, and by then we have them. So instead of an
error the person gets a short note and the results as tables. It only uses
results that have already been masked, like everything else the model sees.
"""

from collections.abc import Sequence

from retail_agent.application.agent.schemas import QueryStep
from retail_agent.application.agent.tools import ToolOutcome
from retail_agent.domain.analytics.sql import CellValue, QueryResult

MAX_ROWS = 20
NOTE = (
    "I have the numbers, but I couldn't reach Gemini to write them up. Here they are as a "
    "table. Ask again in a minute for the full answer."
)


def _cell(value: CellValue) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        # Rates like 0.123 need the extra digit, money doesn't.
        return f"{value:,.2f}" if abs(value) >= 1 or value == 0 else f"{value:.3f}"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _table(result: QueryResult) -> str:
    if result.is_empty:
        return "No results."
    header = [_cell(c.replace("_", " ").capitalize()) for c in result.columns]
    rows = [header, ["---"] * len(header)]
    rows += [[_cell(v) for v in row] for row in result.rows[:MAX_ROWS]]
    table = "\n".join(f"| {' | '.join(row)} |" for row in rows)
    if result.truncated or result.row_count > MAX_ROWS:
        table += f"\n\nOnly the first {min(MAX_ROWS, result.row_count)} rows are shown."
    return table


def plain_answer(steps: Sequence[QueryStep], outcomes: Sequence[ToolOutcome]) -> str:
    parts = [NOTE]
    for step, outcome in zip(steps, outcomes, strict=True):
        if outcome.ok and outcome.result is not None:
            parts += [f"**{step.purpose.strip() or 'Results'}**", _table(outcome.result)]
    return "\n\n".join(parts)

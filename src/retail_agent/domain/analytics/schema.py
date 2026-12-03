"""What the warehouse tables look like, as far as the model is allowed to know."""

from dataclasses import dataclass

from retail_agent.domain.privacy.policy import Sensitivity


@dataclass(frozen=True, slots=True)
class ColumnInfo:
    name: str
    type: str
    description: str = ""
    sensitivity: Sensitivity = Sensitivity.PUBLIC

    def describe(self) -> str:
        notes = {
            Sensitivity.AGGREGATE_ONLY: " [not in run_sql, use query_metrics]",
            Sensitivity.PSEUDONYMIZE: " [customer id, shown as a pseudonym]",
        }.get(self.sensitivity, "")
        about = f" - {self.description}" if self.description else ""
        return f"{self.name} {self.type}{notes}{about}"


@dataclass(frozen=True, slots=True)
class TableSchema:
    name: str
    columns: tuple[ColumnInfo, ...]

    def describe(self) -> str:
        lines = [f"{self.name}:"] + [f"  {c.describe()}" for c in self.columns]
        return "\n".join(lines)

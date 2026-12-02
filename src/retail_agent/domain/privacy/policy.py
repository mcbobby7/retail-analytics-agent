"""What counts as personal data, and how each kind is allowed to be used.

Every column falls into one of four buckets:

- **PII** (names, email, street address, postal code, exact coordinates) is never
  selected, never filtered on and never shown. Filtering is blocked too, since
  "does anyone with this email exist?" leaks just as much as showing the email.
- **Aggregate-only** (city, state, country, age, gender, traffic source) can be
  grouped and filtered on, but never listed row by row, and groups smaller
  than ``min_group_size`` are hidden so nobody can be singled out.
- **Pseudonymize** (user ids) can be used so follow-up questions work, but the
  real value is swapped for a stable pseudonym before anything reaches the
  model or the screen.
- **Public** is everything else, like brand, category or sale price.

The actual column lists live in config. This module only knows the rules.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from retail_agent.domain.analytics.semantic import ColumnRef
from retail_agent.shared.errors import PrivacyViolationError

DEFAULT_MIN_GROUP_SIZE = 5


class Sensitivity(StrEnum):
    PUBLIC = "public"
    PII = "pii"
    AGGREGATE_ONLY = "aggregate_only"
    PSEUDONYMIZE = "pseudonymize"


def _refs(names: Iterable[str]) -> frozenset[ColumnRef]:
    return frozenset(ColumnRef.parse(name) for name in names)


@dataclass(frozen=True, slots=True)
class PrivacyPolicy:
    pii: frozenset[ColumnRef]
    aggregate_only: frozenset[ColumnRef] = frozenset()
    pseudonymize: frozenset[ColumnRef] = frozenset()
    min_group_size: int = DEFAULT_MIN_GROUP_SIZE

    def __post_init__(self) -> None:
        if not self.pii:
            # A policy with no PII at all is far more likely a broken config than real.
            raise ValueError("The privacy policy must list at least one PII column.")
        buckets = {
            "pii": self.pii,
            "aggregate_only": self.aggregate_only,
            "pseudonymize": self.pseudonymize,
        }
        names = list(buckets)
        for i, first in enumerate(names):
            for second in names[i + 1 :]:
                overlap = buckets[first] & buckets[second]
                if overlap:
                    columns = ", ".join(sorted(str(c) for c in overlap))
                    raise ValueError(f"{columns} can't be both {first} and {second}.")
        if self.min_group_size < 2:
            raise ValueError("min_group_size must be at least 2, otherwise nothing is hidden.")

    @classmethod
    def from_names(
        cls,
        *,
        pii: Iterable[str],
        aggregate_only: Iterable[str] = (),
        pseudonymize: Iterable[str] = (),
        min_group_size: int = DEFAULT_MIN_GROUP_SIZE,
    ) -> "PrivacyPolicy":
        return cls(
            pii=_refs(pii),
            aggregate_only=_refs(aggregate_only),
            pseudonymize=_refs(pseudonymize),
            min_group_size=min_group_size,
        )

    def sensitivity(self, column: ColumnRef) -> Sensitivity:
        if column in self.pii:
            return Sensitivity.PII
        if column in self.aggregate_only:
            return Sensitivity.AGGREGATE_ONLY
        if column in self.pseudonymize:
            return Sensitivity.PSEUDONYMIZE
        return Sensitivity.PUBLIC

    def check_referenced(self, columns: Iterable[ColumnRef]) -> None:
        """Raise if a query touches PII anywhere: select, filter, join or sort."""
        blocked = sorted(str(c) for c in columns if c in self.pii)
        if blocked:
            raise PrivacyViolationError(f"query references PII columns: {', '.join(blocked)}")

    def check_output(self, columns: Iterable[ColumnRef], *, aggregated: bool) -> None:
        """Raise if the result would expose PII, or list demographics row by row."""
        columns = list(columns)
        self.check_referenced(columns)
        if aggregated:
            return
        row_level = sorted(str(c) for c in columns if c in self.aggregate_only)
        if row_level:
            raise PrivacyViolationError(
                f"aggregate-only columns selected without aggregation: {', '.join(row_level)}",
                user_message=(
                    "I can only share demographics like location, age or gender as "
                    "group totals, not for individual customers."
                ),
            )

    def needs_small_group_suppression(self, grouped_by: Iterable[ColumnRef]) -> bool:
        """True when grouping by demographics, so tiny groups must be hidden."""
        return any(c in self.aggregate_only for c in grouped_by)

    def is_group_too_small(self, size: int) -> bool:
        return size < self.min_group_size

    def should_pseudonymize(self, column: ColumnRef) -> bool:
        return column in self.pseudonymize

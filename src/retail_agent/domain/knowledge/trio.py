"""A "trio" from the Golden Knowledge Bucket: Question → SQL → Analyst report.

Trios show the agent how analysts have answered similar questions before: what
they took the question to mean, how they queried it and how they wrote it up.
The agent retrieves the closest approved ones and uses them as examples.

How the bucket grows over time:

- Analysts add trios directly. These start out APPROVED.
- When an agent answer gets good feedback, it's saved as a DRAFT trio. It is
  never used until an analyst reviews and approves it, so one lucky (or wrong)
  answer can't teach the agent bad habits.
- When definitions or the schema change, outdated trios are RETIRED rather
  than deleted, so we keep a history of what changed and why.

Only APPROVED trios are ever shown to the model.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import NewType

from retail_agent.shared.ids import new_id

TrioId = NewType("TrioId", str)

MAX_QUESTION_LENGTH = 1000
MAX_SQL_LENGTH = 20_000
MAX_REPORT_LENGTH = 20_000

_READ_ONLY_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


class TrioStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    RETIRED = "retired"


class TrioSource(StrEnum):
    ANALYST = "analyst"
    AGENT = "agent"


def _require_text(value: str, what: str, limit: int) -> None:
    if not value.strip():
        raise ValueError(f"A trio needs a {what}.")
    if len(value) > limit:
        raise ValueError(f"The trio {what} is limited to {limit} characters.")


@dataclass(frozen=True, slots=True)
class Trio:
    id: TrioId
    question: str
    sql: str
    report: str
    source: TrioSource
    status: TrioStatus
    created_at: datetime
    tags: frozenset[str] = frozenset()
    # How the analyst read the question: definitions and judgment calls.
    interpretation: str = ""
    author: str = ""
    reviewed_by: str = ""
    retired_reason: str = ""

    def __post_init__(self) -> None:
        _require_text(self.question, "question", MAX_QUESTION_LENGTH)
        _require_text(self.sql, "SQL query", MAX_SQL_LENGTH)
        _require_text(self.report, "report", MAX_REPORT_LENGTH)
        if not _READ_ONLY_START.match(self.sql):
            raise ValueError("Trio SQL must be a read-only query starting with SELECT or WITH.")
        if self.created_at.tzinfo is None:
            raise ValueError("created_at must include a timezone.")
        needs_reviewer = self.status is TrioStatus.APPROVED and self.source is TrioSource.AGENT
        if needs_reviewer and not self.reviewed_by.strip():
            raise ValueError("An agent-made trio can only be approved by a named reviewer.")
        if self.status is TrioStatus.RETIRED and not self.retired_reason.strip():
            raise ValueError("Say why a trio was retired.")

    @classmethod
    def from_analyst(
        cls,
        *,
        question: str,
        sql: str,
        report: str,
        author: str,
        created_at: datetime,
        tags: Iterable[str] = (),
    ) -> "Trio":
        """A trio written by an analyst. Trusted, so it's approved straight away."""
        return cls(
            id=TrioId(new_id("trio")),
            question=question.strip(),
            sql=sql.strip(),
            report=report.strip(),
            source=TrioSource.ANALYST,
            status=TrioStatus.APPROVED,
            created_at=created_at,
            tags=_clean_tags(tags),
            author=author,
        )

    @classmethod
    def from_agent(
        cls,
        *,
        question: str,
        sql: str,
        report: str,
        created_at: datetime,
        tags: Iterable[str] = (),
    ) -> "Trio":
        """A candidate trio from a well-received agent answer. Waits for review."""
        return cls(
            id=TrioId(new_id("trio")),
            question=question.strip(),
            sql=sql.strip(),
            report=report.strip(),
            source=TrioSource.AGENT,
            status=TrioStatus.DRAFT,
            created_at=created_at,
            tags=_clean_tags(tags),
            author="agent",
        )

    @property
    def is_usable(self) -> bool:
        return self.status is TrioStatus.APPROVED

    def approve(self, reviewer: str) -> "Trio":
        if self.status is not TrioStatus.DRAFT:
            raise ValueError(f"Only draft trios can be approved; this one is {self.status}.")
        return replace(self, status=TrioStatus.APPROVED, reviewed_by=reviewer)

    def retire(self, reason: str) -> "Trio":
        if self.status is TrioStatus.RETIRED:
            raise ValueError("This trio is already retired.")
        return replace(self, status=TrioStatus.RETIRED, retired_reason=reason)

    @property
    def search_text(self) -> str:
        """What retrieval matches new questions against: the question plus its tags."""
        return " ".join([self.question, *sorted(t.replace("-", " ") for t in self.tags)])


def _clean_tags(tags: Iterable[str]) -> frozenset[str]:
    return frozenset(t.strip().casefold() for t in tags if t.strip())


@dataclass(frozen=True, slots=True)
class ScoredTrio:
    """A trio found for a question, with how similar it is (0 to 1)."""

    trio: Trio
    score: float

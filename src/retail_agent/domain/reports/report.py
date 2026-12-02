"""A saved report: the analysis an executive asked the agent to keep.

Reports belong to whoever created them, and only the owner can delete them.
Each report also records which entities it talks about (brands, categories and
so on), which is how "delete all reports mentioning Levi's" finds its targets.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import NewType

from retail_agent.domain.access import User, UserId
from retail_agent.shared.errors import AccessDeniedError
from retail_agent.shared.ids import new_id

ReportId = NewType("ReportId", str)
ConversationId = NewType("ConversationId", str)

MAX_TITLE_LENGTH = 200


def _normalise(text: str) -> str:
    return " ".join(text.split()).casefold()


@dataclass(frozen=True, slots=True)
class Report:
    id: ReportId
    owner_id: UserId
    conversation_id: ConversationId
    title: str
    body: str
    created_at: datetime
    mentioned_entities: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise ValueError("A report needs a title.")
        if len(self.title) > MAX_TITLE_LENGTH:
            raise ValueError(f"Report titles are limited to {MAX_TITLE_LENGTH} characters.")
        if not self.body.strip():
            raise ValueError("A report can't be empty.")
        if self.created_at.tzinfo is None:
            raise ValueError("created_at must include a timezone.")

    @classmethod
    def create(
        cls,
        *,
        owner: User,
        conversation_id: ConversationId,
        title: str,
        body: str,
        created_at: datetime,
        mentioned_entities: Iterable[str] = (),
    ) -> "Report":
        entities = frozenset(e.strip() for e in mentioned_entities if e.strip())
        return cls(
            id=ReportId(new_id("rpt")),
            owner_id=owner.id,
            conversation_id=conversation_id,
            title=title.strip(),
            body=body,
            created_at=created_at,
            mentioned_entities=entities,
        )

    def is_owned_by(self, user: User) -> bool:
        return self.owner_id == user.id

    def ensure_owned_by(self, user: User) -> None:
        if not self.is_owned_by(user):
            raise AccessDeniedError(
                f"user {user.id} tried to act on report {self.id} owned by {self.owner_id}",
                user_message="You can only manage reports you created.",
            )

    def mentions(self, name: str) -> bool:
        """True if the report is about ``name``.

        Checks the recorded entities first, then falls back to a whole-word match
        in the title and body (ignoring case), so "Lee" matches "Lee jeans sold
        well" but not "sales in Leeds".
        """
        wanted = _normalise(name)
        if not wanted:
            return False
        if any(_normalise(entity) == wanted for entity in self.mentioned_entities):
            return True
        pattern = re.compile(rf"(?<!\w){re.escape(wanted)}(?!\w)")
        return bool(pattern.search(_normalise(f"{self.title}\n{self.body}")))

    def belongs_to(self, conversation_id: ConversationId) -> bool:
        return self.conversation_id == conversation_id

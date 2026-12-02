"""The confirmation flow for deleting reports.

Deleting is permanent, so it always happens in two steps:

1. **Preview.** A ``DeletionRequest`` is created with the exact list of reports
   that matched (for example "reports mentioning Levi's"). The user sees that
   list along with a short phrase to type, like ``delete 3 reports``.
2. **Confirm.** Only typing that phrase, by the same user and before the request
   expires, moves it to CONFIRMED. Anything else leaves nothing deleted.

The list is frozen at preview time. If a new matching report is saved between
preview and confirmation, it is *not* deleted, because the user never saw it.

Each step returns a new request instead of changing the old one, so a request
can never quietly jump from pending to confirmed.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import NewType

from retail_agent.domain.access import User, UserId
from retail_agent.domain.reports.report import Report, ReportId
from retail_agent.shared.errors import AccessDeniedError, AgentError, NotFoundError
from retail_agent.shared.ids import new_id

DeletionRequestId = NewType("DeletionRequestId", str)

DEFAULT_TTL = timedelta(minutes=5)


class DeletionStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class ConfirmationMismatchError(AgentError):
    """The user typed something other than the confirmation phrase."""

    default_user_message = "That didn't match the confirmation phrase, so nothing was deleted."


class DeletionNotPendingError(AgentError):
    """The request was already confirmed, cancelled or has expired."""

    default_user_message = (
        "That deletion request is no longer active, so nothing was deleted. "
        "Ask again if you still want to delete those reports."
    )


def _normalise(text: str) -> str:
    return " ".join(text.split()).casefold()


@dataclass(frozen=True, slots=True)
class DeletionRequest:
    id: DeletionRequestId
    requested_by: UserId
    criteria: str
    report_ids: tuple[ReportId, ...]
    report_titles: tuple[str, ...]
    created_at: datetime
    expires_at: datetime
    status: DeletionStatus = DeletionStatus.PENDING

    def __post_init__(self) -> None:
        if not self.report_ids:
            raise ValueError("A deletion request needs at least one report.")
        if len(self.report_ids) != len(self.report_titles):
            raise ValueError("Every report in the request needs a title for the preview.")
        if len(set(self.report_ids)) != len(self.report_ids):
            raise ValueError("A report can only be listed once.")
        if self.expires_at <= self.created_at:
            raise ValueError("A deletion request must expire after it's created.")

    @classmethod
    def preview(
        cls,
        *,
        user: User,
        criteria: str,
        matches: Sequence[Report],
        now: datetime,
        ttl: timedelta = DEFAULT_TTL,
    ) -> "DeletionRequest":
        """Start a deletion for reports that matched ``criteria``.

        Raises if nothing matched or if any report isn't the user's own.
        """
        if not matches:
            raise NotFoundError(
                f"no reports matched {criteria!r} for {user.id}",
                user_message="I couldn't find any of your reports matching that.",
            )
        for report in matches:
            report.ensure_owned_by(user)
        ordered = sorted(matches, key=lambda r: r.created_at)
        return cls(
            id=DeletionRequestId(new_id("del")),
            requested_by=user.id,
            criteria=criteria,
            report_ids=tuple(r.id for r in ordered),
            report_titles=tuple(r.title for r in ordered),
            created_at=now,
            expires_at=now + ttl,
        )

    @property
    def count(self) -> int:
        return len(self.report_ids)

    @property
    def confirmation_phrase(self) -> str:
        """What the user has to type. Includes the count so nobody confirms blindly."""
        noun = "report" if self.count == 1 else "reports"
        return f"delete {self.count} {noun}"

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    def _ensure_actionable(self, user: User, now: datetime) -> None:
        if user.id != self.requested_by:
            raise AccessDeniedError(
                f"user {user.id} tried to act on deletion {self.id} by {self.requested_by}",
                user_message="Only the person who asked for this deletion can confirm it.",
            )
        if self.status is not DeletionStatus.PENDING:
            raise DeletionNotPendingError(f"deletion {self.id} is {self.status}")
        if self.is_expired(now):
            raise DeletionNotPendingError(f"deletion {self.id} expired at {self.expires_at}")

    def confirm(self, *, user: User, typed: str, now: datetime) -> "DeletionRequest":
        self._ensure_actionable(user, now)
        if _normalise(typed) != self.confirmation_phrase:
            raise ConfirmationMismatchError(
                f"expected {self.confirmation_phrase!r}, got {typed!r}",
                user_message=(
                    f"That didn't match, so nothing was deleted. To go ahead, type exactly: "
                    f"{self.confirmation_phrase}"
                ),
            )
        return replace(self, status=DeletionStatus.CONFIRMED)

    def cancel(self, *, user: User, now: datetime) -> "DeletionRequest":
        self._ensure_actionable(user, now)
        return replace(self, status=DeletionStatus.CANCELLED)

    def expire(self, now: datetime) -> "DeletionRequest":
        """Mark a pending request as expired once its time is up. Otherwise a no-op."""
        if self.status is DeletionStatus.PENDING and self.is_expired(now):
            return replace(self, status=DeletionStatus.EXPIRED)
        return self

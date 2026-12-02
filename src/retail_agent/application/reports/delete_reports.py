"""Deleting reports: find exactly which ones, then delete them once confirmed.

Step one, ``preview``, turns a request like "reports mentioning Levi's" into a
pending DeletionRequest with the exact list of reports. Only your own reports
are ever considered. Nothing is deleted at this point.

Step two, ``confirm``, needs the exact confirmation phrase from the same
person before the request expires. Only then are the reports hard-deleted,
and only the ones that were on the list you saw.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from retail_agent.application.ports import ReportRepository
from retail_agent.application.reports.intents import DeleteIntent, DeleteTarget
from retail_agent.domain.access import User
from retail_agent.domain.reports import ConversationId, DeletionRequest, Report
from retail_agent.domain.reports.deletion import DEFAULT_TTL
from retail_agent.shared.errors import NotFoundError


def describe(intent: DeleteIntent) -> str:
    """The request in words, as shown in the preview and kept in the audit log."""
    match intent.target:
        case DeleteTarget.MENTIONING:
            return f"reports mentioning {intent.entity}"
        case DeleteTarget.CONVERSATION:
            return "reports saved in this conversation"
        case DeleteTarget.ALL:
            return "all your reports"
        case DeleteTarget.IDS:
            return "reports " + ", ".join(intent.ids)


class DeleteReports:
    def __init__(
        self,
        repository: ReportRepository,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        ttl: timedelta = DEFAULT_TTL,
    ) -> None:
        self._repository = repository
        self._now = now
        self._ttl = ttl

    def find(
        self, user: User, intent: DeleteIntent, conversation_id: ConversationId
    ) -> list[Report]:
        """Your reports that match the request. Other people's are never even looked at."""
        mine = self._repository.list_for_owner(user.id)
        match intent.target:
            case DeleteTarget.MENTIONING:
                return [r for r in mine if r.mentions(intent.entity)]
            case DeleteTarget.CONVERSATION:
                return [r for r in mine if r.belongs_to(conversation_id)]
            case DeleteTarget.ALL:
                return list(mine)
            case DeleteTarget.IDS:
                return self._by_ids(mine, intent.ids)

    @staticmethod
    def _by_ids(mine: Sequence[Report], ids: tuple[str, ...]) -> list[Report]:
        by_id: dict[str, Report] = {r.id: r for r in mine}
        missing = [i for i in ids if i not in by_id]
        if missing:
            # Unknown and not-yours look the same, so ids can't be probed.
            raise NotFoundError(
                f"report ids not found for this user: {missing}",
                user_message=(
                    f"I couldn't find {', '.join(missing)} among your reports, so nothing "
                    "was deleted. Type /reports to see the ids."
                ),
            )
        return [by_id[i] for i in ids]

    def preview(
        self, user: User, intent: DeleteIntent, conversation_id: ConversationId
    ) -> DeletionRequest:
        """The exact list that would be deleted, waiting for confirmation."""
        matches = self.find(user, intent, conversation_id)
        criteria = describe(intent)
        if not matches:
            raise NotFoundError(
                f"no reports matched {criteria!r} for {user.id}",
                user_message=f"You don't have any {criteria}, so there's nothing to delete.",
            )
        return DeletionRequest.preview(
            user=user, criteria=criteria, matches=matches, now=self._now(), ttl=self._ttl
        )

    # --- Step two ---

    def confirm(self, request: DeletionRequest, *, user: User, typed: str) -> "DeletionResult":
        """Hard-delete the listed reports, if ``typed`` is exactly the confirmation phrase.

        Raises (and deletes nothing) if the phrase doesn't match, the request has
        expired or was already used, or ``user`` isn't who asked for it.
        """
        now = self._now()
        confirmed = request.confirm(user=user, typed=typed, now=now)
        deleted = self._repository.delete_confirmed(confirmed, at=now)
        return DeletionResult(confirmed, deleted)

    def cancel(self, request: DeletionRequest, *, user: User) -> DeletionRequest:
        return request.cancel(user=user, now=self._now())


@dataclass(frozen=True, slots=True)
class DeletionResult:
    request: DeletionRequest
    deleted: int

    @property
    def message(self) -> str:
        expected = self.request.count
        noun = "report" if self.deleted == 1 else "reports"
        if self.deleted == expected:
            return f"Deleted {self.deleted} {noun}. This can't be undone."
        gone = expected - self.deleted
        return (
            f"Deleted {self.deleted} {noun}. {gone} of the ones listed had already been "
            "deleted. This can't be undone."
        )

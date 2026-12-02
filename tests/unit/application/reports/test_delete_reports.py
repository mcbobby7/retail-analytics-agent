"""Finding exactly which reports a delete request means."""

from datetime import UTC, datetime, timedelta

import pytest

from retail_agent.application.reports.delete_reports import DeleteReports
from retail_agent.application.reports.intents import DeleteIntent, DeleteTarget
from retail_agent.domain.access import User
from retail_agent.domain.reports import (
    ConfirmationMismatchError,
    ConversationId,
    DeletionNotPendingError,
    DeletionRequest,
    DeletionStatus,
    Report,
)
from retail_agent.infrastructure.persistence.report_repository import SqliteReportRepository
from retail_agent.infrastructure.persistence.sqlite import open_database
from retail_agent.shared.errors import AccessDeniedError, NotFoundError

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
SAM = User.manager("denim", "Sam", ["Levi's", "Lee"])
PRIYA = User.manager("premium", "Priya", ["Calvin Klein"])
HERE = ConversationId("conv_here")
ELSEWHERE = ConversationId("conv_old")


def add(
    repo: SqliteReportRepository,
    owner: User,
    title: str,
    *,
    body: str = "Numbers.",
    entities: tuple[str, ...] = (),
    conversation: ConversationId = ELSEWHERE,
    minutes: int = 0,
) -> Report:
    report = Report.create(
        owner=owner,
        conversation_id=conversation,
        title=title,
        body=body,
        created_at=NOW + timedelta(minutes=minutes),
        mentioned_entities=entities,
    )
    repo.add(report)
    return report


@pytest.fixture
def repo() -> SqliteReportRepository:
    repo = SqliteReportRepository(open_database(":memory:"))
    add(repo, SAM, "Levi's Q3", entities=("Levi's",), minutes=1)
    add(repo, SAM, "Denim overview", body="Levi's and Lee both grew.", minutes=2)
    add(repo, SAM, "Lee only", entities=("Lee",), conversation=HERE, minutes=3)
    add(repo, SAM, "Leeds stores", body="Sales in Leeds.", minutes=4)
    add(repo, PRIYA, "Priya on Levi's", entities=("Levi's",))
    return repo


def titles(reports: list[Report]) -> list[str]:
    return [r.title for r in reports]


def use_case(repo: SqliteReportRepository) -> DeleteReports:
    return DeleteReports(repo, now=lambda: NOW)


def test_reports_mentioning_an_entity_by_tag_or_by_text(repo: SqliteReportRepository) -> None:
    found = use_case(repo).find(SAM, DeleteIntent(DeleteTarget.MENTIONING, "levi's"), HERE)

    assert titles(found) == ["Levi's Q3", "Denim overview"]


def test_whole_words_only(repo: SqliteReportRepository) -> None:
    found = use_case(repo).find(SAM, DeleteIntent(DeleteTarget.MENTIONING, "Lee"), HERE)

    assert titles(found) == ["Denim overview", "Lee only"]  # not "Leeds stores"


def test_only_reports_from_this_conversation(repo: SqliteReportRepository) -> None:
    found = use_case(repo).find(SAM, DeleteIntent(DeleteTarget.CONVERSATION), HERE)

    assert titles(found) == ["Lee only"]


def test_all_means_all_of_yours_and_never_anyone_elses(repo: SqliteReportRepository) -> None:
    found = use_case(repo).find(SAM, DeleteIntent(DeleteTarget.ALL), HERE)

    assert "Priya on Levi's" not in titles(found)
    assert len(found) == 4


def test_by_id_only_finds_your_own(repo: SqliteReportRepository) -> None:
    priyas = repo.list_for_owner(PRIYA.id)[0]

    with pytest.raises(NotFoundError) as caught:
        use_case(repo).find(SAM, DeleteIntent(DeleteTarget.IDS, ids=(priyas.id,)), HERE)

    assert priyas.id in caught.value.user_message
    assert "nothing was deleted" in caught.value.user_message


def test_preview_lists_exactly_what_would_go_and_deletes_nothing(
    repo: SqliteReportRepository,
) -> None:
    request = use_case(repo).preview(SAM, DeleteIntent(DeleteTarget.MENTIONING, "Levi's"), HERE)

    assert request.status is DeletionStatus.PENDING
    assert request.report_titles == ("Levi's Q3", "Denim overview")
    assert request.criteria == "reports mentioning Levi's"
    assert request.confirmation_phrase == "delete 2 reports"
    assert request.expires_at == NOW + timedelta(minutes=5)
    assert len(repo.list_for_owner(SAM.id)) == 4


def test_nothing_matching_says_so(repo: SqliteReportRepository) -> None:
    with pytest.raises(NotFoundError) as caught:
        use_case(repo).preview(SAM, DeleteIntent(DeleteTarget.MENTIONING, "Nike"), HERE)

    assert caught.value.user_message == (
        "You don't have any reports mentioning Nike, so there's nothing to delete."
    )


# --- Confirming and deleting ---


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


def preview(
    repo: SqliteReportRepository, clock: Clock, entity: str = "Levi's"
) -> tuple[DeleteReports, DeletionRequest]:
    reports = DeleteReports(repo, now=clock)
    return reports, reports.preview(SAM, DeleteIntent(DeleteTarget.MENTIONING, entity), HERE)


def test_typing_the_phrase_deletes_exactly_the_listed_reports(
    repo: SqliteReportRepository,
) -> None:
    reports, request = preview(repo, Clock())

    result = reports.confirm(request, user=SAM, typed="Delete 2 Reports")

    assert result.deleted == 2
    assert result.message == "Deleted 2 reports. This can't be undone."
    assert titles(list(repo.list_for_owner(SAM.id))) == ["Lee only", "Leeds stores"]
    assert len(repo.list_for_owner(PRIYA.id)) == 1


@pytest.mark.parametrize("typed", ["yes", "y", "delete", "delete 3 reports", "", "confirm"])
def test_anything_but_the_exact_phrase_deletes_nothing(
    repo: SqliteReportRepository, typed: str
) -> None:
    reports, request = preview(repo, Clock())

    with pytest.raises(ConfirmationMismatchError) as caught:
        reports.confirm(request, user=SAM, typed=typed)

    assert "delete 2 reports" in caught.value.user_message
    assert len(repo.list_for_owner(SAM.id)) == 4


def test_an_expired_request_deletes_nothing(repo: SqliteReportRepository) -> None:
    clock = Clock()
    reports, request = preview(repo, clock)
    clock.now = NOW + timedelta(minutes=6)

    with pytest.raises(DeletionNotPendingError):
        reports.confirm(request, user=SAM, typed=request.confirmation_phrase)

    assert len(repo.list_for_owner(SAM.id)) == 4


def test_only_the_person_who_asked_can_confirm(repo: SqliteReportRepository) -> None:
    reports, request = preview(repo, Clock())

    with pytest.raises(AccessDeniedError):
        reports.confirm(request, user=PRIYA, typed=request.confirmation_phrase)

    assert len(repo.list_for_owner(SAM.id)) == 4


def test_a_report_saved_after_the_preview_is_not_deleted(repo: SqliteReportRepository) -> None:
    reports, request = preview(repo, Clock())
    late = add(repo, SAM, "New Levi's report", entities=("Levi's",), minutes=10)

    reports.confirm(request, user=SAM, typed=request.confirmation_phrase)

    assert repo.get(late.id) is not None


def test_reports_already_gone_are_reported_honestly(repo: SqliteReportRepository) -> None:
    reports, request = preview(repo, Clock())
    _, first_only = preview(repo, Clock(), entity="Lee")  # "Denim overview" and "Lee only"
    reports.confirm(first_only, user=SAM, typed=first_only.confirmation_phrase)

    result = reports.confirm(request, user=SAM, typed=request.confirmation_phrase)

    assert result.deleted == 1
    assert "1 of the ones listed had already been deleted" in result.message


def test_cancelling_deletes_nothing(repo: SqliteReportRepository) -> None:
    reports, request = preview(repo, Clock())

    cancelled = reports.cancel(request, user=SAM)

    assert cancelled.status is DeletionStatus.CANCELLED
    with pytest.raises(DeletionNotPendingError):
        reports.confirm(cancelled, user=SAM, typed=request.confirmation_phrase)
    assert len(repo.list_for_owner(SAM.id)) == 4
